"""
Dashboard page.

By design this page does exactly two things: a quick, lightweight pull of
the latest saved KPI file from permanent storage (so it reflects the most
recent "Run Analysis" from anyone, on any device), and then displays it.
It NEVER recomputes any KPI itself -- that only ever happens on the Run
Analysis page -- which is what keeps this page opening instantly no matter
how large the underlying data archive has grown.

The dashboard's design (charts, filters, dark mode, the Documentation page
explaining exactly how each number is calculated) is the same standalone
HTML/CSS/JS dashboard built earlier in this project; this page just embeds
it with the latest numbers filled in.
"""
import os
import sys

import streamlit as st
import streamlit.components.v1 as components

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "analysis"))

from render_dashboard import render_dashboard_html, RenderError  # noqa: E402
from git_sync import pull_latest, sync_configured, GitSyncError  # noqa: E402
from auth import (  # noqa: E402
    require_login, inject_branding, inject_fullbleed_dashboard_css, render_floating_signout,
)

st.set_page_config(
    page_title="Dashboard -- Felbry KPI System", page_icon="📊", layout="wide",
    # Collapsed (and, below, fully hidden) because the embedded dashboard
    # HTML draws its OWN full sidebar (brand, 8 content tabs, and the
    # Analytics group used to reach About Tool / Upload Data / Run Analysis)
    # -- that IS the unified nav for the whole tool now. Streamlit's native
    # sidebar/header are hidden entirely on this page (inject_fullbleed_dashboard_css,
    # below) rather than just collapsed, so there is exactly one sidebar and
    # one header visible -- the dashboard's own -- matching the standalone
    # claude.ai Artifact look staff are used to, instead of the double
    # sidebar/double banner a staff screenshot caught.
    initial_sidebar_state="collapsed",
)

# Gate at the Streamlit level, same as every other page. Because this page
# already enforces that gate, the embedded HTML below is told to skip its
# OWN separate login overlay (skip_login_gate=True) -- otherwise staff would
# have to sign in a second time just to view the dashboard they already
# unlocked on the landing page.
require_login()
# show_banner=False: the embedded dashboard HTML already has its own header
# (the Felbry logo block at the top of its own sidebar) -- drawing this
# page's separate maroon "KPI System" banner on top of that one was exactly
# the double-banner bug reported from a screenshot. inject_branding() is
# still called (not skipped outright) so the shared button/input CSS used by
# the floating sign-out control below is applied.
inject_branding("Dashboard", show_banner=False)
inject_fullbleed_dashboard_css()
render_floating_signout()

# A quick metadata pull only -- this is a fast git fetch of already-computed
# numbers, not a recalculation, so it doesn't slow this page down.
if sync_configured():
    try:
        pull_latest()
    except GitSyncError:
        pass  # don't block viewing whatever is already on disk locally

try:
    html = render_dashboard_html(skip_login_gate=True)
except RenderError as e:
    st.title("📊 Dashboard")
    st.info(str(e), icon="ℹ️")
    st.stop()

components.html(html, height=1600, scrolling=True)
