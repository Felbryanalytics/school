"""
Shared sign-in gate + Felbry College branding for every page of the
Streamlit app (app.py and all of pages/*.py).

Why this exists: the dashboard page's own HTML (dashboard_template.html)
already had a branded email/password overlay, but that overlay lives
*inside* the Dashboard page's embedded HTML -- it never protected the
Upload Data or Run Analysis pages at all, and it only ever looked like
Felbry College once you were already on the Dashboard page. This module
fixes both: `require_login()` gates every page (including the two that
were previously wide open) from a single shared session-state flag, and
`inject_branding()` applies the same maroon/teal Felbry look to the
Streamlit chrome itself (buttons, inputs, the top banner), not just the
HTML dashboard.

This is a convenience layer, NOT the real access control -- same caveat
as the dashboard's original password gate: the password is visible to
anyone who reads this file, so it mainly deters casual link-sharing. The
actual access control for the deployed app is Streamlit Community Cloud's
own "Only specific people" viewer allowlist (Settings -> Sharing), which
shows a real Google sign-in before this app even loads -- see README.md.
This gate is an additional, explicit layer the user asked for on top of
that, consistent with the same hardcoded password ("admin") already used
for the standalone dashboard Artifact link, which has no backend at all.
"""
from __future__ import annotations

import base64
import os

import streamlit as st

LOGIN_PASSWORD = "admin"

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOGO_PATH = os.path.join(_REPO_ROOT, "felbry_logo.png")

BRAND_MAROON = "#83010c"
BRAND_MAROON_DARK = "#5e0109"
BRAND_TEAL = "#5d9ab6"
BRAND_NEUTRAL = "#f4f4f4"


