# -*- coding: utf-8 -*-
"""
Felbry College KPI pipeline -- the generalized, ever-growing-archive version of
the one-off `build_real_data.py` script used for the first (2026-09-26) data
batch.

WHAT CHANGED vs. the one-off script, and why it's safe:

  1. File discovery is now glob-based over `data_archive/<type>/*`, not a fixed
     dict of 6 named files. Any number of files of a type can be present.

  2. TERM_ORDER is now INFERRED from the data itself (distinct `Enrolled
     Semester` values across every enrollment file found, ordered by the mode
     of each term's `Start Date`) instead of a hardcoded 6-term list. This is
     what lets a new term's enrollment file "just work" once uploaded.

  3. Each enrollment row's own `Enrolled Semester` column is read directly as
     that row's entry-cohort term -- confirmed safe by inspecting the first
     batch: every enrollment file's `Enrolled Semester` column is uniform
     within the file and matches the term the file was named for (e.g. every
     row in Enrolled_fall_2024_.csv reads "FALL 2024"). This removes the need
     to associate a whole FILE with a term via its filename, which matters
     once files accumulate in a folder without that naming convention being
     enforced.

  4. Each withdrawal row is bucketed into a term via ITS OWN `Grad./ Withdraw
     Date` against the inferred term calendar, instead of assuming one
     withdrawal FILE = one term. Confirmed safe on the first batch: 19/19 rows
     in Withdrawn_Rate_-_FALL_2024.csv fall inside the inferred Fall 2024
     window. This is required because new withdrawal extracts may not arrive
     one-term-per-file going forward.

  5. Every dataset is DEDUPED before use, keeping the most-recently-uploaded
     copy of any row that appears more than once (a staff member re-uploading
     the same export, or an export that overlaps a previous one, must not
     double-count students). "Most recent" is by file modification time on
     disk, which is set to the upload time when a file is saved into the
     archive.

Every other computation, threshold, and the output JSON schema are carried
over UNCHANGED from the validated first-batch script so the dashboard's
existing chart code keeps working without modification.

2026-10-27 batch additions: four new file types -- enrollment_by_age,
enrollment_by_ethnicity, enrollment_by_gender, hs_diploma_vs_ged -- feeding
four new Demographics & Equity metrics (sections 8g-8j below): Age Band
composition, Ethnicity composition, Gender composition (all per term, one
count per student per semester), and an HS-Diploma-vs-GED retention gap
(via the same pooled_retention_by() helper used elsewhere). The Age/
Ethnicity/Gender extracts are the same superior class-enrollment-based
population source validated in the 2026-10-11 batch (faculty_ratio/
full_time_part_time/retention_by_program), confirmed again by an exact
187-student Fall 2024 population match. The Gender extract alone carries no
internal date column, so its term is read from the filename instead
(_term_from_filename). Also in this batch: the "ADN"/"ADN (1+1)" program
short codes were renamed to "AAS"/"AAS (1+1)" throughout (PROGRAM_SHORT) to
match Felbry's own terminology -- confirmed directly by the raw Orbund
Program value "Associate of Applied Science in Nursing" itself spelling out
AAS.
"""
from __future__ import annotations

import glob
import json
import os
import re
from datetime import timedelta

import numpy as np
import pandas as pd

from detectors import read_any

pd.set_option('future.no_silent_downcasting', True)

# ---------------------------------------------------------------------------
# Thresholds (unchanged from build_real_data.py -- see that file's comments
# and the dashboard's Documentation page for the rationale behind each one).
# ---------------------------------------------------------------------------
MIN_N_FOR_PROGRAM_RETENTION = 15
MIN_N_FOR_HIGHEST_FAILURE = 15
MIN_N_FOR_GPA_CELL = 3
MIN_N_FOR_HOTSPOT_CELL = 5   # Absenteeism Hotspots: minimum (class, program-stage) attendance
                             # events before a cell is shown, same reasoning as the other
                             # small-cell thresholds -- a 1-2 session cell isn't a trend.

NEVER_STARTED = {'No Start', 'New Applicant', 'Accepted'}
PROGRAM_SHORT = {
    'Practical Nursing': 'PN',
    'Practical Nursing Program': 'PN',
    'Associate of Applied Science in Nursing One + One': 'AAS (1+1)',
    'Associate of Applied Science in Nursing': 'AAS',
    'Registered Nursing': 'AAS',
    'Bachelor of Science in Nursing': 'BSN',
    'RN to BSN Completion Program': 'RN-to-BSN',
}

# Standard U.S. undergraduate credit-hour threshold for full-time enrollment
# status (12+ credits/term). Felbry's own methodology doc for the
# Full-Time vs. Part-Time credit-load extract (2026-10-11 batch) explicitly
# says "the institutional full-time/part-time credit-hour rule will then be
# applied" without stating that rule's exact number -- this is Claude's own
# reasonable default pending Felbry's confirmation, exactly like the
# PN->AAS->BSN Ladder Rate formula below. Documented as such on the
# Documentation page.
FULL_TIME_CREDIT_THRESHOLD = 12.0
PASS_GRADES = {'A', 'B', 'C', 'S'}
FAIL_GRADES = {'F', 'WF', 'U'}
GPA_MAP = {'A': 4.0, 'B': 3.0, 'C': 2.0, 'F': 0.0}
PRESENT_TYPES = {'Present', 'Tardy/Late', 'Tardy/Late excused'}
EXCLUDE_ATTENDANCE_TYPES = {'No class'}

# PN -> AAS/ADN -> BSN ladder rung, by Program label. Every Program variant
# observed in the real Ladder Rate extract is mapped; "AASN PN-Test" (a
# single row, clearly a test/junk record from the source system) is left
# unmapped on purpose so it's dropped rather than counted anywhere.
LADDER_RUNG = {
    'Practical Nursing': 1,
    'Practical Nursing Program': 1,
    'Associate of Applied Science in Nursing': 2,
    'Associate of Applied Science in Nursing One + One': 2,
    'Registered Nursing': 2,
    'Bachelor of Science in Nursing': 3,
    'RN to BSN Completion Program': 3,
}

# Official registrar term calendar (from Felbry's own term-dates document),
# used instead of inferring start/end dates from the data whenever a term is
# one of these six. Inference (see `_infer_term_calendar` below) is kept as
# the fallback for any term not in this table, so a future term "just works"
# the moment its enrollment file is uploaded, the same as before.
OFFICIAL_TERM_CALENDAR = {
    'Fall 2024':   (pd.Timestamp('2024-08-26'), pd.Timestamp('2024-12-13')),
    'Spring 2025': (pd.Timestamp('2025-01-06'), pd.Timestamp('2025-05-02')),
    'Summer 2025': (pd.Timestamp('2025-05-12'), pd.Timestamp('2025-08-22')),
    'Fall 2025':   (pd.Timestamp('2025-09-02'), pd.Timestamp('2025-12-19')),
    'Spring 2026': (pd.Timestamp('2026-01-05'), pd.Timestamp('2026-04-24')),
    'Summer 2026': (pd.Timestamp('2026-05-04'), pd.Timestamp('2026-08-21')),
}

# Age-band cutoffs for the Demographics & Equity "Enrollment Composition by
# Age Band" chart (2026-10-27 batch), per Felbry's own methodology doc Table
# 9. Age is calculated per-term as of that term's own official calendar
# start date (OFFICIAL_TERM_CALENDAR above), generalizing Felbry's
# Fall-2024-specific instruction ("calculate age as of August 26, 2024") to
# every term the same way the rest of this pipeline generalizes per-term
# rules.
AGE_BAND_BINS = [
    (0, 19, 'Under 20'),
    (20, 24, '20-24'),
    (25, 29, '25-29'),
    (30, 34, '30-34'),
    (35, 39, '35-39'),
    (40, 999, '40+'),
]


