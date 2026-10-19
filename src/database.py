"""SQLite storage, scoring helpers and CRM queries for CreatorReach."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Generator, List, Set

from src.config import get_settings

# Top English CPM markets used for geo-targeting and scoring
TARGET_REGION_CODES = ("US", "GB", "CA", "AU", "IE", "NZ")
HIGH_CPM_COUNTRIES = set(TARGET_REGION_CODES) | {"UK"}
TOP_TIER_COUNTRIES = {"US", "GB", "UK"}

# Absolute priority rule: comparable across searches and batches.
PRIORITY_A_THRESHOLD = 125

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS leads (
    channel_id TEXT PRIMARY KEY,
    channel_name TEXT NOT NULL,
    subscriber_count INTEGER DEFAULT 0,
    avg_views INTEGER DEFAULT 0,
    total_views INTEGER DEFAULT 0,
    email TEXT DEFAULT '',
    linkedin TEXT DEFAULT '',
    instagram TEXT DEFAULT '',
    twitter TEXT DEFAULT '',
    country TEXT DEFAULT '',
    region_hint TEXT DEFAULT '',
    lead_score INTEGER DEFAULT 0,
    priority TEXT DEFAULT 'B',
    has_monetization INTEGER DEFAULT 0,
    description TEXT DEFAULT '',
    pitch_draft TEXT DEFAULT '',
    email_status TEXT DEFAULT 'pending',
    stage TEXT DEFAULT 'new',
    notes TEXT DEFAULT '',
    sent_at TEXT DEFAULT '',
    last_error TEXT DEFAULT '',
    created_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS search_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    query TEXT,
    next_page_token TEXT,
    status TEXT,
    page_number INTEGER DEFAULT 1,
    min_subs INTEGER DEFAULT 0,
    max_subs INTEGER DEFAULT 10000000,
    regions TEXT DEFAULT ''
);
"""

# (column, ddl) pairs added to databases created by older versions
_LEAD_MIGRATIONS = (
    ("linkedin", "TEXT DEFAULT ''"),
    ("instagram", "TEXT DEFAULT ''"),
    ("twitter", "TEXT DEFAULT ''"),
    ("country", "TEXT DEFAULT ''"),
    ("lead_score", "INTEGER DEFAULT 0"),
    ("priority", "TEXT DEFAULT 'B'"),
    ("has_monetization", "INTEGER DEFAULT 0"),
    ("total_views", "INTEGER DEFAULT 0"),
    ("region_hint", "TEXT DEFAULT ''"),
    ("stage", "TEXT DEFAULT 'new'"),
    ("notes", "TEXT DEFAULT ''"),
    ("sent_at", "TEXT DEFAULT ''"),
    ("last_error", "TEXT DEFAULT ''"),
    ("created_at", "TEXT DEFAULT ''"),
)
_STATE_MIGRATIONS = (
    ("page_number", "INTEGER DEFAULT 1"),
    ("min_subs", "INTEGER DEFAULT 0"),
    ("max_subs", "INTEGER DEFAULT 10000000"),
    ("regions", "TEXT DEFAULT ''"),
)

_INITIALIZED: Set[str] = set()


def get_db_path() -> Path:
    return get_settings().resolve_db_path()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def get_connection() -> Generator[sqlite3.Connection, None, None]:
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(force: bool = False) -> None:
    """Create tables and migrate older schemas (runs once per database path)."""
    key = str(get_db_path())
    if key in _INITIALIZED and not force:
        return
    with get_connection() as conn:
        conn.executescript(SCHEMA_SQL)
        lead_cols = {row[1] for row in conn.execute("PRAGMA table_info(leads)").fetchall()}
        for col, ddl in _LEAD_MIGRATIONS:
            if col not in lead_cols:
                conn.execute(f"ALTER TABLE leads ADD COLUMN {col} {ddl}")
        state_cols = {row[1] for row in conn.execute("PRAGMA table_info(search_state)").fetchall()}
        for col, ddl in _STATE_MIGRATIONS:
            if col not in state_cols:
                conn.execute(f"ALTER TABLE search_state ADD COLUMN {col} {ddl}")
        conn.execute("UPDATE leads SET stage = 'new' WHERE stage IS NULL OR stage = ''")
    _INITIALIZED.add(key)


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #
def calculate_lead_score(
    subscriber_count: int,
    total_views: int = 0,
    avg_views: int = 0,
    country: str = "",
    has_monetization: int = 0,
    region_hint: str = "",
    has_email: bool = False,
) -> int:
    """
    Score a lead for B2B outreach (max 180).

    - Subscriber sweet spot 10k-200k (up to 65)
    - Total views / reach (up to 30)
    - Country (up to 25). If the channel does not declare a country, the search
      region it was found in earns partial credit instead of zero.
    - Monetization intent (50) and a directly emailable contact (10)
    """
    subs = int(subscriber_count or 0)
    views = int(total_views or 0)
    if views <= 0 and avg_views:
        views = int(avg_views) * max(subs // 1000, 1)

    score = 0
    if 10_000 <= subs <= 200_000:
        score += 50
        if 40_000 <= subs <= 120_000:
            score += 15
    elif 5_000 <= subs < 10_000:
        score += 28
    elif 200_000 < subs <= 500_000:
        score += 22
    else:
        score += 8

    if views >= 5_000_000:
        score += 30
    elif views >= 1_000_000:
        score += 22
    elif views >= 250_000:
        score += 14
    elif views >= 50_000:
        score += 8
    elif views > 0:
        score += 3

    cc = (country or "").strip().upper()
    hint = (region_hint or "").strip().upper()
    if cc in TOP_TIER_COUNTRIES:
        score += 25
    elif cc in HIGH_CPM_COUNTRIES:
        score += 15
    elif cc:
        score += 5
    elif hint in TOP_TIER_COUNTRIES:
        score += 12
    elif hint in HIGH_CPM_COUNTRIES:
        score += 8
    elif hint:
        score += 3

    if int(has_monetization or 0) == 1:
        score += 50
    if has_email:
        score += 10
    return int(score)


def priority_for_score(score: int) -> str:
    return "A" if int(score or 0) >= PRIORITY_A_THRESHOLD else "B"


def assign_batch_priorities(leads: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Assign Priority by the absolute score threshold and sort best-first."""
    for lead in leads:
        lead["priority"] = priority_for_score(int(lead.get("lead_score") or 0))
    return sorted(leads, key=lambda x: int(x.get("lead_score") or 0), reverse=True)