@st.cache_data(show_spinner=False)
def _logo_b64() -> str | None:
    try:
        with open(_LOGO_PATH, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    except OSError:
        return None


def _global_css() -> str:
    """CSS applied on every page, logged in or not: Felbry colors on top of
    Streamlit's own widgets (buttons, inputs, tabs, metrics, the sidebar),
    plus hiding the auto-generated page list in the sidebar until the
    viewer is signed in (so the app's structure isn't visible pre-login)."""
    return f"""
    <style>
      :root {{
        --felbry-maroon: {BRAND_MAROON};
        --felbry-maroon-dark: {BRAND_MAROON_DARK};
        --felbry-teal: {BRAND_TEAL};
      }}
      /* Streamlit's own auto-generated page-list nav is hidden at ALL times
         (not just pre-login) -- it's fully replaced by the single unified
         sidebar this module draws instead (render_sidebar() below, or the
         Dashboard page's own embedded sidebar), so showing both would be
         the confusing double-navigation the unified sidebar exists to fix. */
      [data-testid="stSidebarNav"] {{ display: none; }}
      /* Buttons */
      .stButton > button, .stDownloadButton > button, .stFormSubmitButton > button {{
        background-color: var(--felbry-maroon);
        color: #fff;
        border: 1px solid var(--felbry-maroon);
        border-radius: 8px;
      }}
      .stButton > button:hover, .stDownloadButton > button:hover,
      .stFormSubmitButton > button:hover {{
        background-color: var(--felbry-maroon-dark);
        border-color: var(--felbry-maroon-dark);
        color: #fff;
      }}
      .stButton > button:disabled {{
        background-color: #c9c9c9; border-color: #c9c9c9; color: #777;
      }}
      /* Inputs, selects, file uploader focus rings */
      input:focus, textarea:focus, [data-baseweb="select"]:focus-within,
      [data-testid="stFileUploaderDropzone"]:focus-within {{
        outline: none !important;
        box-shadow: 0 0 0 2px var(--felbry-teal) !important;
        border-color: var(--felbry-teal) !important;
      }}
      /* Progress / spinner accents */
      .stProgress > div > div > div > div {{ background-color: var(--felbry-teal); }}
      [data-testid="stSpinner"] svg {{ color: var(--felbry-maroon); }}
      /* Sidebar */
      [data-testid="stSidebar"] {{
        background-color: #fbfafa;
        border-right: 1px solid #e8e3e3;
      }}
      /* Links */
      a {{ color: var(--felbry-maroon); }}
      /* Metric labels/values pick up a touch of brand color */
      [data-testid="stMetricValue"] {{ color: var(--felbry-maroon-dark); }}
    </style>
    """


def inject_branding(page_label: str = "", show_banner: bool = True) -> None:
    """Call once near the top of every page (after st.set_page_config and
    require_login()). Applies the shared brand CSS (buttons, inputs, sidebar)
    and, by default, draws a slim maroon banner with the real Felbry College
    logo. `page_label` is an optional right-aligned tag (e.g. "Upload Data")
    shown next to the logo so staff always know which page they're on.

    `show_banner=False` skips that banner -- used only by the Dashboard page
    (see pages/3_Dashboard.py), whose embedded HTML already draws its own
    full-width logo/header as part of its own sidebar. Drawing THIS banner on
    top of that one produced the double-header look a staff screenshot
    caught (one maroon strip from this function, a second one inside the
    embedded dashboard) -- show_banner=False plus inject_fullbleed_dashboard_css()
    below is the fix: only the dashboard's own header is shown."""
    st.markdown(_global_css(), unsafe_allow_html=True)
    if not show_banner:
        return
    logo_b64 = _logo_b64()
    logo_html = (
        f'<img src="data:image/png;base64,{logo_b64}" style="height:38px;width:auto;display:block;" />'
        if logo_b64 else
        '<span style="color:#fff;font-weight:700;font-size:15px;">Felbry College</span>'
    )
    label_html = (
        f'<span style="color:#f2d9da;font-size:12.5px;font-weight:600;'
        f'letter-spacing:.02em;">{page_label}</span>'
        if page_label else ""
    )
    st.markdown(
        f"""
        <div style="background:var(--felbry-maroon,{BRAND_MAROON});
                    margin:-1rem -1rem 1.2rem -1rem;
                    padding:12px 28px;
                    display:flex; align-items:center; justify-content:space-between;
                    border-bottom:3px solid var(--felbry-teal,{BRAND_TEAL});">
          <div style="display:flex;align-items:center;gap:12px;">
            {logo_html}
            <span style="color:#fff;font-size:13px;font-weight:600;opacity:.92;">
              KPI System
            </span>
          </div>
          {label_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def require_login() -> None:
    """Gate the ENTIRE page behind a single shared sign-in check, backed by
    st.session_state (shared across every page of the app within one
    browser session). Must be the first thing called after
    st.set_page_config() on every page -- app.py and all of pages/*.py --
    so none of them (including Upload Data / Run Analysis, which previously
    had no gate at all) render anything before the viewer signs in once."""
    if st.session_state.get("felbry_authed"):
        return

    st.markdown(_global_css(), unsafe_allow_html=True)
    logo_b64 = _logo_b64()
    logo_html = (
        f'<img src="data:image/png;base64,{logo_b64}" style="width:100%;max-width:220px;height:auto;display:block;margin:0 auto;" />'
        if logo_b64 else
        '<div style="color:#fff;font-weight:700;font-size:20px;text-align:center;">Felbry College</div>'
    )
    st.markdown(
        f"""
        <div style="max-width:380px;margin:9vh auto 0;border-radius:12px;overflow:hidden;
                    box-shadow:0 2px 24px rgba(0,0,0,.12);border:1px solid #e8e3e3;">
          <div style="background:{BRAND_MAROON};padding:26px 24px;">
            {logo_html}
          </div>
          <div style="background:#fff;padding:18px 24px 6px;text-align:center;
                      font-size:12.5px;color:#6b6b6b;">
            Operations &amp; Student Success Dashboard
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown(
        '<p style="text-align:center;color:#999;font-size:11px;margin-top:18px;">'
        "Felbry College staff only</p>",
        unsafe_allow_html=True,
    )

    _, mid, _ = st.columns([1, 1.4, 1])
    with mid:
        with st.form("felbry_login_form"):
            email = st.text_input("Email")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in", use_container_width=True)

        if submitted:
            if not email.strip():
                st.error("Please enter an email address.")
            elif password != LOGIN_PASSWORD:
                st.error("Incorrect password.")
            else:
                st.session_state["felbry_authed"] = True
                st.session_state["felbry_email"] = email.strip()
                st.rerun()

    st.stop()


# (icon, label, page path, key) for the Analytics group -- page paths match
# the filenames under pages/, exactly what st.page_link() (and the existing
# st.page_link call already in Run_Analysis.py) expects.
_ANALYTICS_ITEMS = [
    ("ℹ️", "About Tool", "pages/4_About_Tool.py", "about"),
    ("📤", "Upload Data", "pages/1_Upload_Data.py", "upload"),
    ("🔄", "Run Analysis", "pages/2_Run_Analysis.py", "run"),
]


def _sidebar_nav_css() -> str:
    """Light styling for render_sidebar()'s group label, layered on top of
    Streamlit's own st.page_link widgets (which can't be replaced with raw
    HTML -- see render_sidebar()'s docstring for why)."""
    return f"""
    <style>
      [data-testid="stSidebarContent"] {{ padding-top: 0; }}
      .felbry-nav-group-label {{
        font-size: 10.5px; text-transform: uppercase; letter-spacing:.06em;
        color: #8a8a8a; margin: 14px 2px 6px; font-weight:700;
      }}
    </style>
    """


def render_sidebar(active_analytics: str | None = None) -> None:
    """Draws the ONE unified sidebar nav shared by every page except the
    Dashboard page itself (which carries the matching look inside its own
    embedded HTML instead -- see dashboard_template.html's `.sidebar` and
    its 8-tab nav, extended with a matching Analytics group there). Call
    this instead of (just before) sidebar_signout() on About Tool / Upload
    Data / Run Analysis.

    Uses st.page_link() rather than raw `<a href>` HTML -- that was the
    first approach tried, and it silently broke the whole point of a
    unified nav: a plain anchor tag is a full browser navigation, which
    opens a brand new Streamlit session with empty session_state, signing
    the viewer back out on every single click. st.page_link() is Streamlit's
    own client-side route, which doesn't reload the page and keeps the
    session (and sign-in) intact -- the exact same reason the Dashboard
    page's embedded content can't just set `target="_top"` either (that
    sandboxed iframe has no permission to navigate the top-level page at
    all, by design, with no workaround).

    One consequence: since st.page_link's target must be a real page path,
    not a page-plus-tab deep link, there's no way to jump straight from this
    sidebar into one specific Dashboard tab (e.g. "Enrollment & Admissions")
    the way the Dashboard's OWN internal sidebar can switch tabs client-side.
    So this draws a single "Dashboard" link here, not 8 duplicate ones that
    would silently all land on Overview regardless of label -- once on the
    Dashboard, its own full 8-tab sidebar takes over.

    `active_analytics` highlights and auto-expands the Analytics group for
    whichever of those 3 pages is currently showing -- one of 'about',
    'upload', 'run', or None."""
    with st.sidebar:
        st.markdown(_sidebar_nav_css(), unsafe_allow_html=True)
        st.markdown('<div class="felbry-nav-group-label">Dashboard</div>', unsafe_allow_html=True)
        st.page_link("pages/3_Dashboard.py", label="Dashboard", icon="📊")

        with st.expander("Analytics", expanded=bool(active_analytics)):
            for icon, label, path, key in _ANALYTICS_ITEMS:
                st.page_link(
                    path, label=label, icon=icon,
                    disabled=(key == active_analytics),
                    help="Current page" if key == active_analytics else None,
                )


def sidebar_signout() -> None:
    """Optional small sign-out control -- call after inject_branding() on
    any page. Clears the shared session flag so the next page render (this
    page, on rerun, or any other page the viewer switches to) shows the
    login gate again."""
    with st.sidebar:
        st.divider()
        email = st.session_state.get("felbry_email")
        if email:
            st.caption(f"Signed in as **{email}**")
        if st.button("Sign out", use_container_width=True):
            st.session_state.pop("felbry_authed", None)
            st.session_state.pop("felbry_email", None)
            st.rerun()


def inject_fullbleed_dashboard_css() -> None:
    """Makes the Dashboard page look like the standalone claude.ai Artifact
    rather than "a Streamlit app with a dashboard embedded in it": hides
    every piece of Streamlit's own chrome (its native top header/menu, its
    outer sidebar, and the default content padding), and stretches the
    embedded dashboard's iframe to fill the entire browser viewport. Call
    this ONCE, near the top of pages/3_Dashboard.py, instead of
    render_sidebar()/sidebar_signout() -- the embedded dashboard already has
    its own full sidebar and header, so showing Streamlit's on top of it is
    exactly the double-nav/double-banner bug a staff screenshot caught.

    Because the outer sidebar (and with it, the normal Sign out button) is
    now hidden entirely, pair this with render_floating_signout() so signing
    out is still possible from this page."""
    st.markdown(
        """
        <style>
          /* Streamlit's own top header/hamburger-menu/footer and outer
             sidebar -- all replaced by the embedded dashboard's own header
             and sidebar, so none of this should ever be visible here. */
          header[data-testid="stHeader"], #MainMenu, footer {
            display: none !important;
          }
          [data-testid="stSidebar"], [data-testid="collapsedControl"] {
            display: none !important;
          }
          /* Remove Streamlit's default content padding so the embedded
             dashboard's iframe can run edge-to-edge instead of sitting in
             an inset content column. */
          .block-container {
            padding: 0 !important;
            margin: 0 !important;
            max-width: 100% !important;
          }
          div[data-testid="stAppViewContainer"] > .main {
            padding: 0 !important;
          }
          /* The embedded dashboard's iframe itself: override Streamlit's
             inline height/width (it sets `style="height:...px"` directly on
             the tag) so it fills the whole viewport like a real page,
             scrolling internally rather than Streamlit scrolling around it. */
          iframe {
            position: fixed !important;
            top: 0 !important;
            left: 0 !important;
            width: 100vw !important;
            height: 100vh !important;
            border: none !important;
          }
          html, body {
            overflow: hidden !important;
          }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_floating_signout() -> None:
    """A small "Sign out" control pinned to the top-right corner of the
    browser viewport, floating above the embedded dashboard's iframe. Use
    this on the Dashboard page in place of sidebar_signout() -- that one
    lives inside Streamlit's outer sidebar, which inject_fullbleed_dashboard_css()
    hides entirely on this page, so a viewer would otherwise have no way to
    sign out without leaving the Dashboard page first."""
    with st.container(key="felbry_floating_signout"):
        email = st.session_state.get("felbry_email")
        label = f"Sign out ({email})" if email else "Sign out"
        if st.button(label, key="felbry_floating_signout_btn"):
            st.session_state.pop("felbry_authed", None)
            st.session_state.pop("felbry_email", None)
            st.rerun()
    st.markdown(
        """
        <style>
          /* Streamlit's own stVerticalBlock wrapper for this container keeps
             its full page width even once we set position:fixed -- only its
             RIGHT edge moved to the fixed offset, while its LEFT edge stayed
             off-screen, leaving the bulk of this (invisible, background-less)
             div spanning the entire top of the page at z-index 1000000. That
             transparent strip used to sit directly on top of the dashboard's
             own filter bar and swallow every click aimed at it -- not a
             filter bug, a stray full-width hit target. Fixed two ways,
             belt-and-suspenders: (1) width:fit-content so the box shrinks
             back down to just the button, and (2) pointer-events disabled on
             the big outer box and re-enabled only on the button itself, so
             even if a future Streamlit layout change widens the box again,
             nothing underneath it can be blocked.

             Pinned to the BOTTOM-right corner rather than top-right: even
             once it was click-through-safe and correctly sized, sitting at
             top-right still visually overlapped the dashboard's own filter
             bar (From/To date inputs, Apply/Reset) on top of the iframe,
             per a staff screenshot -- the dashboard's own header has no
             reserved space for anything else up there. Bottom-right is clear
             of the dashboard's header, filter bar, AND its own content on
             every page. */
          .st-key-felbry_floating_signout {
            position: fixed !important;
            top: auto !important;
            bottom: 14px !important;
            right: 18px !important;
            left: auto !important;
            width: fit-content !important;
            z-index: 1000000 !important;
            pointer-events: none !important;
          }
          .st-key-felbry_floating_signout .stButton > button {
            pointer-events: auto !important;
            box-shadow: 0 2px 10px rgba(0,0,0,.25);
            font-size: 12.5px;
            padding: 0.25rem 0.9rem;
          }
        </style>
        """,
        unsafe_allow_html=True,
    )
