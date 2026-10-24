"""SQLite storage, scoring helpers and CRM queries for CreatorReach."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Generator, Iterable, List, Optional, Sequence, Set, Tuple

from src.config import get_settings

# Top English CPM markets used for geo-targeting and scoring
TARGET_REGION_CODES = ("US", "GB", "CA", "AU", "IE", "NZ")
HIGH_CPM_COUNTRIES = set(TARGET_REGION_CODES) | {"UK"}
TOP_TIER_COUNTRIES = {"US", "GB", "UK"}

# Absolute priority rule: comparable across searches and batches.
PRIORITY_A_THRESHOLD = 125

PIPELINE_STAGES = (
    "new",
    "contacted",
    "replied",
    "demo_booked",
    "not_interested",
    "do_not_contact",
)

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


# --------------------------------------------------------------------------- #
# Writes
# --------------------------------------------------------------------------- #
def _has_any_contact(lead: Dict[str, Any]) -> bool:
    return any(
        (lead.get(k) or "").strip() for k in ("email", "linkedin", "instagram", "twitter")
    )


def insert_lead(lead: Dict[str, Any]) -> bool:
    """INSERT OR IGNORE keyed on channel_id. Returns True when a new row was added."""
    init_db()
    if not lead.get("channel_id") or not lead.get("channel_name"):
        raise ValueError("Lead missing required field: channel_id/channel_name")
    if not _has_any_contact(lead):
        raise ValueError("Lead missing contact method (email/linkedin/instagram/twitter)")

    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO leads (
                channel_id, channel_name, subscriber_count, avg_views, total_views,
                email, linkedin, instagram, twitter,
                country, region_hint, lead_score, priority, has_monetization,
                description, pitch_draft, email_status, stage, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lead["channel_id"],
                lead["channel_name"],
                int(lead.get("subscriber_count") or 0),
                int(lead.get("avg_views") or 0),
                int(lead.get("total_views") or 0),
                (lead.get("email") or "").strip(),
                (lead.get("linkedin") or "").strip(),
                (lead.get("instagram") or "").strip(),
                (lead.get("twitter") or "").strip(),
                (lead.get("country") or "").strip().upper(),
                (lead.get("region_hint") or "").strip().upper(),
                int(lead.get("lead_score") or 0),
                (lead.get("priority") or "B").strip().upper() or "B",
                1 if int(lead.get("has_monetization") or 0) else 0,
                lead.get("description") or "",
                lead.get("pitch_draft") or "",
                lead.get("email_status") or "pending",
                lead.get("stage") or "new",
                utc_now_iso(),
            ),
        )
        return cursor.rowcount > 0


def upsert_pitch(channel_id: str, pitch_draft: str) -> None:
    init_db()
    with get_connection() as conn:
        conn.execute(
            "UPDATE leads SET pitch_draft = ? WHERE channel_id = ?",
            (pitch_draft, channel_id),
        )


def mark_sent(channel_id: str) -> None:
    init_db()
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE leads
            SET email_status = 'sent',
                sent_at = ?,
                last_error = '',
                stage = CASE WHEN stage IN ('', 'new') THEN 'contacted' ELSE stage END
            WHERE channel_id = ?
            """,
            (utc_now_iso(), channel_id),
        )


def mark_failed(channel_id: str, error: str) -> None:
    init_db()
    with get_connection() as conn:
        conn.execute(
            "UPDATE leads SET email_status = 'failed', last_error = ? WHERE channel_id = ?",
            ((error or "")[:500], channel_id),
        )


def update_lead_crm(channel_id: str, stage: str, notes: str) -> None:
    init_db()
    if stage not in PIPELINE_STAGES:
        raise ValueError(f"Unknown stage: {stage}")
    with get_connection() as conn:
        conn.execute(
            "UPDATE leads SET stage = ?, notes = ? WHERE channel_id = ?",
            (stage, notes or "", channel_id),
        )


def delete_lead(channel_id: str) -> None:
    init_db()
    with get_connection() as conn:
        conn.execute("DELETE FROM leads WHERE channel_id = ?", (channel_id,))


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #
_LIST_COLUMNS = """
    channel_id, channel_name, subscriber_count, avg_views, total_views,
    email, linkedin, instagram, twitter, country, region_hint,
    lead_score, priority, has_monetization, description, pitch_draft,
    email_status, stage, notes, sent_at, last_error, created_at
"""
_ORDER = "ORDER BY CASE WHEN priority = 'A' THEN 0 ELSE 1 END, lead_score DESC, subscriber_count DESC"


def known_channel_ids() -> Set[str]:
    init_db()
    with get_connection() as conn:
        return {row[0] for row in conn.execute("SELECT channel_id FROM leads").fetchall()}


def count_leads() -> int:
    init_db()
    with get_connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0])


