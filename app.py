"""CreatorReach - find YouTube creators, score them, write pitches, send and track outreach."""

from __future__ import annotations

import hmac
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import get_settings  # noqa: E402
from src.database import count_sent_today, get_stats, init_db, mark_failed, mark_sent  # noqa: E402
from src.mailer import SmtpConfig, default_subject, is_valid_email, send_many  # noqa: E402
from src.ui import APP_NAME, APP_TAGLINE, inject_css, stretch  # noqa: E402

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


def smtp_config() -> SmtpConfig:
    return SmtpConfig.from_settings(get_settings())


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
# Sending
# --------------------------------------------------------------------------- #
def select_sendable(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Drop rows that must not be emailed. Returns (sendable, human-readable skip reasons)."""
    ok: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for row in rows:
        name = row.get("channel_name") or row.get("channel_id")
        if row.get("stage") == "do_not_contact":
            skipped.append(f"{name}: marked Do Not Contact")
        elif row.get("email_status") == "sent":
            skipped.append(f"{name}: already emailed")
        elif not is_valid_email(row.get("email") or ""):
            skipped.append(f"{name}: no valid email")
        elif not (row.get("pitch_draft") or "").strip():
            skipped.append(f"{name}: empty pitch")
        else:
            ok.append(row)
    return ok, skipped


def send_leads(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Send with throttling and the daily cap; persist every result immediately."""
    settings = get_settings()
    cfg = SmtpConfig.from_settings(settings)
    remaining = max(settings.daily_send_limit - count_sent_today(), 0)
    items = [
        {
            "channel_id": r["channel_id"],
            "channel_name": r.get("channel_name", ""),
            "to": r["email"],
            "subject": default_subject(r.get("channel_name", ""), settings.brand_name),
            "body": r["pitch_draft"],
        }
        for r in rows
    ]
    bar = st.progress(0.0, text="Starting…")

    def on_progress(done: int, total: int, message: str) -> None:
        bar.progress(min(done / max(total, 1), 1.0), text=message)

    def on_result(result: Dict[str, Any]) -> None:
        if result["ok"]:
            mark_sent(result["channel_id"])
        elif not result.get("skipped"):
            mark_failed(result["channel_id"], result["error"])

    results = send_many(
        cfg,
        items,
        delay_seconds=settings.send_delay_seconds,
        max_to_send=remaining,
        on_progress=on_progress,
        on_result=on_result,
    )
    bar.empty()
    return results


def render_send_report(results: List[Dict[str, Any]]) -> None:
    sent = sum(1 for r in results if r["ok"])
    skipped = sum(1 for r in results if r.get("skipped"))
    failed = len(results) - sent - skipped
    st.success(f"Sent {sent} · Failed {failed} · Skipped (daily limit) {skipped}")
    problems = [r for r in results if not r["ok"]]
    if problems:
        with st.expander(f"{len(problems)} message(s) not sent - see reasons", expanded=True):
            stretch(
                st.dataframe,
                pd.DataFrame(problems)[["channel_name", "to", "error"]],
                hide_index=True,
            )


def maybe_auto_send(leads: List[Dict[str, Any]]) -> None:
    """Auto-send for freshly scraped leads (off by default; honours throttle and daily cap)."""
    if not st.session_state.get("auto_send_emails", False):
        return
    cfg = smtp_config()
    if not cfg.configured:
        st.warning("Auto-send is on, but SMTP is not configured in Settings.")
        return
    sendable, _ = select_sendable(leads)
    if not sendable:
        st.info("Auto-send: no emailable leads in this batch.")
        return
    render_send_report(send_leads(sendable))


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
