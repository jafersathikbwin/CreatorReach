"""Shared UI helpers: theme CSS and Streamlit-version-safe widgets."""

from __future__ import annotations

from typing import Any, Callable

import streamlit as st

APP_NAME = "CreatorReach"
APP_TAGLINE = "Find YouTube creators · score them · pitch them · track replies"

CUSTOM_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=IBM+Plex+Mono:wght@400;500&display=swap');

:root {
  --bg0: #0b0a12;
  --bg1: #12101c;
  --surface: #181526;
  --border: #2e2748;
  --accent: #6366f1;
  --accent-2: #4f46e5;
  --accent-soft: rgba(99, 102, 241, 0.14);
  --text: #f4f2ff;
  --muted: #a39ec0;
}

html, body, [data-testid="stAppViewContainer"] {
  background:
    radial-gradient(1200px 600px at 12% -10%, rgba(99,102,241,0.22), transparent 55%),
    radial-gradient(900px 500px at 90% 0%, rgba(79,70,229,0.16), transparent 50%),
    linear-gradient(165deg, var(--bg0) 0%, var(--bg1) 50%, #0e0c18 100%) !important;
  color: var(--text) !important;
  font-family: 'Plus Jakarta Sans', sans-serif !important;
}

[data-testid="stHeader"] { background: transparent !important; }
[data-testid="stToolbar"] { display: none !important; }
[data-testid="stSidebar"], section[data-testid="stSidebar"] { display: none !important; }

.block-container {
  padding-top: 1.25rem !important;
  padding-bottom: 3rem !important;
  max-width: 1280px !important;
}

.ige-hero {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  margin-bottom: 1.35rem;
  padding: 1.35rem 1.5rem;
  background: linear-gradient(135deg, #1a1530 0%, #15112a 55%, #1c1636 100%);
  border: 1px solid var(--border);
  border-radius: 16px;
  box-shadow: 0 0 0 1px rgba(99,102,241,0.08), 0 18px 50px rgba(0,0,0,0.35);
}
.ige-hero-left { display: flex; align-items: center; gap: 1rem; }
.ige-mark {
  width: 48px; height: 48px;
  border-radius: 14px;
  background: linear-gradient(145deg, #818cf8, #4f46e5);
  display: grid; place-items: center;
  font-weight: 800; color: white; font-size: 1.05rem;
  box-shadow: 0 0 24px rgba(99,102,241,0.55);
}
.ige-title { font-size: 1.5rem; font-weight: 800; margin: 0; letter-spacing: -0.03em; color: #f8f7ff; }
.ige-sub { margin: 0.2rem 0 0; color: var(--muted); font-size: 0.9rem; font-weight: 500; }
.ige-pill {
  font-size: 0.75rem;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  color: #c7d2fe;
  background: var(--accent-soft);
  border: 1px solid rgba(99,102,241,0.35);
  border-radius: 999px;
  padding: 0.4rem 0.75rem;
}

.ige-banner {
  padding: 0.9rem 1.15rem;
  border-radius: 12px;
  border: 1px solid var(--border);
  margin-bottom: 1rem;
  font-weight: 560;
}
.ige-banner.warn {
  background: rgba(251, 191, 36, 0.1);
  border-color: rgba(251, 191, 36, 0.35);
  color: #fcd34d;
}
.ige-banner.info {
  background: var(--accent-soft);
  border-color: rgba(99, 102, 241, 0.35);
  color: #c7d2fe;
}
.ige-fallback {
  color: #fbbf24;
  font-size: 0.82rem;
  font-style: italic;
  margin: 0.35rem 0 0.55rem;
}

div[data-testid="stTabs"] [data-baseweb="tab-list"] {
  gap: 0.35rem;
  background: rgba(24, 21, 38, 0.85);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 0.35rem;
}
div[data-testid="stTabs"] button[role="tab"] {
  color: var(--muted) !important;
  font-weight: 700 !important;
  border-radius: 10px !important;
}
div[data-testid="stTabs"] button[aria-selected="true"] {
  color: #eef2ff !important;
  background: linear-gradient(180deg, #6366f1 0%, #4f46e5 100%) !important;
}

div[data-testid="stTextInput"] input,
div[data-testid="stNumberInput"] input,
div[data-testid="stTextArea"] textarea,
div[data-baseweb="select"] > div {
  background: var(--surface) !important;
  color: var(--text) !important;
  border: 1px solid var(--border) !important;
  border-radius: 10px !important;
}

.stButton > button {
  background: linear-gradient(180deg, #6366f1 0%, #4f46e5 100%) !important;
  color: white !important;
  border: 1px solid #4338ca !important;
  border-radius: 10px !important;
  font-weight: 700 !important;
  padding: 0.5rem 1.15rem !important;
  box-shadow: 0 8px 24px rgba(79, 70, 229, 0.28) !important;
}
.stButton > button:hover {
  background: linear-gradient(180deg, #818cf8 0%, #6366f1 100%) !important;
  border-color: #6366f1 !important;
}
button[data-testid="baseButton-primary"], button[kind="primary"] {
  box-shadow: 0 0 0 1px rgba(129,140,248,0.35), 0 0 28px rgba(99,102,241,0.45) !important;
}

[data-testid="stDataFrame"], [data-testid="stTable"] {
  border: 1px solid var(--border) !important;
  border-radius: 12px !important;
  overflow: hidden;
}

div[data-testid="stVerticalBlockBorderWrapper"] {
  background: linear-gradient(180deg, rgba(31,26,51,0.95), rgba(24,21,38,0.92)) !important;
  border: 1px solid var(--border) !important;
  border-radius: 16px !important;
  box-shadow: 0 10px 30px rgba(0,0,0,0.22);
}

.ige-lead-name { font-size: 1.05rem; font-weight: 750; margin: 0; color: #f8f7ff; }
.ige-lead-meta {
  color: var(--muted);
  font-size: 0.82rem;
  font-family: 'IBM Plex Mono', monospace;
  margin-top: 0.25rem;
}
.ige-status {
  display: inline-block;
  font-size: 0.72rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  padding: 0.2rem 0.55rem;
  border-radius: 999px;
  border: 1px solid rgba(99,102,241,0.35);
  color: #c7d2fe;
  background: var(--accent-soft);
}
.ige-status.sent { color: #6ee7b7; border-color: rgba(52,211,153,0.35); background: rgba(52,211,153,0.12); }
.ige-status.failed { color: #fca5a5; border-color: rgba(248,113,113,0.35); background: rgba(248,113,113,0.12); }
.ige-stat-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.75rem;
}
.ige-stat {
  background: rgba(99,102,241,0.08);
  border: 1px solid rgba(99,102,241,0.25);
  border-radius: 12px;
  padding: 0.85rem 1rem;
}
.ige-stat .label { color: var(--muted); font-size: 0.75rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; }
.ige-stat .value { color: #eef2ff; font-size: 1.05rem; font-weight: 750; margin-top: 0.25rem; }
.ige-api-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  font-size: 0.86rem;
  font-weight: 750;
  padding: 0.55rem 0.95rem;
  border-radius: 999px;
  margin-bottom: 1rem;
  border: 1px solid transparent;
}
.ige-api-pill.ok {
  color: #bbf7d0;
  background: rgba(34, 197, 94, 0.12);
  border-color: rgba(34, 197, 94, 0.35);
  box-shadow: 0 0 18px rgba(34, 197, 94, 0.15);
}
.ige-api-pill.warn {
  color: #fde68a;
  background: rgba(251, 191, 36, 0.12);
  border-color: rgba(251, 191, 36, 0.4);
  box-shadow: 0 0 18px rgba(251, 191, 36, 0.18);
}
.ige-priority-a {
  display: inline-block;
  font-size: 0.72rem;
  font-weight: 800;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  padding: 0.28rem 0.7rem;
  border-radius: 999px;
  color: #bbf7d0;
  background: rgba(34, 197, 94, 0.16);
  border: 1px solid rgba(74, 222, 128, 0.55);
  box-shadow: 0 0 18px rgba(34, 197, 94, 0.45);
}
.ige-priority-b {
  display: inline-block;
  font-size: 0.72rem;
  font-weight: 750;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  padding: 0.28rem 0.7rem;
  border-radius: 999px;
  color: #cbd5e1;
  background: rgba(100, 116, 139, 0.18);
  border: 1px solid rgba(148, 163, 184, 0.35);
}

.ige-metric-row { display: grid; grid-template-columns: repeat(4, 1fr); gap: 0.75rem; margin-bottom: 1rem; }
.ige-metric { background: rgba(99,102,241,0.08); border: 1px solid rgba(99,102,241,0.25); border-radius: 12px; padding: 0.7rem 1rem; }
.ige-metric .label { color: var(--muted); font-size: 0.72rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; }
.ige-metric .value { color: #eef2ff; font-size: 1.25rem; font-weight: 800; margin-top: 0.15rem; }
@media (max-width: 760px) { .ige-metric-row { grid-template-columns: repeat(2, 1fr); } .ige-hero { flex-direction: column; align-items: flex-start; } }
</style>
"""


def inject_css() -> None:
    st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


def stretch(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """
    Call a Streamlit element full-width on any recent Streamlit version.
    Newer versions use width="stretch"; older ones use use_container_width=True.
    """
    try:
        return fn(*args, width="stretch", **kwargs)
    except (TypeError, st.errors.StreamlitAPIException):
        return fn(*args, use_container_width=True, **kwargs)


def banner(kind: str, html: str) -> None:
    st.markdown(f'<div class="ige-banner {kind}">{html}</div>', unsafe_allow_html=True)


def metric_row(items: list[tuple[str, Any]]) -> None:
    cells = "".join(
        f'<div class="ige-metric"><div class="label">{label}</div><div class="value">{value}</div></div>'
        for label, value in items
    )
    st.markdown(f'<div class="ige-metric-row">{cells}</div>', unsafe_allow_html=True)