def _age_band(age_years):
    """Maps a float age (in years, e.g. computed as a day-count / 365.25) to
    one of AGE_BAND_BINS's labels, or None if the age is missing/
    unparseable. Floors to whole years first -- age bands are conventionally
    reported in whole years, and comparing the raw fractional age directly
    against integer bin bounds leaves gaps (e.g. 39.14 matches neither
    '35-39' nor '40+')."""
    if age_years is None or (isinstance(age_years, float) and np.isnan(age_years)):
        return None
    age_whole = int(age_years)
    for lo, hi, label in AGE_BAND_BINS:
        if lo <= age_whole <= hi:
            return label
    return None


_TERM_FROM_FILENAME_RE = re.compile(r'(fall|spring|summer)[\s_-]*(\d{4})', re.IGNORECASE)


def _term_from_filename(filename: str):
    """Extracts a term label like 'Fall 2024' from a filename such as
    'Enrolled_fall_2024_.csv'. Needed only for the Gender extract
    (2026-10-27 batch), which -- unlike every other file type in this
    archive -- carries no internal date or Enrolled-Semester column at all
    (an Orbund export artifact that instead duplicates its Program/Class
    Name columns), so its term has to come from the filename itself."""
    m = _TERM_FROM_FILENAME_RE.search(filename)
    if not m:
        return None
    return f"{m.group(1).capitalize()} {m.group(2)}"


class PipelineError(Exception):
    """Raised for a data problem a non-technical staff member needs to see
    explained in plain language (missing files, unreadable dates, etc.),
    as opposed to a bug. The Streamlit app should catch this and show
    `str(e)` directly rather than a traceback."""


def to_date(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors='coerce')


def _normalize_term_label(raw: str) -> str:
    """'FALL 2024' / 'fall 2024' / 'Fall 2024' -> 'Fall 2024'."""
    parts = str(raw).strip().split()
    if len(parts) != 2:
        return str(raw).strip().title()
    season, year = parts
    return f"{season.title()} {year}"


def _archive_files(archive_root: str, type_name: str) -> list[str]:
    folder = os.path.join(archive_root, type_name)
    files = sorted(
        glob.glob(os.path.join(folder, "*")),
        key=lambda p: os.path.getmtime(p),
    )
    # Ignore dotfiles / non-data artifacts that might land in the folder.
    return [f for f in files if not os.path.basename(f).startswith('.')]


def _load_and_concat(archive_root: str, type_name: str) -> pd.DataFrame:
    """Read every file under data_archive/<type_name>/ and concatenate them,
    tagging each row with its source file's mtime so later dedup steps can
    keep the most-recently-uploaded copy of a duplicated row."""
    files = _archive_files(archive_root, type_name)
    if not files:
        return pd.DataFrame()
    frames = []
    for f in files:
        df = read_any_path(f)
        df['_source_file'] = os.path.basename(f)
        df['_uploaded_at'] = os.path.getmtime(f)
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


def read_any_path(path: str) -> pd.DataFrame:
    with open(path, 'rb') as fh:
        return read_any(fh.read(), os.path.basename(path))


def _dedupe_keep_latest(df: pd.DataFrame, key_cols: list[str]) -> pd.DataFrame:
    """Drop duplicate rows (by key_cols), keeping the copy from the
    most-recently-uploaded file. A staff member re-uploading an export they
    already archived, or uploading a file that overlaps a previous one,
    should not double-count students."""
    if df.empty:
        return df
    df = df.sort_values('_uploaded_at')
    return df.drop_duplicates(subset=key_cols, keep='last').reset_index(drop=True)


