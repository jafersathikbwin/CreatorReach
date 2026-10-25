"""CreatorReach - find YouTube creators, score them, write pitches, send and track outreach."""

from __future__ import annotations

import hmac
import html
import io
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import get_settings, save_env_values  # noqa: E402
from src.database import (  # noqa: E402
    PIPELINE_STAGES,
    count_sent_today,
    get_lead,
    get_paused_search,
    get_search_state,
    get_stats,
    init_db,
    mark_failed,
    mark_sent,
    primary_contact,
    query_leads,
    update_lead_crm,
    upsert_pitch,
)
from src.export import safe_export_frame  # noqa: E402
from src.llm_pipeline import generate_pitches_bulk  # noqa: E402
from src.mailer import (  # noqa: E402
    MailError,
    SmtpConfig,
    default_subject,
    is_valid_email,
    send_many,
    send_one,
    test_connection,
)
from src.ui import APP_NAME, APP_TAGLINE, banner, inject_css, metric_row, stretch  # noqa: E402
from src.youtube_client import (  # noqa: E402
    DEFAULT_MAX_SUBS,
    DEFAULT_MIN_SUBS,
    QuotaExceededError,
    fetch_leads,
    map_geo_to_region_codes,
)

st.set_page_config(
    page_title=APP_NAME,
    page_icon="◆",
    layout="wide",
    initial_sidebar_state="collapsed",
)

GEO_COUNTRY_OPTIONS = [
    "United States", "United Kingdom", "Canada", "Australia", "Ireland", "New Zealand",
    "India", "Germany", "Singapore", "France", "Netherlands", "Sweden",
    "United Arab Emirates", "South Africa", "Philippines", "Brazil",
]

B2B_NICHES = [
    "SaaS Reviews", "B2B Marketing", "Tech Reviews", "Fitness Coaches", "Finance & Investing",
    "E-commerce", "Real Estate", "Software Tutorials", "Productivity", "AI Tools",
    "Business Podcasts", "Agency Growth", "Startup Founders", "Digital Marketing",
    "Content Marketing", "SEO & Growth", "Sales Training", "HR & Recruiting", "Cybersecurity",
    "Cloud Computing", "DevTools", "No-Code Tools", "MarTech", "FinTech", "HealthTech",
    "EdTech", "Creator Economy", "YouTube Growth", "Email Marketing", "LinkedIn Growth",
    "Product Management", "UX Design", "Web Design Agencies", "Shopify Stores",
    "Dropshipping", "Amazon Sellers", "Coaching Business", "Online Courses",
    "Consulting Firms", "Legal Tech",
]

STAGE_LABELS = {s: s.replace("_", " ").title() for s in PIPELINE_STAGES}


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


def pager(total: int, size: int, key: str) -> int:
    """Return the zero-based page index chosen by the user."""
    pages = max(1, math.ceil(total / max(size, 1)))
    if st.session_state.get(key, 1) > pages:
        st.session_state[key] = pages
    page = st.number_input(f"Page (of {pages})", min_value=1, max_value=pages, value=1, step=1, key=key)
    return int(page) - 1


def smtp_config() -> SmtpConfig:
    return SmtpConfig.from_settings(get_settings())


def leads_dataframe(leads: List[Dict[str, Any]], include_pitch: bool = False) -> pd.DataFrame:
    cols = [
        "channel_name", "priority", "lead_score", "Monetized?", "country", "subscriber_count",
        "avg_views", "contact", "email", "linkedin", "instagram", "twitter", "stage",
        "email_status", "channel_id",
    ]
    if include_pitch:
        cols.insert(-1, "pitch_draft")
    if not leads:
        return pd.DataFrame(columns=cols)
    rows = []
    for lead in leads:
        row = dict(lead)
        row["contact"] = primary_contact(lead)
        row["Monetized?"] = "Yes" if int(lead.get("has_monetization") or 0) else "No"
        rows.append(row)
    df = pd.DataFrame(rows)
    return df[[c for c in cols if c in df.columns]]


