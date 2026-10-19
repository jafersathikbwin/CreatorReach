"""SQLite storage, scoring helpers and CRM queries for CreatorReach."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator, Set

from src.config import get_settings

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
