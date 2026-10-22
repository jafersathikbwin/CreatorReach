"""CreatorReach - find YouTube creators, score them, write pitches, send and track outreach."""

from __future__ import annotations

import hmac
import sys
from pathlib import Path
from typing import Optional

import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import get_settings  # noqa: E402
from src.database import get_stats, init_db  # noqa: E402
from src.ui import APP_NAME, APP_TAGLINE, inject_css  # noqa: E402

st.set_page_config(
    page_title=APP_NAME,
    page_icon="◆",
    layout="wide",
    initial_sidebar_state="collapsed",
)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def require_login() -> None:
    """Optional password gate. Active only when APP_PASSWORD is set."""
    password = get_settings().app_password
    if not password or st.session_state.get("authed"):
        return
    st.markdown(f"## {APP_NAME}")
    st.caption("This workspace is password protected.")
    with st.form("login_form"):
        entered = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Unlock")
    if submitted:
        if hmac.compare_digest(entered.encode("utf-8"), password.encode("utf-8")):
            st.session_state["authed"] = True
            st.rerun()
        else:
            st.error("Wrong password.")
    st.stop()


def flash(message: str) -> None:
    st.session_state["flash"] = message


def render_header() -> None:
    stats = get_stats()
    st.markdown(
        f"""
        <div class="ige-hero">
          <div class="ige-hero-left">
            <div class="ige-mark">CR</div>
            <div>
              <p class="ige-title">{APP_NAME}</p>
              <p class="ige-sub">{APP_TAGLINE}</p>
            </div>
          </div>
          <div class="ige-pill">{stats['total']} leads · {stats['priority_a']} priority A</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


# --------------------------------------------------------------------------- #
def main() -> None:
    inject_css()
    require_login()
    init_db()
    render_header()

    message = st.session_state.pop("flash", None)
    if message:
        st.success(message)


main()