def dround_or_none(x, nd=4):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), nd)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def run_pipeline(archive_root: str = "data_archive") -> dict:
    """Runs the full KPI computation over everything currently in the
    archive and returns the output dict (the same schema the dashboard's
    REAL_DATA.json already expects). Raises PipelineError with a plain-
    language message if the archive doesn't have enough to work with yet."""

    # -----------------------------------------------------------------
    # 1. Enrollment -> master roster
    # -----------------------------------------------------------------
    # Compact, date-filterable row-level records collected alongside the
    # normal term-bucketed computation below, for the dashboard's day-level
    # custom date-range filter (2026-11 batch). Each is a plain list of short
    # arrays (not objects) to keep the embedded JSON small -- see the
    # "date_range_data" section near the end of this function for the exact
    # column order of each one and why retention-style metrics (which need
    # TWO adjacent periods to compare) aren't included here at all.
    _dr_enrollment_spells = []
    _dr_withdrawals = []
    _dr_attendance_daily = []
    _dr_academic_rows = []
    _dr_gpa_rows = []
    _dr_age_rows = []
    _dr_ethnicity_rows = []
    _dr_faculty_rows = []
    _dr_ftpt_rows = []
    _dr_midterm_rows = []

    roster = _load_and_concat(archive_root, 'enrollment')
    if roster.empty:
        raise PipelineError(
            "No enrollment files found in the archive yet. Upload at least "
            "one enrollment roster before running analysis."
        )

    roster = roster.rename(columns={
        'Student Id Number': 'student_id',
        'Enrolled Semester': 'entry_term_raw',
        'Program': 'program',
        'Registration Status': 'status',
        'Campus': 'campus',
        'Method of Delivery': 'delivery_mode',
        'Start Date': 'start_date',
        'Grad./ Withdraw Date': 'end_date',
        'Withdrawal Reason': 'withdrawal_reason',
        'Enroll Type': 'enroll_type',
    })
    missing_cols = {'student_id', 'entry_term_raw', 'start_date', 'status'} - set(roster.columns)
    if missing_cols:
        raise PipelineError(
            f"Enrollment data is missing expected column(s): {', '.join(sorted(missing_cols))}. "
            "Please check the file(s) in the enrollment archive."
        )

    roster['entry_term'] = roster['entry_term_raw'].map(_normalize_term_label)
    roster['start_date'] = to_date(roster['start_date'])
    roster['end_date'] = to_date(roster['end_date'])
    roster = _dedupe_keep_latest(roster, ['student_id', 'entry_term', 'start_date'])
    roster['actually_started'] = ~roster['status'].isin(NEVER_STARTED)
    roster['program_short'] = roster['program'].map(PROGRAM_SHORT).fillna(roster['program'])

    for r in roster.loc[roster['actually_started']].itertuples(index=False):
        _dr_enrollment_spells.append([
            r.student_id, r.program_short,
            r.start_date.strftime('%Y-%m-%d') if pd.notna(r.start_date) else None,
            r.end_date.strftime('%Y-%m-%d') if pd.notna(r.end_date) else None,
        ])

    # -----------------------------------------------------------------
    # 2. Term order + calendar, inferred from the enrollment data itself.
    # -----------------------------------------------------------------
    term_start = (
        roster.dropna(subset=['start_date'])
        .groupby('entry_term')['start_date']
        .agg(lambda s: s.mode().iloc[0])
        .to_dict()
    )
    if not term_start:
        raise PipelineError("Could not determine term start dates from the enrollment data's Start Date column.")

    TERM_ORDER = sorted(term_start.keys(), key=lambda t: term_start[t])

    # Gradebook and Academic Performance Rate data are both loaded now
    # (rather than in step 7) because either can help infer the end date of
    # the most recent term when it isn't one of the OFFICIAL_TERM_CALENDAR
    # terms below. Academic Performance Rate data is the authoritative
    # source for course pass/fail (step 7); gradebook is kept archived for
    # its Score column, which nothing currently uses but which is wanted for
    # a future Score-based At-Risk Students metric.
    gradebook = _load_and_concat(archive_root, 'gradebook')
    academic_performance = _load_and_concat(archive_root, 'academic_performance')
    next_term_start = None
    class_date_sources = [
        df['Class Start Date'] for df in (gradebook, academic_performance)
        if not df.empty and 'Class Start Date' in df.columns
    ]
    if class_date_sources:
        all_class_dates = pd.concat([to_date(s) for s in class_date_sources], ignore_index=True)
        last_term_start = term_start[TERM_ORDER[-1]]
        candidates = all_class_dates[all_class_dates > last_term_start + timedelta(days=90)]
        if len(candidates):
            next_term_start = candidates.min()

    term_calendar = {}
    for i, term in enumerate(TERM_ORDER):
        if term in OFFICIAL_TERM_CALENDAR:
            # Known term -- use Felbry's own registrar calendar rather than
            # an inferred one.
            start, end = OFFICIAL_TERM_CALENDAR[term]
        else:
            # Unlisted (presumably future) term -- infer it the same way
            # this system always has: mode of Start Date for the start, and
            # either the next term's start (minus a day) or the earliest
            # class date more than 90 days out for the end.
            start = term_start[term]
            if i + 1 < len(TERM_ORDER):
                end = term_start[TERM_ORDER[i + 1]] - timedelta(days=1)
            elif next_term_start is not None:
                end = next_term_start - timedelta(days=1)
            else:
                end = start + timedelta(days=119)  # fallback: assume a ~17-week term
        term_calendar[term] = {'start': start, 'end': end}

    term_idx_map = {t: i for i, t in enumerate(TERM_ORDER)}

    def _term_for_date(d):
        """Shared helper: which known term (if any) a date falls inside."""
        if pd.isna(d):
            return None
        for t in TERM_ORDER:
            b = term_calendar[t]
            if b['start'] <= d <= b['end']:
                return t
        return None

    # -----------------------------------------------------------------
    # 3. Active-headcount reconstruction (unchanged logic).
    # -----------------------------------------------------------------
    def active_in_term(row, term):
        b = term_calendar[term]
        if not row['actually_started']:
            return False
        if pd.isna(row['start_date']) or row['start_date'] > b['end']:
            return False
        if pd.notna(row['end_date']) and row['end_date'] < b['start']:
            return False
        return True

    for term in TERM_ORDER:
        roster[f'active_{term}'] = roster.apply(lambda r: active_in_term(r, term), axis=1)

    active_counts = {term: int(roster.loc[roster[f'active_{term}'], 'student_id'].nunique()) for term in TERM_ORDER}

    # -----------------------------------------------------------------
    # 4. Enrollment by program per term.
    # -----------------------------------------------------------------
    enrollment_by_program_term = {}
    for term in TERM_ORDER:
        sub = roster[roster[f'active_{term}']].drop_duplicates('student_id')
        enrollment_by_program_term[term] = sub['program_short'].value_counts().to_dict()

    # -----------------------------------------------------------------
    # 5. Term-to-term retention (overall, by enroll type, by program).
    # -----------------------------------------------------------------
    retention = []
    for i in range(len(TERM_ORDER) - 1):
        n, n1 = TERM_ORDER[i], TERM_ORDER[i + 1]
        ids_n = set(roster.loc[roster[f'active_{n}'], 'student_id'])
        ids_n1 = set(roster.loc[roster[f'active_{n1}'], 'student_id'])
        rate = (len(ids_n & ids_n1) / len(ids_n)) if ids_n else None
        retention.append({'from': n, 'to': n1, 'denominator': len(ids_n), 'retained': len(ids_n & ids_n1), 'rate': rate})

    def pooled_retention_by(group_col):
        out = {}
        for i in range(len(TERM_ORDER) - 1):
            n, n1 = TERM_ORDER[i], TERM_ORDER[i + 1]
            sub_n = roster[roster[f'active_{n}']].drop_duplicates('student_id')
            ids_n1 = set(roster.loc[roster[f'active_{n1}'], 'student_id'])
            for val, grp in sub_n.groupby(group_col):
                ids_n = set(grp['student_id'])
                out.setdefault(val, {'denom': 0, 'num': 0})
                out[val]['denom'] += len(ids_n)
                out[val]['num'] += len(ids_n & ids_n1)
        for val in out:
            d = out[val]
            d['rate'] = d['num'] / d['denom'] if d['denom'] else None
        return out

    retention_by_enroll_type = pooled_retention_by('enroll_type') if 'enroll_type' in roster.columns else {}

    # Retention Rate by Program: population-per-program now sourced from the
    # dedicated class-enrollment-based "Retention Rate by Program" extract
    # (2026-10-11 batch) when present -- per Felbry's own methodology doc,
    # this captures students via actual Class Start Date activity rather than
    # the registration roster's "Enrolled Semester" field, which is why it
    # can clear MIN_N_FOR_PROGRAM_RETENTION for programs the roster-based
    # estimate couldn't.
    #
    # IMPORTANT data-quality finding (2026-10-11): this extract's per-term
    # population is MUCH larger than the roster-based `active_{term}` count
    # -- e.g. Fall 2024 shows 187 distinct students here vs. 68 in the
    # roster reconstruction. Cross-checked against two other activity-based
    # sources (attendance: 194 unique students in Fall 2024; academic
    # performance: 172) -- both agree with THIS extract, not with the
    # roster. The likely cause: the roster is built entirely from 6
    # entry-cohort files (Fall 2024-Summer 2026), so any student who entered
    # BEFORE Fall 2024 and is still continuing is invisible to it -- exactly
    # the population the GPA Trend extract already showed exists (cohorts
    # back to Fall 2017). The gap is worst in the earliest terms and shrinks
    # over time as more of the real population falls inside the 6-term
    # window (roster captures ~35% of Fall 2024's real activity but ~83% of
    # Summer 2026's -- see `enrollment_coverage_check` below). This means
    # Total Enrollment, Retention Rate, Withdrawal Rate, and Enrollment by
    # Program on the Overview page -- all built on the same roster
    # reconstruction -- likely UNDERCOUNT real headcount, worst for Fall
    # 2024. Flagged on the Documentation page; NOT silently corrected here,
    # since fixing it would change already-reported headline numbers and
    # needs Felbry's sign-off on how to re-pull a true "currently enrolled"
    # snapshot per term (the entry-cohort files alone can't fix this).
    #
    # Because of this mismatch, "retained into n+1" is computed from THIS
    # SAME extract's own term-(n+1) population, not the roster's
    # `active_{n+1}` -- mixing the two produced implausible <35% rates that
    # turned out to be an artifact of comparing a complete population against
    # an undercounted one, not a real retention problem. Falls back to the
    # registration-roster-based estimate (pre-2026-10-11 method, both ends
    # from the roster) when no such extract has been uploaded yet.
    retention_by_program_src = _load_and_concat(archive_root, 'retention_by_program')
    rbp_active = pd.DataFrame()
    enrollment_coverage_check = {}
    if not retention_by_program_src.empty:
        rbp = retention_by_program_src.rename(columns={
            'Student Id Number': 'student_id', 'Class Start Date': 'class_start', 'Program': 'program',
        })
        key_cols = [c for c in ['student_id', 'Class Name', 'class_start'] if c in rbp.columns]
        if key_cols:
            rbp = _dedupe_keep_latest(rbp, key_cols)
        rbp['class_start'] = to_date(rbp['class_start'])
        rbp['term'] = rbp['class_start'].map(_term_for_date)
        # Program values not in PROGRAM_SHORT (e.g. the single-row "AASN
        # PN-Test" junk record, same as the Ladder Rate extract) map to NaN
        # and are dropped below rather than counted anywhere.
        rbp['program_short'] = rbp['program'].map(PROGRAM_SHORT)
        rbp_active = (
            rbp.dropna(subset=['term', 'program_short'])
            .drop_duplicates(['student_id', 'term', 'program_short'])
        )
        for term in TERM_ORDER:
            class_activity_n = int(rbp.loc[rbp['term'] == term, 'student_id'].nunique())
            roster_n = active_counts.get(term, 0)
            enrollment_coverage_check[term] = {
                "roster_active": roster_n,
                "class_activity_students": class_activity_n,
                "roster_coverage": dround_or_none(roster_n / class_activity_n) if class_activity_n else None,
            }

    retention_by_program = []
    for i in range(len(TERM_ORDER) - 1):
        n, n1 = TERM_ORDER[i], TERM_ORDER[i + 1]
        if len(rbp_active):
            sub_n = rbp_active[rbp_active['term'] == n]
            ids_n1 = set(rbp_active.loc[rbp_active['term'] == n1, 'student_id'])
        else:
            sub_n = roster[roster[f'active_{n}']].drop_duplicates('student_id')
            ids_n1 = set(roster.loc[roster[f'active_{n1}'], 'student_id'])
        for prog, grp in sub_n.groupby('program_short'):
            ids_n = set(grp['student_id'])
            if len(ids_n) < MIN_N_FOR_PROGRAM_RETENTION:
                continue
            retention_by_program.append({
                'from': n, 'to': n1, 'program': prog,
                'denominator': len(ids_n), 'retained': len(ids_n & ids_n1),
                'rate': len(ids_n & ids_n1) / len(ids_n)
            })

    # -----------------------------------------------------------------
    # 6. Withdrawal rate & reasons -- bucketed by each ROW's own
    #    Grad./Withdraw Date against the inferred term calendar (not by
    #    which file it came from).
    # -----------------------------------------------------------------
    withdrawal_by_term = {t: {'count': 0, 'denominator': active_counts[t], 'rate': None} for t in TERM_ORDER}
    reason_counter: dict[str, int] = {}
    reasons_by_term = {t: {} for t in TERM_ORDER}

    withdrawals = _load_and_concat(archive_root, 'withdrawal')
    if not withdrawals.empty:
        withdrawals = withdrawals.rename(columns={
            'Student Id Number': 'student_id',
            'Grad./ Withdraw Date': 'end_date',
            'Withdrawal Reason': 'withdrawal_reason',
        })
        withdrawals['end_date'] = to_date(withdrawals['end_date'])
        withdrawals = _dedupe_keep_latest(withdrawals, ['student_id', 'end_date'])
        withdrawals['term'] = withdrawals['end_date'].map(_term_for_date)
        withdrawals['withdrawal_reason'] = (
            withdrawals.get('withdrawal_reason', pd.Series(dtype=str))
            .fillna('Not stated').astype(str).str.strip().replace('', 'Not stated')
        )
        for r in withdrawals.dropna(subset=['end_date']).itertuples(index=False):
            _dr_withdrawals.append([r.end_date.strftime('%Y-%m-%d'), r.withdrawal_reason])
        for term, grp in withdrawals.dropna(subset=['term']).groupby('term'):
            n = len(grp)
            denom = active_counts.get(term, 0)
            rate = n / denom if denom else None
            withdrawal_by_term[term] = {'count': n, 'denominator': denom, 'rate': rate}
            term_counts = {}
            for reason, cnt in grp['withdrawal_reason'].value_counts().items():
                reason_counter[reason] = reason_counter.get(reason, 0) + int(cnt)
                term_counts[reason] = int(cnt)
            reasons_by_term[term] = term_counts

    # -----------------------------------------------------------------
    # 7. Course pass/fail -- Academic Performance Rate data is now the
    #    AUTHORITATIVE source for this (per Felbry's own methodology doc),
    #    not Gradebook. Gradebook is still archived above and kept available
    #    for a future Score-based metric, but no longer feeds this KPI.
    # -----------------------------------------------------------------
    overall_pass_rate = None
    graded_n = 0
    by_course_records = []
    highest_failure = None

    if not academic_performance.empty:
        ap = academic_performance.rename(columns={
            'Student Id Number': 'student_id', 'Grade Title': 'grade',
            'Course Number': 'course_no', 'Course Title': 'course_title',
            'Class Name': 'class_name', 'Class Start Date': 'class_start', 'Class End Date': 'class_end',
        })
        key_cols = [c for c in ['student_id', 'course_no', 'class_start'] if c in ap.columns]
        if key_cols:
            ap = _dedupe_keep_latest(ap, key_cols)
        ap['class_start'] = to_date(ap['class_start']) if 'class_start' in ap.columns else pd.NaT

        ap['outcome'] = np.where(ap['grade'].isin(PASS_GRADES), 'Pass',
                          np.where(ap['grade'].isin(FAIL_GRADES), 'Fail', 'Excluded'))
        graded = ap[ap['outcome'] != 'Excluded']
        for r in graded.dropna(subset=['class_start']).itertuples(index=False):
            _dr_academic_rows.append([
                r.class_start.strftime('%Y-%m-%d'), r.outcome,
                r.course_no, r.course_title,
            ])
        graded_n = int(len(graded))
        if graded_n:
            overall_pass_rate = (graded['outcome'] == 'Pass').mean()

            by_course = graded.groupby(['course_no', 'course_title']).agg(
                n=('outcome', 'size'),
                passes=('outcome', lambda s: (s == 'Pass').sum())
            ).reset_index()
            by_course['pass_rate'] = by_course['passes'] / by_course['n']
            by_course['fail_rate'] = 1 - by_course['pass_rate']
            by_course = by_course.sort_values('fail_rate', ascending=False)
            by_course_records = by_course.to_dict('records')

            eligible = by_course[by_course['n'] >= MIN_N_FOR_HIGHEST_FAILURE]
            highest_failure = (eligible if len(eligible) else by_course).iloc[0].to_dict()

    # -----------------------------------------------------------------
    # 7b. GPA trend by entry cohort -- now sourced from the dedicated GPA
    #     Trend by Cohort extract (credit- and grade-point-weighted Term GPA
    #     per Felbry's formula), not from Gradebook's unweighted letter grade.
    #
    #     Data-quality fix: the raw export fans out every course row against
    #     EVERY historical Program-Registration record a student has (one
    #     copy of the student's full course history per past "Enrolled
    #     Semester" value on file) -- e.g. a student with 3 historical
    #     registration records shows every one of their courses 3 times,
    #     identical except for the Enrolled Semester tag. We collapse this
    #     back to one row per (student, course, class date) and separately
    #     determine each student's TRUE entry cohort as the earliest
    #     Enrolled Semester value found anywhere in their rows, rather than
    #     trusting whichever copy happens to remain after dedup.
    # -----------------------------------------------------------------
    gpa_trend_records = []
    gpa_trend_raw = _load_and_concat(archive_root, 'gpa_trend')
    if not gpa_trend_raw.empty:
        gt = gpa_trend_raw.rename(columns={
            'Student Id Number': 'student_id', 'Course Number': 'course_no',
            'Course Title': 'course_title', 'Credit': 'credit', 'Grade Point': 'grade_point',
            'Grade Title': 'grade', 'Class Start Date': 'class_start', 'Enrolled Semester': 'entry_term_raw',
        })
        gt['entry_cohort_raw'] = gt['entry_term_raw'].map(_normalize_term_label)
        gt['class_start'] = to_date(gt['class_start'])
        gt['credit'] = pd.to_numeric(gt['credit'], errors='coerce')
        gt['grade_point'] = pd.to_numeric(gt['grade_point'], errors='coerce')

        # True entry cohort per student = earliest cohort label on any of
        # their rows, ordered chronologically (not alphabetically).
        season_rank = {'Spring': 0, 'Summer': 1, 'Fall': 2}

        def _cohort_sort_key(label):
            parts = str(label).split()
            if len(parts) != 2 or not parts[1].isdigit():
                return (9999, 9)
            return (int(parts[1]), season_rank.get(parts[0], 9))

        true_cohort = (
            gt.dropna(subset=['entry_cohort_raw'])
            .groupby('student_id')['entry_cohort_raw']
            .agg(lambda labels: min(labels, key=_cohort_sort_key))
        )

        # Now collapse the fan-out duplicates: one row per student/course/
        # class date (credit, grade, and grade point are identical across
        # the duplicated copies, so which copy survives doesn't matter).
        key_cols = [c for c in ['student_id', 'course_no', 'class_start'] if c in gt.columns]
        if key_cols:
            gt = _dedupe_keep_latest(gt, key_cols)
        gt['entry_cohort'] = gt['student_id'].map(true_cohort)

        # Only Pass/Fail-classified grades count toward GPA (same rule as
        # course pass/fail above) -- a plain withdrawal (W) or in-progress
        # row carries no real letter grade and shouldn't drag down GPA the
        # way a 0.0-quality-point row otherwise would.
        gt['gpa_outcome'] = np.where(gt['grade'].isin(PASS_GRADES), 'Pass',
                             np.where(gt['grade'].isin(FAIL_GRADES), 'Fail', 'Excluded'))
        gt['term'] = gt['class_start'].map(_term_for_date)

        for r in gt[gt['gpa_outcome'] != 'Excluded'].dropna(
            subset=['class_start', 'credit', 'grade_point']
        ).itertuples(index=False):
            _dr_gpa_rows.append([
                r.class_start.strftime('%Y-%m-%d'), r.student_id,
                dround_or_none(r.credit, 2), dround_or_none(r.grade_point, 2),
            ])

        gpa_countable = gt[(gt['gpa_outcome'] != 'Excluded')].dropna(
            subset=['term', 'entry_cohort', 'credit', 'grade_point']
        )
        if len(gpa_countable):
            # Step 1: credit-weighted Term GPA per student per term.
            per_student_term = gpa_countable.groupby(['student_id', 'entry_cohort', 'term']).agg(
                total_points=('grade_point', 'sum'),
                total_credits=('credit', 'sum'),
            ).reset_index()
            per_student_term = per_student_term[per_student_term['total_credits'] > 0]
            per_student_term['term_gpa'] = per_student_term['total_points'] / per_student_term['total_credits']

            # Step 2: average those per-student Term GPAs within each
            # (entry cohort, term) cell for the chart.
            gpa_trend = per_student_term.groupby(['entry_cohort', 'term'])['term_gpa'].agg(['mean', 'count']).reset_index()
            gpa_trend = gpa_trend.rename(columns={'mean': 'gpa_points'})
            gpa_trend = gpa_trend[gpa_trend['count'] >= MIN_N_FOR_GPA_CELL]
            gpa_trend_records = gpa_trend.to_dict('records')

    # Shared by attendance-by-stage and absenteeism hotspots below: each
    # student's program-stage index is "terms since their first enrollment
    # record," derived once here from the roster.
    entry_idx_by_student = (
        roster.sort_values('start_date').drop_duplicates('student_id', keep='first')
        .set_index('student_id')['entry_term'].map(term_idx_map)
    )

    # -----------------------------------------------------------------
    # 8. Attendance.
    # -----------------------------------------------------------------
    attendance_by_term = {}
    attendance_by_stage = {}
    attendance = _load_and_concat(archive_root, 'attendance')
    if not attendance.empty:
        attendance = attendance.rename(columns={'Student Id Number': 'student_id'})
        key_cols = [c for c in ['student_id', 'Attendance Date', 'Attendance Type'] if c in attendance.columns]
        if key_cols:
            attendance = _dedupe_keep_latest(attendance, key_cols)
        attendance['att_date'] = to_date(attendance.get('Attendance Date', pd.Series(dtype=str)))
        attendance['term'] = attendance['att_date'].map(_term_for_date)

        # Daily (present, total_valid) tallies across ALL students -- unlike
        # the per-student tables above, attendance is pure event counts
        # (each row already is one student-on-one-day), so a custom date
        # range can just sum these per-day tallies over whichever days fall
        # in the picked window, with no re-deduplication needed.
        for day, grp in attendance.dropna(subset=['att_date']).assign(
            _date_only=lambda d: d['att_date'].dt.normalize()
        ).loc[lambda d: ~d['Attendance Type'].isin(EXCLUDE_ATTENDANCE_TYPES)].groupby('_date_only'):
            present_n = int(grp['Attendance Type'].isin(PRESENT_TYPES).sum())
            _dr_attendance_daily.append([day.strftime('%Y-%m-%d'), present_n, int(len(grp))])

        for term, grp in attendance.dropna(subset=['term']).groupby('term'):
            valid = grp[~grp['Attendance Type'].isin(EXCLUDE_ATTENDANCE_TYPES)]
            present = int(valid['Attendance Type'].isin(PRESENT_TYPES).sum())
            rate = present / len(valid) if len(valid) else None
            attendance_by_term[term] = {'present': present, 'total_valid': int(len(valid)), 'rate': rate}

        attendance['term_idx'] = attendance['term'].map(term_idx_map)
        attendance['entry_idx'] = attendance['student_id'].map(entry_idx_by_student)
        attendance['stage'] = attendance['term_idx'] - attendance['entry_idx'] + 1
        att_valid = attendance[~attendance['Attendance Type'].isin(EXCLUDE_ATTENDANCE_TYPES)]
        att_valid = att_valid.dropna(subset=['stage'])
        att_valid = att_valid[att_valid['stage'].between(1, 4)]
        if len(att_valid):
            stage_group = att_valid.groupby('stage')['Attendance Type'].apply(lambda s: s.isin(PRESENT_TYPES).mean())
            attendance_by_stage = {int(k): float(v) for k, v in stage_group.items()}

    # -----------------------------------------------------------------
    # 8b. Absenteeism Hotspots -- attendance cross-tabbed by Class Name x
    #     Program Stage (semesters since entry), same stage derivation as
    #     the attendance-by-stage chart above, and the same "No class"
    #     exclusion from the denominator used everywhere else attendance
    #     is scored.
    # -----------------------------------------------------------------
    absenteeism_hotspots = []
    hotspots = _load_and_concat(archive_root, 'absenteeism_hotspots')
    if not hotspots.empty:
        hs = hotspots.rename(columns={'Student Id Number': 'student_id', 'Class Name': 'class_name'})
        key_cols = [c for c in ['student_id', 'Attendance Date', 'Attendance Type', 'class_name'] if c in hs.columns]
        if key_cols:
            hs = _dedupe_keep_latest(hs, key_cols)
        hs['att_date'] = to_date(hs.get('Attendance Date', pd.Series(dtype=str)))
        hs['term'] = hs['att_date'].map(_term_for_date)
        hs['term_idx'] = hs['term'].map(term_idx_map)
        hs['entry_idx'] = hs['student_id'].map(entry_idx_by_student)
        hs['stage'] = hs['term_idx'] - hs['entry_idx'] + 1

        hs_valid = hs[~hs['Attendance Type'].isin(EXCLUDE_ATTENDANCE_TYPES)]
        hs_valid = hs_valid.dropna(subset=['stage', 'class_name'])
        hs_valid = hs_valid[hs_valid['stage'].between(1, 4)]
        if len(hs_valid):
            grouped = hs_valid.groupby(['class_name', 'stage']).agg(
                n=('Attendance Type', 'size'),
                present=('Attendance Type', lambda s: s.isin(PRESENT_TYPES).sum()),
            ).reset_index()
            grouped = grouped[grouped['n'] >= MIN_N_FOR_HOTSPOT_CELL]
            grouped['absence_rate'] = 1 - grouped['present'] / grouped['n']
            absenteeism_hotspots = [
                {"class_name": r["class_name"], "stage": int(r["stage"]), "n": int(r["n"]),
                 "absence_rate": dround_or_none(r["absence_rate"])}
                for r in grouped.to_dict('records')
            ]

    # -----------------------------------------------------------------
    # 8c. Withdrawals Before Midterm -- course-withdrawal EVENTS (there is
    #     no student ID in this export, so counts are events, not unique
    #     students, per Felbry's own spec for this metric). A plain "W"
    #     grade means the withdrawal happened before the course's midterm
    #     point; "WP"/"WF" both mean after -- this sidesteps needing one
    #     midpoint date that would have to work for 8-week, second-8-week,
    #     and full-semester courses alike.
    #
    #     No dedup is applied here: with no student ID, two genuinely
    #     different students who withdrew from the same course on the same
    #     dates with the same grade would look like an identical row, so a
    #     row-level dedup could wrongly discard a real second withdrawal.
    #     If a term's file needs correcting, replace it in the archive
    #     rather than uploading a second overlapping one.
    # -----------------------------------------------------------------
    midterm_withdrawals = None
    mw_raw = _load_and_concat(archive_root, 'midterm_withdrawals')
    if not mw_raw.empty:
        mw = mw_raw.rename(columns={'Grade Title': 'grade', 'Class Start Date': 'class_start'})
        mw['class_start'] = to_date(mw['class_start'])
        mw['when'] = np.where(mw['grade'] == 'W', 'before',
                       np.where(mw['grade'].isin(['WP', 'WF']), 'after', None))
        mw = mw.dropna(subset=['when'])
        mw['term'] = mw['class_start'].map(_term_for_date)

        for r in mw.dropna(subset=['class_start']).itertuples(index=False):
            _dr_midterm_rows.append([r.class_start.strftime('%Y-%m-%d'), r.when])

        total = len(mw)
        before = int((mw['when'] == 'before').sum())
        after = int((mw['when'] == 'after').sum())
        by_term = {}
        for term, grp in mw.dropna(subset=['term']).groupby('term'):
            b = int((grp['when'] == 'before').sum())
            a = int((grp['when'] == 'after').sum())
            n = b + a
            by_term[term] = {"before_midterm": b, "after_midterm": a, "rate_before_midterm": dround_or_none(b / n) if n else None}
        midterm_withdrawals = {
            "before_midterm": before, "after_midterm": after, "total": total,
            "rate_before_midterm": dround_or_none(before / total) if total else None,
            "by_term": by_term,
        }

    # -----------------------------------------------------------------
    # 8d. PN -> AAS/ADN -> BSN Ladder Progression Rate. Felbry's methodology
    #     doc establishes the data (confirming the same Student ID recurs
    #     across program registrations) but doesn't finalize an exact
    #     formula, so this uses the most direct reading of "ladder rate":
    #     of students whose FIRST (earliest Start Date) program registration
    #     was Practical Nursing, what share later also registered in a
    #     higher rung (AAS/ADN and/or BSN)? "AASN PN-Test" is unmapped in
    #     LADDER_RUNG on purpose (a single-row test/junk record) and is
    #     dropped rather than counted.
    # -----------------------------------------------------------------
    ladder_rate = None
    ladder_raw = _load_and_concat(archive_root, 'ladder_rate')
    if not ladder_raw.empty:
        lr = ladder_raw.rename(columns={
            'Student Id Number': 'student_id', 'Program': 'program', 'Start Date': 'start_date',
        })
        lr = _dedupe_keep_latest(lr, [c for c in ['student_id', 'program', 'start_date'] if c in lr.columns])
        lr['start_date'] = to_date(lr['start_date'])
        lr['rung'] = lr['program'].map(LADDER_RUNG)
        lr = lr.dropna(subset=['rung', 'start_date'])

        if len(lr):
            first_rows = lr.sort_values('start_date').drop_duplicates('student_id', keep='first')
            base_rung = first_rows.set_index('student_id')['rung']
            max_rung = lr.groupby('student_id')['rung'].max()

            pn_origin = set(base_rung[base_rung == 1].index)
            reached_aas = {sid for sid in pn_origin if max_rung.get(sid, 0) >= 2}
            reached_bsn = {sid for sid in pn_origin if max_rung.get(sid, 0) >= 3}
            progressed = reached_aas | reached_bsn

            denom = len(pn_origin)
            ladder_rate = {
                "pn_origin_n": denom,
                "progressed_n": len(progressed),
                "reached_aas_n": len(reached_aas),
                "reached_bsn_n": len(reached_bsn),
                "rate": dround_or_none(len(progressed) / denom) if denom else None,
            }

    # -----------------------------------------------------------------
    # 8e. Faculty : Student Ratio (2026-10-11 batch) -- per Felbry's own
    #     methodology doc: grouped by class/section, distinct Student IDs
    #     determine enrollment and distinct REAL instructors determine
    #     faculty count. "TBD" is Orbund's placeholder for an unassigned
    #     instructor, not a real person, so it's excluded from the faculty
    #     count (counting it would understate real class-staffing load).
    #     Reported as a school-wide ratio per term: total distinct students
    #     in classes that term / total distinct real instructors that term.
    # -----------------------------------------------------------------
    faculty_ratio_by_term = {}
    faculty_ratio_raw = _load_and_concat(archive_root, 'faculty_ratio')
    if not faculty_ratio_raw.empty:
        fr = faculty_ratio_raw.rename(columns={
            'Student Id Number': 'student_id', 'Class Name': 'class_name',
            'Instructor Last Name': 'instr_last', 'Instructor First Name': 'instr_first',
            'Class Start Date': 'class_start',
        })
        key_cols = [c for c in ['student_id', 'class_name', 'class_start'] if c in fr.columns]
        if key_cols:
            fr = _dedupe_keep_latest(fr, key_cols)
        fr['class_start'] = to_date(fr['class_start'])
        fr['term'] = fr['class_start'].map(_term_for_date)
        fr['instructor'] = (fr['instr_last'].fillna('') + ' ' + fr['instr_first'].fillna('')).str.strip()
        fr['is_real_instructor'] = fr['instr_last'].notna() & ~fr['instr_last'].isin(['TBD', ''])

        for r in fr.dropna(subset=['class_start']).itertuples(index=False):
            _dr_faculty_rows.append([
                r.class_start.strftime('%Y-%m-%d'), r.student_id,
                r.instructor if r.is_real_instructor else None,
            ])

        for term, grp in fr.dropna(subset=['term']).groupby('term'):
            n_students = int(grp['student_id'].nunique())
            n_faculty = int(grp.loc[grp['is_real_instructor'], 'instructor'].nunique())
            faculty_ratio_by_term[term] = {
                "students": n_students, "faculty": n_faculty,
                "ratio": dround_or_none(n_students / n_faculty) if n_faculty else None,
            }

    # -----------------------------------------------------------------
    # 8f. Full-Time vs. Part-Time retention gap, credit-hour based
    #     (2026-10-11 batch) -- per Felbry's own methodology doc: sum each
    #     student's registered credits per term from the dedicated
    #     Full-Time-vs-Part-Time extract, classify Full-Time/Part-Time
    #     against FULL_TIME_CREDIT_THRESHOLD (see that constant's comment),
    #     then join that classification by Student ID to the SAME
    #     consecutive-term "retained into n+1" definition already used for
    #     the Overview retention rate. This supersedes the old self-reported
    #     "Enroll Type" (Full-time/Half-time) field as the authoritative
    #     source for the Equity page's Full-Time vs. Part-Time comparison,
    #     per Felbry's doc: "...used to classify the student as Full-Time or
    #     Part-Time...joined...to produce the Full-Time vs. Part-Time Gap."
    # -----------------------------------------------------------------
    retention_by_credit_load = {}
    ftpt_raw = _load_and_concat(archive_root, 'full_time_part_time')
    if not ftpt_raw.empty:
        fp = ftpt_raw.rename(columns={
            'Student Id Number': 'student_id', 'Course Number': 'course_no',
            'Credit': 'credit', 'Class Start Date': 'class_start',
        })
        key_cols = [c for c in ['student_id', 'course_no', 'class_start'] if c in fp.columns]
        if key_cols:
            fp = _dedupe_keep_latest(fp, key_cols)
        fp['class_start'] = to_date(fp['class_start'])
        fp['credit'] = pd.to_numeric(fp['credit'], errors='coerce')
        fp['term'] = fp['class_start'].map(_term_for_date)

        for r in fp.dropna(subset=['class_start', 'credit']).itertuples(index=False):
            _dr_ftpt_rows.append([r.class_start.strftime('%Y-%m-%d'), r.student_id, dround_or_none(r.credit, 2)])

        credits_by_student_term = (
            fp.dropna(subset=['term', 'credit']).groupby(['student_id', 'term'])['credit'].sum()
        )
        intensity = credits_by_student_term.apply(
            lambda c: 'Full-Time' if c >= FULL_TIME_CREDIT_THRESHOLD else 'Part-Time'
        )

        out = {'Full-Time': {'denom': 0, 'num': 0}, 'Part-Time': {'denom': 0, 'num': 0}}
        for i in range(len(TERM_ORDER) - 1):
            n, n1 = TERM_ORDER[i], TERM_ORDER[i + 1]
            sub_n = roster[roster[f'active_{n}']].drop_duplicates('student_id')
            ids_n1 = set(roster.loc[roster[f'active_{n1}'], 'student_id'])
            for sid in sub_n['student_id']:
                label = intensity.get((sid, n))
                if label is None:
                    continue
                out[label]['denom'] += 1
                if sid in ids_n1:
                    out[label]['num'] += 1
        for label in out:
            d = out[label]
            d['rate'] = (d['num'] / d['denom']) if d['denom'] else None
        retention_by_credit_load = out

    # -----------------------------------------------------------------
    # 8g. Enrollment composition by Age Band (2026-10-27 batch) -- per
    #     Felbry's own methodology doc: count each Student ID only once per
    #     semester, age calculated as of that term's official calendar
    #     start date. This is the SAME superior class-enrollment-based
    #     population source as faculty_ratio/full_time_part_time/
    #     retention_by_program (confirmed by an exact 187-student Fall 2024
    #     population match across all of them), so it is computed from its
    #     own file's population rather than joined through the roster.
    # -----------------------------------------------------------------
    enrollment_by_age_band_term = {}
    age_raw = _load_and_concat(archive_root, 'enrollment_by_age')
    if not age_raw.empty:
        ea = age_raw.rename(columns={
            'Student Id Number': 'student_id', 'Student Date of Birth': 'dob',
            'Class Start Date': 'class_start',
        })
        key_cols = [c for c in ['student_id', 'class_start'] if c in ea.columns]
        if key_cols:
            ea = _dedupe_keep_latest(ea, key_cols)
        ea['dob'] = to_date(ea['dob'])
        # Term comes from each row's own Class Start Date (same approach as
        # faculty_ratio/full_time_part_time above), NOT the Enrolled
        # Semester column -- that column is each student's original entry
        # cohort, not the term this particular class row belongs to.
        ea['class_start'] = to_date(ea['class_start'])
        ea['term'] = ea['class_start'].map(_term_for_date)

        # Raw per-row records for the custom date-range filter: age computed
        # as of the row's OWN Class Start Date (rather than a fixed term's
        # official start) -- the natural generalization of "age as of the
        # term's start" once terms are replaced by an arbitrary picked date.
        for r in ea.dropna(subset=['class_start', 'dob']).itertuples(index=False):
            age_years = (r.class_start - r.dob).days / 365.25
            band = _age_band(age_years)
            if band:
                _dr_age_rows.append([r.class_start.strftime('%Y-%m-%d'), r.student_id, band])

        ea = ea.dropna(subset=['term']).drop_duplicates(['student_id', 'term'])

        for term, grp in ea.groupby('term'):
            ref_start = term_calendar.get(term, {}).get('start')
            if ref_start is None:
                continue
            ages = (ref_start - grp['dob']).dt.days / 365.25
            bands = ages.map(_age_band).dropna()
            if len(bands):
                enrollment_by_age_band_term[term] = bands.value_counts().to_dict()

    # -----------------------------------------------------------------
    # 8h. Enrollment composition by Ethnicity (2026-10-27 batch) -- same
    #     per-semester, count-once-per-student rule and same population
    #     source as 8g above. Missing/unspecified values are kept as their
    #     own category rather than dropped or reassigned, per Felbry's doc.
    # -----------------------------------------------------------------
    enrollment_by_ethnicity_term = {}
    eth_raw = _load_and_concat(archive_root, 'enrollment_by_ethnicity')
    if not eth_raw.empty:
        et = eth_raw.rename(columns={
            'Student Id Number': 'student_id', 'Student Race/Ethnicity': 'ethnicity',
            'Class Start Date': 'class_start',
        })
        key_cols = [c for c in ['student_id', 'class_start'] if c in et.columns]
        if key_cols:
            et = _dedupe_keep_latest(et, key_cols)
        # Term from Class Start Date, not Enrolled Semester -- see the Age
        # Band section above for why.
        et['class_start'] = to_date(et['class_start'])
        et['term'] = et['class_start'].map(_term_for_date)
        et['ethnicity'] = et['ethnicity'].fillna('Unspecified')

        for r in et.dropna(subset=['class_start']).itertuples(index=False):
            _dr_ethnicity_rows.append([r.class_start.strftime('%Y-%m-%d'), r.student_id, r.ethnicity])

        et = et.dropna(subset=['term']).drop_duplicates(['student_id', 'term'])

        for term, grp in et.groupby('term'):
            enrollment_by_ethnicity_term[term] = grp['ethnicity'].value_counts().to_dict()

    # -----------------------------------------------------------------
    # 8i. Enrollment composition by Gender (2026-10-27 batch) -- same rule
    #     again, but this extract (an Orbund export artifact) carries no
    #     internal date or Enrolled-Semester column at all, so its term is
    #     read from the filename instead (_term_from_filename).
    # -----------------------------------------------------------------
    enrollment_by_gender_term = {}
    gen_raw = _load_and_concat(archive_root, 'enrollment_by_gender')
    if not gen_raw.empty:
        gn = gen_raw.rename(columns={
            'Student Id Number': 'student_id', 'Student Gender': 'gender',
        })
        gn['term'] = gn['_source_file'].map(_term_from_filename)
        key_cols = [c for c in ['student_id', 'term'] if c in gn.columns]
        if key_cols:
            gn = _dedupe_keep_latest(gn, key_cols)
        gn['gender'] = gn['gender'].fillna('Unspecified')
        gn = gn.dropna(subset=['term']).drop_duplicates(['student_id', 'term'])

        for term, grp in gn.groupby('term'):
            enrollment_by_gender_term[term] = grp['gender'].value_counts().to_dict()

    # -----------------------------------------------------------------
    # 8j. HS Diploma vs. GED retention gap (2026-10-27 batch) -- per
    #     Felbry's own methodology doc: "Student Highest Level of
    #     Education" is a stable per-student attribute (confirmed via the
    #     real data: zero conflicting values across a student's multiple
    #     rows), comprehensive across cohorts rather than per-term, so one
    #     row per student is joined to the roster by Student ID. Only
    #     "High School Diploma" and "GED" are classified here -- per the
    #     doc, other values (College, Associate's/Bachelor's/Graduate
    #     Degree, blank) are a separate population that is intentionally
    #     excluded rather than guessed into one of these two buckets. Uses
    #     the same pooled_retention_by() helper already used for the
    #     Full-Time/Part-Time and Program retention splits.
    # -----------------------------------------------------------------
    retention_by_hs_education = {}
    hs_raw = _load_and_concat(archive_root, 'hs_diploma_vs_ged')
    if not hs_raw.empty:
        hs = hs_raw.rename(columns={
            'Student Id Number': 'student_id',
            'Student Highest Level of Education': 'hs_education',
        })
        key_cols = [c for c in ['student_id', 'hs_education'] if c in hs.columns]
        if key_cols:
            hs = _dedupe_keep_latest(hs, key_cols)
        hs_by_student = (
            hs.dropna(subset=['hs_education'])
            .drop_duplicates('student_id')
            .set_index('student_id')['hs_education']
        )
        hs_group_map = hs_by_student[hs_by_student.isin(['High School Diploma', 'GED'])].to_dict()
        roster['hs_education_group'] = roster['student_id'].map(hs_group_map)
        retention_by_hs_education = pooled_retention_by('hs_education_group')

    # -----------------------------------------------------------------
    # 9. Completion proxy by enroll type.
    # -----------------------------------------------------------------
    completion_proxy = {}
    if 'enroll_type' in roster.columns:
        resolved = roster[roster['actually_started'] & roster['status'].isin(['Graduate', 'Withdrawn', 'Transfer', 'Inactive'])]
        if len(resolved):
            completion_proxy = resolved.groupby('enroll_type')['status'].apply(lambda s: (s == 'Graduate').mean()).to_dict()

    # -----------------------------------------------------------------
    # 10. Engagement (LMS) -- archived and deduped for future use, not yet
    #     scored into a KPI (mirrors the first-batch script, which also
    #     collected but did not score this data).
    # -----------------------------------------------------------------
    engagement = _load_and_concat(archive_root, 'engagement')
    engagement_rows_archived = 0
    if not engagement.empty:
        key_cols = [c for c in ['SIS User ID', 'Name'] if c in engagement.columns]
        if key_cols:
            engagement = _dedupe_keep_latest(engagement, key_cols)
        engagement_rows_archived = int(len(engagement))

    # -----------------------------------------------------------------
    # Assemble output (schema unchanged from build_real_data.py).
    # -----------------------------------------------------------------
    output = {
        "generated_at": pd.Timestamp.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        "term_order": TERM_ORDER,
        "term_calendar": {t: {"start": b["start"].strftime("%Y-%m-%d"), "end": b["end"].strftime("%Y-%m-%d")} for t, b in term_calendar.items()},
        "active_headcount_by_term": active_counts,
        "enrollment_by_program_term": {t: {k: int(v) for k, v in c.items()} for t, c in enrollment_by_program_term.items()},
        "retention": [
            {"from": r["from"], "to": r["to"], "denominator": r["denominator"], "retained": r["retained"], "rate": dround_or_none(r["rate"])}
            for r in retention
        ],
        "retention_by_enroll_type": {
            k: {"denominator": v["denom"], "retained": v["num"], "rate": dround_or_none(v["rate"])}
            for k, v in retention_by_enroll_type.items()
        },
        "retention_by_program": [
            {"from": r["from"], "to": r["to"], "program": r["program"], "denominator": r["denominator"], "retained": r["retained"], "rate": dround_or_none(r["rate"])}
            for r in retention_by_program
        ],
        "withdrawal_by_term": {
            t: {"count": v["count"], "denominator": v["denominator"], "rate": dround_or_none(v["rate"])}
            for t, v in withdrawal_by_term.items()
        },
        "withdrawal_reasons": reason_counter,
        "withdrawal_reasons_by_term": reasons_by_term,
        "course_pass_fail": {
            "overall_pass_rate": dround_or_none(overall_pass_rate),
            "graded_n": graded_n,
            "by_course": [
                {
                    "course_no": row["course_no"], "course_title": row["course_title"],
                    "n": int(row["n"]), "passes": int(row["passes"]),
                    "pass_rate": dround_or_none(row["pass_rate"]), "fail_rate": dround_or_none(row["fail_rate"])
                }
                for row in by_course_records
            ],
            "highest_failure_course": (
                {
                    "course_no": highest_failure["course_no"], "course_title": highest_failure["course_title"],
                    "fail_rate": dround_or_none(highest_failure["fail_rate"]), "n": int(highest_failure["n"])
                }
                if highest_failure is not None else None
            ),
        },
        "gpa_trend_by_cohort": [
            {"entry_cohort": row["entry_cohort"], "term": row["term"], "avg_gpa_points": dround_or_none(row["gpa_points"]), "n": int(row["count"])}
            for row in gpa_trend_records
        ],
        "attendance_by_term": {
            t: {"present": v["present"], "total_valid": v["total_valid"], "rate": dround_or_none(v["rate"])}
            for t, v in attendance_by_term.items()
        },
        "attendance_by_program_stage": {str(k): dround_or_none(v) for k, v in attendance_by_stage.items()},
        "absenteeism_hotspots": absenteeism_hotspots,
        "midterm_withdrawals": midterm_withdrawals,
        "ladder_rate": ladder_rate,
        "completion_proxy_by_enroll_type": {k: dround_or_none(v) for k, v in completion_proxy.items()},
        "faculty_ratio_by_term": faculty_ratio_by_term,
        "retention_by_credit_load": {
            k: {"denominator": v["denom"], "retained": v["num"], "rate": dround_or_none(v["rate"])}
            for k, v in retention_by_credit_load.items()
        },
        "full_time_credit_threshold": FULL_TIME_CREDIT_THRESHOLD,
        "retention_by_program_source": "class_enrollment" if len(rbp_active) else "registration_roster",
        "enrollment_coverage_check": enrollment_coverage_check,
        "enrollment_by_age_band_term": enrollment_by_age_band_term,
        "enrollment_by_ethnicity_term": enrollment_by_ethnicity_term,
        "enrollment_by_gender_term": enrollment_by_gender_term,
        "retention_by_hs_education": {
            k: {"denominator": v["denom"], "retained": v["num"], "rate": dround_or_none(v["rate"])}
            for k, v in retention_by_hs_education.items()
        },
        # True day-level data for the dashboard's From/To custom date-range
        # filter (2026-11 batch), computed CLIENT-SIDE in JS from these raw/
        # daily-aggregated records -- see dashboard_template.html's
        # computeCustomRangeMetrics(). Deliberately does NOT include anything
        # that compares two adjacent periods (Term-to-Term Retention,
        # Retention by Program/Credit-Load/HS-Education, Ladder Rate,
        # Absenteeism Hotspots by program-stage) -- those need two terms to
        # compare, which a single picked date range doesn't have; the
        # dashboard shows those as "Term view only" when a custom range is
        # active instead of inventing a non-standard definition for them.
        # Gender composition is also excluded: its source file carries no
        # internal date at all (see _term_from_filename above), so it can
        # only ever be shown per-term, never for an arbitrary date range.
        "date_range_data": {
            "bounds": {
                "min": min(
                    [d for d in [b["start"] for b in term_calendar.values()]], default=None
                ).strftime('%Y-%m-%d') if term_calendar else None,
                "max": max(
                    [b["end"] for b in term_calendar.values()], default=None
                ).strftime('%Y-%m-%d') if term_calendar else None,
            },
            "enrollment_spells": _dr_enrollment_spells,
            "withdrawals": _dr_withdrawals,
            "attendance_daily": _dr_attendance_daily,
            "academic_rows": _dr_academic_rows,
            "gpa_rows": _dr_gpa_rows,
            "age_rows": _dr_age_rows,
            "ethnicity_rows": _dr_ethnicity_rows,
            "faculty_rows": _dr_faculty_rows,
            "ftpt_rows": _dr_ftpt_rows,
            "midterm_rows": _dr_midterm_rows,
        },
        "_archive_summary": {
            "enrollment_files": len(_archive_files(archive_root, 'enrollment')),
            "withdrawal_files": len(_archive_files(archive_root, 'withdrawal')),
            "gradebook_files": len(_archive_files(archive_root, 'gradebook')),
            "attendance_files": len(_archive_files(archive_root, 'attendance')),
            "engagement_files": len(_archive_files(archive_root, 'engagement')),
            "engagement_rows_archived": engagement_rows_archived,
            "absenteeism_hotspots_files": len(_archive_files(archive_root, 'absenteeism_hotspots')),
            "academic_performance_files": len(_archive_files(archive_root, 'academic_performance')),
            "midterm_withdrawals_files": len(_archive_files(archive_root, 'midterm_withdrawals')),
            "gpa_trend_files": len(_archive_files(archive_root, 'gpa_trend')),
            "ladder_rate_files": len(_archive_files(archive_root, 'ladder_rate')),
            "faculty_ratio_files": len(_archive_files(archive_root, 'faculty_ratio')),
            "full_time_part_time_files": len(_archive_files(archive_root, 'full_time_part_time')),
            "retention_by_program_files": len(_archive_files(archive_root, 'retention_by_program')),
            "enrollment_by_age_files": len(_archive_files(archive_root, 'enrollment_by_age')),
            "enrollment_by_ethnicity_files": len(_archive_files(archive_root, 'enrollment_by_ethnicity')),
            "enrollment_by_gender_files": len(_archive_files(archive_root, 'enrollment_by_gender')),
            "hs_diploma_vs_ged_files": len(_archive_files(archive_root, 'hs_diploma_vs_ged')),
            "roster_rows": int(len(roster)),
            "roster_unique_students": int(roster['student_id'].nunique()),
        },
    }
    return output


def write_kpi_output(archive_root: str = "data_archive", out_path: str | None = None) -> dict:
    """Runs the pipeline and writes the result to
    data_archive/kpi_output/REAL_DATA.json (the exact path/filename the
    dashboard already expects)."""
    output = run_pipeline(archive_root)
    out_path = out_path or os.path.join(archive_root, "kpi_output", "REAL_DATA.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(output, f, indent=2)
    return output


if __name__ == "__main__":
    result = write_kpi_output()
    print(json.dumps(result["_archive_summary"], indent=2))
