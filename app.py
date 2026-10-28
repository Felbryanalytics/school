"""
Felbry College KPI System -- entry point.

This script's only job is the shared sign-in gate, then an immediate
redirect to the Dashboard page, which is now the single landing experience
for the whole tool (its own sidebar IS the app's unified navigation -- see
dashboard_template.html's `.sidebar`/`.nav-group` and this module's
auth.render_sidebar()). The old "what this tool does" welcome content that
used to live here has moved to its own page, reachable from the sidebar's
Analytics group as "About Tool" (pages/4_About_Tool.py).

WHO CAN SEE THIS APP: access control is configured on Streamlit Community
Cloud's side (App -> Settings -> Sharing -> Who can view this app), not in
this code. When that is set to "Only specific people" with the school's
staff emails listed, Streamlit itself shows a Google sign-in screen before
anyone reaches so much as this page -- nobody outside that list can open the
app even with the direct link. See README.md for the exact setup steps.
"""
import os
import sys

import streamlit as st

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "analysis"))

from auth import require_login  # noqa: E402

st.set_page_config(page_title="Felbry College KPI System", page_icon="🎓", layout="wide")

# Gate the ENTIRE app here, before anything else renders (including the
# redirect below) -- this is the one shared sign-in check every page in
# pages/ also calls first, via st.session_state.
require_login()

st.switch_page("pages/3_Dashboard.py")
