"""
Duplicate-upload detection + the "pending flags" gate that disables Run
Analysis until any flagged duplicate has been reviewed on the Upload Data
page (Task #10, 2026-10-27 batch).

Why this exists, and how it's different from the automatic dedup pipeline.py
already does: pipeline.py's `_dedupe_keep_latest()` silently keeps only the
most-recently-uploaded copy of a duplicated row when it computes the KPIs --
that protects the NUMBERS from being double-counted, but it's silent. A
staff member who accidentally re-uploads an old export, or uploads a new
export that overlaps a previous one more than they realize, would never
know. This module makes that visible instead: it flags a newly uploaded
file whose row content substantially overlaps something already archived
for that type, and keeps a small persisted record of that flag until a
staff member explicitly reviews and dismisses it -- Run Analysis stays
disabled the whole time, per Felbry's own request ("run analytics would be
deactivated... run analytics only comes up once upload data has been
validated").

"Duplicate content" here means an exact-value row match (every column's
value the same), not just a shared key column -- a legitimate correction
(same student, same term, different grade) must NOT be flagged as a
duplicate, only a genuine re-send of data already on file.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

import pandas as pd

from detectors import read_any

PENDING_FLAGS_PATH = os.path.join("data_archive", "_pending_duplicate_flags.json")

# How much of a newly uploaded file has to exactly match already-archived
# rows before it's flagged. Deliberately not 100% -- a file that mostly
# re-sends old data but adds a few genuinely new rows (e.g. a "corrected"
# re-export) is just as worth a human look as an exact re-upload.
DUPLICATE_ROW_SHARE_THRESHOLD = 0.20


@dataclass
class DuplicateCheckResult:
    total_rows: int
    duplicate_rows: int
    duplicate_share: float
    is_flagged: bool
    sample_duplicate_rows: list = field(default_factory=list)


def _row_signatures(df: pd.DataFrame) -> set[tuple]:
    """A content-identity signature per row: every column's value (as a
    string, so a float 12.0 and an int 12 read from different file formats
    still compare equal), sorted by column name so column order doesn't
    matter. Internal bookkeeping columns some loaders add aren't present on
    a freshly-read upload, but are stripped defensively anyway."""
    cols = sorted(c for c in df.columns if not str(c).startswith("_"))
    sub = df[cols]
    out = set()
    for row in sub.itertuples(index=False, name=None):
        out.add(tuple("" if pd.isna(v) else str(v) for v in row))
    return out


def _archived_signatures(type_name: str, archive_root: str = "data_archive") -> set[tuple]:
    folder = os.path.join(archive_root, type_name)
    if not os.path.isdir(folder):
        return set()
    sigs: set[tuple] = set()
    for fname in sorted(os.listdir(folder)):
        if fname.startswith("."):
            continue
        path = os.path.join(folder, fname)
        try:
            with open(path, "rb") as f:
                df = read_any(f.read(), fname)
        except Exception:
            # An unreadable archived file shouldn't block the duplicate
            # check for a new upload -- just skip it for this comparison.
            continue
        sigs |= _row_signatures(df)
    return sigs


def find_duplicate_rows(
    file_bytes: bytes, filename: str, chosen_type: str, archive_root: str = "data_archive"
) -> DuplicateCheckResult:
    """Checks one not-yet-saved upload against everything already archived
    under `chosen_type`. Returns a DuplicateCheckResult; `is_flagged` is
    True once the share of exactly-duplicated rows meets
    DUPLICATE_ROW_SHARE_THRESHOLD."""
    df = read_any(file_bytes, filename)
    new_sigs_list = []
    cols = sorted(c for c in df.columns if not str(c).startswith("_"))
    sub = df[cols]
    for row in sub.itertuples(index=False, name=None):
        new_sigs_list.append(tuple("" if pd.isna(v) else str(v) for v in row))

    total = len(new_sigs_list)
    if total == 0:
        return DuplicateCheckResult(0, 0, 0.0, False)

    archived = _archived_signatures(chosen_type, archive_root)
    if not archived:
        return DuplicateCheckResult(total, 0, 0.0, False)

    dup_count = 0
    sample = []
    for sig, row in zip(new_sigs_list, sub.itertuples(index=False, name=None)):
        if sig in archived:
            dup_count += 1
            if len(sample) < 5:
                sample.append(dict(zip(cols, row)))

    share = dup_count / total
    return DuplicateCheckResult(
        total_rows=total,
        duplicate_rows=dup_count,
        duplicate_share=share,
        is_flagged=share >= DUPLICATE_ROW_SHARE_THRESHOLD,
        sample_duplicate_rows=sample,
    )


# ---------------------------------------------------------------------------
# Persisted pending-flags store -- a small JSON file alongside the archive,
# backed up to GitHub the same way everything else in data_archive/ is (via
# git_sync's commit_and_push on whatever paths the caller passes it).
# ---------------------------------------------------------------------------

def _load_flags(path: str = PENDING_FLAGS_PATH) -> list[dict]:
    if not os.path.exists(path):
        return []
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return []


def _save_flags(flags: list[dict], path: str = PENDING_FLAGS_PATH) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(flags, f, indent=2)


def add_pending_flag(
    filename: str, data_type: str, result: DuplicateCheckResult, path: str = PENDING_FLAGS_PATH
) -> None:
    flags = _load_flags(path)
    flags.append({
        "filename": filename,
        "data_type": data_type,
        "duplicate_rows": result.duplicate_rows,
        "total_rows": result.total_rows,
        "duplicate_share": round(result.duplicate_share, 4),
        "flagged_at": pd.Timestamp.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
    })
    _save_flags(flags, path)


def pending_flags(path: str = PENDING_FLAGS_PATH) -> list[dict]:
    return _load_flags(path)


def resolve_flag(index: int, path: str = PENDING_FLAGS_PATH) -> None:
    """Marks one flagged entry as reviewed -- removes it from the pending
    list. Run Analysis unlocks again once the list is empty."""
    flags = _load_flags(path)
    if 0 <= index < len(flags):
        flags.pop(index)
        _save_flags(flags, path)


def resolve_all_flags(path: str = PENDING_FLAGS_PATH) -> None:
    _save_flags([], path)


def archive_has_pending_duplicates(path: str = PENDING_FLAGS_PATH) -> bool:
    return len(_load_flags(path)) > 0
