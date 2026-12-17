"""SQLite schema for the direct-sourcing store.

The ``roles`` and ``runs`` tables follow the PRD verbatim; the additive
columns are listed separately so a test can prove the PRD columns come first
and unchanged.  Additive columns are documented in CONTRACT.md.
"""

from __future__ import annotations

import sqlite3

from direct.models import STATUSES, VERDICTS

SCHEMA_VERSION = 2  # 2: roles.claim_ttl_minutes (additive; PRD #161)

#: PRD column list, in order.  Do not edit.
PRD_ROLE_COLUMNS = (
    "url",
    "company",
    "title",
    "location",
    "ats",
    "posted_at",
    "first_seen_at",
    "last_seen_at",
    "closed_at",
    "description",
    "comp_min",
    "comp_max",
    "verdict",
    "score",
    "reasons",
    "embedding",
    "claimed_by",
    "status",
)
#: Additive (non-PRD) columns: name -> DDL fragment.
ADDITIVE_ROLE_COLUMNS = {
    "content_hash": "TEXT",
    "claimed_at": "TEXT",
    "external_id": "TEXT",
    "embedding_model": "TEXT",
    "missing_runs": "INTEGER NOT NULL DEFAULT 0",
    "comp_currency": "TEXT",  # ISO code of comp_min/comp_max when the collector knows it
    "claim_ttl_minutes": "INTEGER",  # lease length of the current claim (NULL: none or unknown)
}
ROLE_COLUMNS = PRD_ROLE_COLUMNS + tuple(ADDITIVE_ROLE_COLUMNS)

PRD_RUN_COLUMNS = ("id", "started_at", "coverage", "pass_count", "cut_counts")
ADDITIVE_RUN_COLUMNS = {"finished_at": "TEXT", "mode": "TEXT"}
RUN_COLUMNS = PRD_RUN_COLUMNS + tuple(ADDITIVE_RUN_COLUMNS)


def _in_list(values) -> str:
    return ", ".join("'%s'" % v for v in sorted(values))


_ROLES_DDL = f"""
CREATE TABLE IF NOT EXISTS roles (
    url             TEXT PRIMARY KEY,
    company         TEXT NOT NULL,
    title           TEXT NOT NULL,
    location        TEXT,
    ats             TEXT,
    posted_at       TEXT,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    closed_at       TEXT,
    description     TEXT,
    comp_min        INTEGER,
    comp_max        INTEGER,
    verdict         TEXT NOT NULL DEFAULT 'UNSCORED'
                    CHECK (verdict IN ({_in_list(VERDICTS)})),
    score           REAL,
    reasons         TEXT NOT NULL DEFAULT '[]',
    embedding       BLOB,
    claimed_by      TEXT,
    status          TEXT NOT NULL DEFAULT 'new'
                    CHECK (status IN ({_in_list(STATUSES)})),
    content_hash    TEXT,
    claimed_at      TEXT,
    external_id     TEXT,
    embedding_model TEXT,
    missing_runs    INTEGER NOT NULL DEFAULT 0,
    comp_currency   TEXT,
    claim_ttl_minutes INTEGER
)
"""

_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    coverage    TEXT NOT NULL,
    pass_count  INTEGER NOT NULL DEFAULT 0,
    cut_counts  TEXT NOT NULL DEFAULT '{}',
    finished_at TEXT,
    mode        TEXT
)
"""

# Small key/value table for stream state (e.g. last digest watermark).
_KV_DDL = """
CREATE TABLE IF NOT EXISTS kv (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at TEXT
)
"""

# first_seen_at immutability lives in the database, not in application code.
# BEFORE UPDATE OF fires when the column appears in the SET list, so a no-op
# assignment of the same value is allowed and any change aborts.
_TRIGGER_DDL = """
CREATE TRIGGER IF NOT EXISTS roles_first_seen_at_immutable
BEFORE UPDATE OF first_seen_at ON roles
FOR EACH ROW
WHEN NEW.first_seen_at IS NOT OLD.first_seen_at
BEGIN
    SELECT RAISE(ABORT, 'first_seen_at is immutable');
END
"""

_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_roles_company ON roles(company)",
    "CREATE INDEX IF NOT EXISTS idx_roles_verdict_status ON roles(verdict, status)",
    "CREATE INDEX IF NOT EXISTS idx_roles_first_seen ON roles(first_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at)",
)


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create tables/trigger/indexes; add missing additive columns.  Idempotent."""
    conn.execute(_ROLES_DDL)
    conn.execute(_RUNS_DDL)
    conn.execute(_KV_DDL)
    for table, additive in (("roles", ADDITIVE_ROLE_COLUMNS), ("runs", ADDITIVE_RUN_COLUMNS)):
        existing = set(_columns(conn, table))
        for name, ddl in additive.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    conn.execute(_TRIGGER_DDL)
    for stmt in _INDEXES:
        conn.execute(stmt)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