def get_stats() -> Dict[str, int]:
    init_db()
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN priority = 'A' THEN 1 ELSE 0 END) AS priority_a,
                   SUM(CASE WHEN TRIM(email) != '' THEN 1 ELSE 0 END) AS with_email,
                   SUM(CASE WHEN email_status = 'sent' THEN 1 ELSE 0 END) AS sent,
                   SUM(CASE WHEN stage = 'replied' THEN 1 ELSE 0 END) AS replied
            FROM leads
            """
        ).fetchone()
    return {k: int(row[k] or 0) for k in row.keys()}


def count_sent_today() -> int:
    init_db()
    with get_connection() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM leads WHERE email_status = 'sent' "
                "AND date(sent_at) = date('now')"
            ).fetchone()[0]
        )


def get_all_leads() -> List[Dict[str, Any]]:
    rows, _ = query_leads(limit=None)
    return rows


def _like_pattern(term: str) -> str:
    """Contains-pattern for LIKE in which %, _ and backslash in the search text match literally."""
    escaped = term.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def query_leads(
    search: str = "",
    priorities: Optional[Sequence[str]] = None,
    stages: Optional[Sequence[str]] = None,
    email_only: bool = False,
    unsent_only: bool = False,
    limit: Optional[int] = 50,
    offset: int = 0,
) -> Tuple[List[Dict[str, Any]], int]:
    """Filtered, paginated lead query. Returns (rows, total_matching)."""
    init_db()
    where: List[str] = []
    params: List[Any] = []
    if search.strip():
        like = _like_pattern(search)
        where.append(
            "(LOWER(channel_name) LIKE ? ESCAPE '\\' OR LOWER(email) LIKE ? ESCAPE '\\' "
            "OR LOWER(country) LIKE ? ESCAPE '\\' OR LOWER(notes) LIKE ? ESCAPE '\\')"
        )
        params.extend([like, like, like, like])
    if priorities:
        where.append(f"priority IN ({','.join('?' * len(priorities))})")
        params.extend(priorities)
    if stages:
        where.append(f"stage IN ({','.join('?' * len(stages))})")
        params.extend(stages)
    if email_only:
        where.append("TRIM(email) != ''")
    if unsent_only:
        where.append("email_status != 'sent'")
    clause = f"WHERE {' AND '.join(where)}" if where else ""

    with get_connection() as conn:
        total = int(conn.execute(f"SELECT COUNT(*) FROM leads {clause}", params).fetchone()[0])
        sql = f"SELECT {_LIST_COLUMNS} FROM leads {clause} {_ORDER}"
        q_params = list(params)
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            q_params.extend([int(limit), int(max(offset, 0))])
        rows = conn.execute(sql, q_params).fetchall()
    return [dict(r) for r in rows], total


def get_lead(channel_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM leads WHERE channel_id = ?", (channel_id,)).fetchone()
    return dict(row) if row else None


# --------------------------------------------------------------------------- #
# Search state (pause / resume)
# --------------------------------------------------------------------------- #
def save_search_paused(
    query: str,
    next_page_token: Optional[str],
    page_number: int = 1,
    min_subs: int = 0,
    max_subs: int = 10_000_000,
    regions: Iterable[str] = (),
) -> None:
    init_db()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO search_state
                (id, query, next_page_token, status, page_number, min_subs, max_subs, regions)
            VALUES (1, ?, ?, 'paused', ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                query = excluded.query,
                next_page_token = excluded.next_page_token,
                status = 'paused',
                page_number = excluded.page_number,
                min_subs = excluded.min_subs,
                max_subs = excluded.max_subs,
                regions = excluded.regions
            """,
            (
                query,
                next_page_token or "",
                int(page_number),
                int(min_subs),
                int(max_subs),
                ",".join(regions),
            ),
        )


def mark_search_completed(query: str = "") -> None:
    """Complete the search state, but never wipe a *different* paused search."""
    init_db()
    with get_connection() as conn:
        row = conn.execute("SELECT query, status FROM search_state WHERE id = 1").fetchone()
        if row and row["status"] == "paused" and (row["query"] or "") != query:
            return
        conn.execute(
            """
            INSERT INTO search_state (id, query, next_page_token, status, page_number)
            VALUES (1, ?, '', 'completed', 1)
            ON CONFLICT(id) DO UPDATE SET
                query = COALESCE(NULLIF(excluded.query, ''), search_state.query),
                next_page_token = '',
                status = 'completed'
            """,
            (query,),
        )


def get_paused_search() -> Optional[Dict[str, Any]]:
    init_db()
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT id, query, next_page_token, status, page_number, min_subs, max_subs, regions
            FROM search_state WHERE id = 1 AND status = 'paused'
            """
        ).fetchone()
    return dict(row) if row else None


def get_search_state() -> Optional[Dict[str, Any]]:
    init_db()
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM search_state WHERE id = 1").fetchone()
    return dict(row) if row else None


def primary_contact(lead: Dict[str, Any]) -> str:
    """Human-readable primary contact for tables."""
    for key, label in (
        ("email", "Email"),
        ("linkedin", "LinkedIn"),
        ("instagram", "Instagram"),
        ("twitter", "Twitter"),
    ):
        value = (lead.get(key) or "").strip()
        if value:
            return f"{label}: {value}"
    return "No contact"
