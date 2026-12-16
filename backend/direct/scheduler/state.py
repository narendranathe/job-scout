"""State owned by the scheduler package (tables created with CREATE TABLE IF NOT EXISTS).

Two tables, both additive to the foundation schema:

* ``scheduler_alarms``     one row per alarm key (open or resolved); see ``alarms.py``
* ``scheduler_deliveries`` one row per delivery attempt group; no message text and
  no webhook/token is ever stored (only the exception *class name* on failure)

The digest watermark and the heartbeat date live in the foundation ``kv`` table
(``scheduler.*`` keys).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Optional

from direct.models import iso_utc

log = logging.getLogger(__name__)

KV_LAST_DIGEST = "scheduler.last_digest_at"
KV_LAST_HEARTBEAT_DATE = "scheduler.last_heartbeat_date"
KV_ALARMS_LAST_RUN = "scheduler.alarms_last_run_id"

SCHEMA = """
CREATE TABLE IF NOT EXISTS scheduler_alarms (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    company TEXT,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT,
    context TEXT,
    first_raised_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_notified_at TEXT,
    notify_count INTEGER NOT NULL DEFAULT 0,
    resolved_at TEXT,
    resolved_notified_at TEXT
);
CREATE TABLE IF NOT EXISTS scheduler_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    channel TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    ok INTEGER NOT NULL,
    chunks_sent INTEGER NOT NULL DEFAULT 0,
    chunks_total INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
"""


def ensure_tables(conn: sqlite3.Connection) -> None:
    """Create this package's tables (idempotent)."""
    for stmt in SCHEMA.split(";"):
        if stmt.strip():
            conn.execute(stmt)


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def to_dt(value: Any) -> datetime:
    """datetime / ISO string -> aware UTC datetime."""
    iso = iso_utc(value)
    if iso is None:
        raise ValueError("cannot interpret value as a timestamp")
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def parse_ts(value: Optional[str]) -> Optional[datetime]:
    """Tolerant parse for stored timestamps; None when empty/unparseable."""
    if not value:
        return None
    try:
        return to_dt(value)
    except (ValueError, TypeError):
        return None


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hours_between(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds() / 3600.0


def record_delivery(conn: Optional[sqlite3.Connection], kind: str, channel: str, now: Any, *, ok: bool,
                    chunks_sent: int, chunks_total: int, attempts: int, error: Optional[str]) -> None:
    """Persist one delivery outcome; a storage problem is logged, never raised."""
    if conn is None:
        return
    try:
        ensure_tables(conn)
        conn.execute(
            "INSERT INTO scheduler_deliveries (kind, channel, attempted_at, ok, chunks_sent, chunks_total, attempts, error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, channel, iso_utc(now), 1 if ok else 0, chunks_sent, chunks_total, attempts, error),
        )
    except sqlite3.Error as exc:
        log.warning("could not record delivery outcome: %s", type(exc).__name__)