def render_api_status_pill() -> None:
    if st.session_state.get("scrape_is_fallback"):
        st.markdown(
            '<div class="ige-api-pill warn">🟡 <b>Scraper fallback used (YouTube API quota exceeded)</b></div>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown('<div class="ige-api-pill ok">🟢 <b>Official YouTube API</b></div>', unsafe_allow_html=True)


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
# Scraper tab
# --------------------------------------------------------------------------- #
def run_scrape(
    *,
    query: str,
    min_subs: int,
    max_subs: int,
    max_results: int,
    region_codes: List[str],
    page_token: Optional[str] = None,
    start_page: int = 1,
) -> None:
    progress = st.progress(0.0, text="Initializing…")

    def on_progress(pct: float, msg: str) -> None:
        progress.progress(min(max(pct, 0.0), 1.0), text=msg)

    try:
        leads, _token, is_fallback = fetch_leads(
            query=query.strip(),
            min_subs=int(min_subs),
            max_subs=int(max_subs),
            max_results=int(max_results),
            page_token=page_token or None,
            start_page=start_page,
            region_codes=region_codes,
            progress_callback=on_progress,
        )
        st.session_state["scrape_is_fallback"] = is_fallback
        st.session_state["last_scrape"] = leads
        progress.progress(1.0, text=f"Complete - {len(leads)} new lead(s)")
        mode = "scraper fallback" if is_fallback else "official API"
        if leads:
            a_count = sum(1 for lead in leads if lead.get("priority") == "A")
            template_n = sum(1 for lead in leads if lead.get("_pitch_fallback"))
            text = f"Found {len(leads)} new lead(s) via {mode} · {a_count} Priority A."
            if template_n:
                reason = next((lead["_pitch_error"] for lead in leads if lead.get("_pitch_error")), "")
                text += f" {template_n} pitch(es) used the built-in template (Groq unavailable: {reason or 'no key'})."
            st.session_state["scrape_notice"] = ("success", text)
        else:
            st.session_state["scrape_notice"] = (
                "info",
                f"No new contactable leads found via {mode}. Try a different keyword, wider "
                "subscriber range or more markets (channels already saved are skipped).",
            )
        maybe_auto_send(leads)
    except QuotaExceededError as exc:
        st.session_state["scrape_is_fallback"] = True
        st.session_state["last_scrape"] = exc.leads
        progress.progress(1.0, text="Quota exceeded - resume tomorrow")
        st.session_state["scrape_notice"] = (
            "warn",
            f"YouTube API quota is used up. Progress is saved - use <b>Resume search</b> tomorrow. ({html.escape(str(exc))})",
        )
    except Exception as exc:  # noqa: BLE001
        progress.empty()
        st.session_state["scrape_notice"] = ("error", f"Scrape failed: {exc}")


def tab_scraper() -> None:
    st.subheader("Lead Scraper")
    st.caption(
        "Searches selected markets in rotation · keeps only channels with a contact · "
        "skips channels you already saved · Priority A = score ≥ 125"
    )
    render_api_status_pill()

    with st.container(border=True):
        niche = st.selectbox(
            "Search niche",
            options=B2B_NICHES,
            index=None,
            placeholder="Select a niche…",
            key="scrape_niche",
        )
        custom_query = st.text_input(
            "Or enter a custom search keyword",
            placeholder="e.g. B2B SaaS onboarding, dental marketing agency",
            key="scrape_custom_query",
        )
        geo = st.multiselect(
            "Geo markets",
            options=GEO_COUNTRY_OPTIONS,
            default=["United States", "United Kingdom"],
            help="Searched in rotation, so every selected market is represented.",
            key="scrape_geo",
        )
        c2, c3, c4 = st.columns(3)
        min_subs = c2.number_input("Min subscribers", min_value=0, value=DEFAULT_MIN_SUBS, step=500, key="scrape_min_subs")
        max_subs = c3.number_input("Max subscribers", min_value=0, value=DEFAULT_MAX_SUBS, step=1000, key="scrape_max_subs")
        max_results = c4.number_input("Max new leads", min_value=5, max_value=100, value=15, step=5, key="scrape_max_results")

        paused = get_paused_search()
        if paused:
            paused_query = paused.get("query") or "unknown"
            page = int(paused.get("page_number") or 1)
            token = (paused.get("next_page_token") or "").strip() or None
            saved_regions = [r for r in (paused.get("regions") or "").split(",") if r]
            banner("info", "A search was paused by the YouTube quota. Resume continues where it stopped, with the same filters.")
            if st.button(f"Resume search: {paused_query} (page {page})", type="primary", key="resume_search_btn"):
                run_scrape(
                    query=paused_query,
                    min_subs=int(paused.get("min_subs") or min_subs),
                    max_subs=int(paused.get("max_subs") or max_subs),
                    max_results=int(max_results),
                    region_codes=saved_regions or map_geo_to_region_codes(list(geo)),
                    page_token=token,
                    start_page=page,
                )

        if st.button("Start new search", type="primary", key="find_leads_btn"):
            query = (custom_query or "").strip() or (str(niche).strip() if niche else "")
            region_codes = map_geo_to_region_codes(list(geo))
            if not query:
                st.warning("Select a niche or enter a custom keyword.")
            elif not region_codes:
                st.warning("Select at least one geo market.")
            elif min_subs > max_subs:
                st.warning("Min subscribers cannot exceed max subscribers.")
            else:
                run_scrape(
                    query=query,
                    min_subs=int(min_subs),
                    max_subs=int(max_subs),
                    max_results=int(max_results),
                    region_codes=region_codes,
                )

    notice = st.session_state.get("scrape_notice")
    if notice:
        kind, text = notice
        if kind == "success":
            st.success(text)
        elif kind == "error":
            st.error(text)
        else:
            banner("warn" if kind == "warn" else "info", text)
    if st.session_state.get("last_scrape"):
        st.caption("Results of the last scrape in this session")
        stretch(st.dataframe, leads_dataframe(st.session_state["last_scrape"]), hide_index=True)


# --------------------------------------------------------------------------- #
# Leads tab (CRM)
# --------------------------------------------------------------------------- #
def tab_leads() -> None:
    st.subheader("Leads")
    f1, f2, f3, f4 = st.columns([2, 1, 1, 1])
    search = f1.text_input("Search name, email, country or notes", key="leads_search")
    priorities = f2.multiselect("Priority", ["A", "B"], key="leads_priority")
    stages = f3.multiselect("Stage", list(PIPELINE_STAGES), format_func=lambda s: STAGE_LABELS[s], key="leads_stage")
    page_size = f4.selectbox("Rows per page", [25, 50, 100], index=1, key="leads_size")
    email_only = st.checkbox("Only leads with an email", key="leads_email_only")

    _, total = query_leads(
        search=search, priorities=priorities or None, stages=stages or None,
        email_only=email_only, limit=1,
    )
    page = pager(total, page_size, "leads_page")
    rows, _ = query_leads(
        search=search, priorities=priorities or None, stages=stages or None,
        email_only=email_only, limit=page_size, offset=page * page_size,
    )

    with st.container(border=True):
        st.caption(f"{total} lead(s) match · edit Stage and Notes directly in the table.")
        if not rows:
            st.info("No leads yet. Run the Lead Scraper to populate the database.")
            return

        view = pd.DataFrame(
            [
                {
                    "channel_name": r["channel_name"],
                    "priority": r["priority"],
                    "lead_score": r["lead_score"],
                    "monetized": "Yes" if r["has_monetization"] else "No",
                    "country": r["country"] or r["region_hint"],
                    "subscribers": r["subscriber_count"],
                    "contact": primary_contact(r),
                    "stage": r["stage"] or "new",
                    "notes": r["notes"] or "",
                    "email_status": r["email_status"],
                    "sent_at": r["sent_at"],
                    "channel_id": r["channel_id"],
                }
                for r in rows
            ]
        )
        sig = abs(hash((search, tuple(priorities), tuple(stages), email_only, page, page_size)))
        edited = stretch(
            st.data_editor,
            view,
            hide_index=True,
            num_rows="fixed",
            key=f"leads_editor_{sig}",
            column_config={
                "channel_name": st.column_config.TextColumn("Lead", width="medium"),
                "stage": st.column_config.SelectboxColumn("Stage", options=list(PIPELINE_STAGES), required=True),
                "notes": st.column_config.TextColumn("Notes", width="large"),
                "channel_id": None,
            },
            disabled=[c for c in view.columns if c not in ("stage", "notes")],
        )
        changed = 0
        for old, new in zip(view.to_dict("records"), edited.to_dict("records")):
            if old["stage"] != new["stage"] or (old["notes"] or "") != (new["notes"] or ""):
                update_lead_crm(new["channel_id"], new["stage"], new["notes"] or "")
                changed += 1
        if changed:
            st.toast(f"Saved {changed} change(s)")

    all_rows, _ = query_leads(
        search=search, priorities=priorities or None, stages=stages or None,
        email_only=email_only, limit=None,
    )
    export_df = safe_export_frame(leads_dataframe(all_rows, include_pitch=True))
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        export_df.to_excel(writer, index=False, sheet_name="leads")
    e1, e2, _ = st.columns([1, 1, 3])
    e1.download_button(
        f"Export {len(all_rows)} to Excel",
        data=buffer.getvalue(),
        file_name="creatorreach_leads.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    e2.download_button(
        "Export CSV",
        data=export_df.to_csv(index=False).encode("utf-8"),
        file_name="creatorreach_leads.csv",
        mime="text/csv",
    )


# --------------------------------------------------------------------------- #
# Outreach tab
# --------------------------------------------------------------------------- #
def tab_outreach() -> None:
    st.subheader("Outreach")
    settings = get_settings()
    cfg = smtp_config()

    report = st.session_state.pop("send_report", None)
    if report:
        render_send_report(report)

    if not cfg.configured:
        banner("warn", "SMTP is not configured. Open Settings and add host, port, email and password.")

    sent_today = count_sent_today()
    remaining = max(settings.daily_send_limit - sent_today, 0)
    metric_row(
        [
            ("Sent today", f"{sent_today} / {settings.daily_send_limit}"),
            ("Remaining today", remaining),
            ("Delay between emails", f"{settings.send_delay_seconds}s"),
            ("Sending as", cfg.username or "not set"),
        ]
    )

    f1, f2, f3, f4 = st.columns([2, 1, 1, 1])
    search = f1.text_input("Search", key="out_search")
    only_a = f2.checkbox("Priority A only", key="out_a")
    unsent = f3.checkbox("Unsent only", value=True, key="out_unsent")
    page_size = f4.selectbox("Rows", [25, 50, 100], index=1, key="out_size")

    allowed_stages = [s for s in PIPELINE_STAGES if s != "do_not_contact"]
    query_args = dict(
        search=search,
        priorities=["A"] if only_a else None,
        stages=allowed_stages,
        email_only=True,
        unsent_only=unsent,
    )
    _, total = query_leads(limit=1, **query_args)
    if total == 0:
        st.info("No emailable leads match. Scrape more channels, or adjust the filters.")
        return
    page = pager(total, page_size, "out_page")
    rows, _ = query_leads(limit=page_size, offset=page * page_size, **query_args)
    by_id = {r["channel_id"]: r for r in rows}

    editor_df = pd.DataFrame(
        [
            {
                "select": False,
                "channel_name": r["channel_name"],
                "priority": r["priority"],
                "lead_score": r["lead_score"],
                "email": r["email"],
                "stage": r["stage"],
                "email_status": r["email_status"],
                "pitch_draft": r["pitch_draft"] or "",
                "last_error": r["last_error"] or "",
                "channel_id": r["channel_id"],
            }
            for r in rows
        ]
    )
    sig = abs(hash((search, only_a, unsent, page, page_size)))
    with st.container(border=True):
        st.caption(f"{total} emailable lead(s) · edit pitches inline · tick Select, then send")
        edited = stretch(
            st.data_editor,
            editor_df,
            hide_index=True,
            num_rows="fixed",
            key=f"out_editor_{sig}",
            column_config={
                "select": st.column_config.CheckboxColumn("Select", default=False, width="small"),
                "channel_name": st.column_config.TextColumn("Lead", width="medium"),
                "priority": st.column_config.TextColumn("Pri", width="small"),
                "lead_score": st.column_config.NumberColumn("Score", width="small"),
                "pitch_draft": st.column_config.TextColumn("Pitch (editable)", width="large"),
                "last_error": st.column_config.TextColumn("Last error", width="medium"),
                "channel_id": None,
            },
            disabled=[c for c in editor_df.columns if c not in ("select", "pitch_draft")],
        )

    for _, row in edited.iterrows():  # persist pitch edits
        cid = str(row["channel_id"])
        new_pitch = str(row["pitch_draft"] or "")
        if new_pitch != (by_id[cid]["pitch_draft"] or ""):
            upsert_pitch(cid, new_pitch)
            by_id[cid]["pitch_draft"] = new_pitch

    confirm = st.checkbox(
        "I confirm these are relevant business contacts I am allowed to email, and my sender details are accurate.",
        key="out_confirm",
    )
    b1, b2, b3, _ = st.columns([1, 1, 1, 1])
    send_clicked = b1.button("Send selected", type="primary", key="send_selected")
    test_clicked = b2.button("Send test to myself", key="send_test")
    gen_clicked = b3.button("Write missing pitches", key="gen_missing")

    if test_clicked:
        if not cfg.configured:
            st.warning("Configure SMTP in Settings first.")
        else:
            sample = next((r["pitch_draft"] for r in rows if r["pitch_draft"]), "This is a test email from CreatorReach.")
            try:
                send_one(cfg, cfg.reply_to or cfg.username, "CreatorReach test email", sample)
                st.success(f"Test email sent to {cfg.reply_to or cfg.username}. Check how it looks.")
            except MailError as exc:
                st.error(f"Test failed: {exc}")

    if gen_clicked:
        missing = [r for r in rows if not (r["pitch_draft"] or "").strip()]
        if not missing:
            st.info("Every visible lead already has a pitch.")
        else:
            with st.spinner(f"Writing {len(missing)} pitch(es)…"):
                for cid, payload in generate_pitches_bulk(missing).items():
                    upsert_pitch(cid, payload["pitch"])
            flash(f"Wrote {len(missing)} pitch(es).")
            st.rerun()

    if send_clicked:
        chosen_ids = [str(r["channel_id"]) for _, r in edited.iterrows() if bool(r["select"])]
        if not cfg.configured:
            st.warning("Configure SMTP in Settings before sending.")
        elif not chosen_ids:
            st.info("Tick at least one lead in the Select column.")
        elif not confirm:
            st.warning("Please tick the confirmation box before sending.")
        elif remaining <= 0:
            st.warning("Today's send limit is reached. Raise it in Settings or continue tomorrow.")
        else:
            # Re-read from the database: another session may have emailed a lead or opted it out
            # since this page loaded. Pitch edits above are already saved.
            fresh = [lead for lead in (get_lead(cid) for cid in chosen_ids) if lead]
            sendable, skipped = select_sendable(fresh)
            for reason in skipped:
                st.caption(f"Skipped - {reason}")
            if not sendable:
                st.warning("None of the selected leads can be emailed.")
            else:
                st.session_state["send_report"] = send_leads(sendable)
                st.rerun()


# --------------------------------------------------------------------------- #
# Settings tab
# --------------------------------------------------------------------------- #
def tab_settings() -> None:
    st.subheader("Settings")
    settings = get_settings()
    cfg = smtp_config()
    paused = get_paused_search()
    state = get_search_state()

    if st.session_state.get("scrape_is_fallback") or paused:
        yt_status = "Quota used up - resume later"
    elif not settings.youtube_api_key:
        yt_status = "API key missing"
    elif state and state.get("status") == "completed":
        yt_status = "Ready (last search completed)"
    else:
        yt_status = "Ready"
    groq_n = len(settings.groq_keys())

    with st.container(border=True):
        st.markdown("##### Status")
        st.markdown(
            f"""
            <div class="ige-stat-row">
              <div class="ige-stat"><div class="label">YouTube API</div><div class="value">{yt_status}</div></div>
              <div class="ige-stat"><div class="label">Groq keys loaded</div><div class="value">{groq_n}</div></div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    with st.container(border=True):
        st.markdown("##### API keys")
        st.caption("Saved to the local `.env` file (never uploaded). Separate multiple Groq keys with commas.")
        with st.form("keys_form"):
            yt_key = st.text_input("YOUTUBE_API_KEY", value=settings.youtube_api_key, type="password")
            groq_keys = st.text_input("GROQ_API_KEYS", value=settings.groq_api_keys, type="password")
            if st.form_submit_button("Save keys", type="primary"):
                save_env_values({"YOUTUBE_API_KEY": yt_key, "GROQ_API_KEYS": groq_keys})
                flash("API keys saved.")
                st.rerun()

    with st.container(border=True):
        st.markdown("##### Email (SMTP)")
        st.caption("Port 587 uses STARTTLS, port 465 uses SSL. Gmail/Outlook need an App Password.")
        with st.form("smtp_form"):
            c1, c2 = st.columns(2)
            host = c1.text_input("Host", value=settings.smtp_host, placeholder="smtp.gmail.com")
            email = c1.text_input("Email (login)", value=settings.smtp_email, placeholder="you@company.com")
            sender = c1.text_input("Sender name", value=settings.sender_name, placeholder="Alex from IncuBrix")
            port = c2.number_input("Port", min_value=1, max_value=65535, value=int(settings.smtp_port))
            password = c2.text_input("Password / App password", value=settings.smtp_password, type="password")
            reply_to = c2.text_input("Reply-To (optional)", value=settings.reply_to)
            if st.form_submit_button("Save email settings", type="primary"):
                save_env_values(
                    {
                        "SMTP_HOST": host,
                        "SMTP_PORT": str(int(port)),
                        "SMTP_EMAIL": email,
                        "SMTP_PASSWORD": password,
                        "SENDER_NAME": sender,
                        "REPLY_TO": reply_to,
                    }
                )
                flash("Email settings saved.")
                st.rerun()
        if cfg.configured:
            banner("info", "SMTP details are filled in.")
            if st.button("Test SMTP login", key="test_smtp"):
                try:
                    test_connection(cfg)
                    st.success("Connected and logged in successfully.")
                except MailError as exc:
                    st.error(str(exc))
        else:
            banner("warn", "SMTP is incomplete - sending stays disabled.")

    with st.container(border=True):
        st.markdown("##### Brand and email content")
        st.caption("Used in AI pitches, email subjects and the footer of every email.")
        with st.form("brand_form"):
            brand = st.text_input("Your company / product name", value=settings.brand_name)
            description = st.text_area("One-line description of what you offer", value=settings.brand_description, height=80)
            address = st.text_input(
                "Postal address (shown in email footer - required by CAN-SPAM in the US)",
                value=settings.postal_address,
            )
            if st.form_submit_button("Save brand settings", type="primary"):
                save_env_values({"BRAND_NAME": brand, "BRAND_DESCRIPTION": description, "POSTAL_ADDRESS": address})
                flash("Brand settings saved.")
                st.rerun()

    with st.container(border=True):
        st.markdown("##### Sending safeguards")
        with st.form("limits_form"):
            c1, c2 = st.columns(2)
            limit = c1.number_input("Daily send limit", min_value=0, max_value=2000, value=int(settings.daily_send_limit))
            delay = c2.number_input("Seconds between emails", min_value=0, max_value=600, value=int(settings.send_delay_seconds))
            if st.form_submit_button("Save limits", type="primary"):
                save_env_values({"DAILY_SEND_LIMIT": str(int(limit)), "SEND_DELAY_SECONDS": str(int(delay))})
                flash("Limits saved.")
                st.rerun()
        st.toggle(
            "Auto-send new leads right after scraping",
            key="auto_send_emails",
            help="Off by default. Still honours the daily limit and the delay between emails.",
        )
        if st.session_state.get("auto_send_emails"):
            banner("warn", "Auto-send is ON for this session. Emails go out without a manual review step.")

    with st.container(border=True):
        st.markdown("##### Access protection")
        st.caption("Set a password if this app is reachable by anyone other than you.")
        with st.form("security_form"):
            new_pw = st.text_input("New app password", type="password", placeholder="Leave empty to keep the current one")
            remove_pw = st.checkbox("Remove password protection", disabled=not settings.app_password)
            if st.form_submit_button("Save", type="primary"):
                if remove_pw:
                    save_env_values({"APP_PASSWORD": ""})
                    flash("Password protection removed.")
                    st.rerun()
                elif new_pw.strip():
                    save_env_values({"APP_PASSWORD": new_pw.strip()})
                    st.session_state["authed"] = True
                    flash("App password saved.")
                    st.rerun()
        st.caption("Status: " + ("password protected" if settings.app_password else "open (no password)"))


# --------------------------------------------------------------------------- #
def main() -> None:
    inject_css()
    require_login()
    init_db()
    render_header()

    message = st.session_state.pop("flash", None)
    if message:
        st.success(message)

    tab1, tab2, tab3, tab4 = st.tabs(["Lead Scraper", "Leads", "Outreach", "Settings"])
    with tab1:
        tab_scraper()
    with tab2:
        tab_leads()
    with tab3:
        tab_outreach()
    with tab4:
        tab_settings()


main()
