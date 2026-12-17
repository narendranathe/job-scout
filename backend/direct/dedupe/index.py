"""``applied_index``: the local table of jobs already handled.

Owned by this module (not part of the shared ``roles`` / ``runs`` schema).  It
lives in the same SQLite file as the roles, is created on first use, and is
refreshed wholesale per source by ``python -m direct import-registry`` (or
automatically by the dedupe stage when the configured file changed).  The table
stores only the minimal fields of :class:`direct.dedupe.loaders.AppliedEntry`;
the database file is gitignored.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Optional

from direct import store
from direct.dedupe.loaders import AppliedEntry
from direct.models import iso_utc

TABLE = "applied_index"

_DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    ref         TEXT NOT NULL,
    url         TEXT NOT NULL DEFAULT '',
    company     TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    location    TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT '',
    handled     INTEGER NOT NULL DEFAULT 1,
    applied_on  TEXT NOT NULL DEFAULT '',
    imported_at TEXT
)
"""
_INDEX = f"CREATE INDEX IF NOT EXISTS idx_{TABLE}_source ON {TABLE}(source)"

#: kv key holding "<size>:<mtime_ns>" of the last auto-imported file per source
FINGERPRINT_KEY = "dedupe.fingerprint.{source}"


def ensure_applied_index(conn) -> None:
    conn.execute(_DDL)
    conn.execute(_INDEX)


def replace_source(conn, source: str, entries: Iterable[AppliedEntry], now: Any = None) -> int:
    """Replace every row of ``source`` with ``entries`` (one transaction).
    Returns the number of rows written.  Only this module's own table is
    touched (``roles`` rows are never deleted)."""
    ensure_applied_index(conn)
    ts = iso_utc(now) if now is not None else store.now_iso()
    rows = [
        (e.source or source, e.ref, e.url, e.company, e.title, e.location, e.external_id, e.status,
         1 if e.handled else 0, e.date, ts)
        for e in entries
    ]
    with store.transaction(conn):
        conn.execute(f"DELETE FROM {TABLE} WHERE source = ?", (source,))
        conn.executemany(
            f"INSERT INTO {TABLE} (source, ref, url, company, title, location, external_id, status, handled, "
            f"applied_on, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    return len(rows)


def load_entries(conn, *, only_handled: bool = True) -> list[AppliedEntry]:
    """Rows of the index as :class:`AppliedEntry` (handled ones by default)."""
    ensure_applied_index(conn)
    sql = f"SELECT * FROM {TABLE}"
    if only_handled:
        sql += " WHERE handled = 1"
    sql += " ORDER BY id"
    return [
        AppliedEntry(
            source=r["source"], ref=r["ref"], url=r["url"], company=r["company"], title=r["title"],
            location=r["location"], external_id=r["external_id"], status=r["status"], date=r["applied_on"],
        )
        for r in conn.execute(sql)
    ]


def count_entries(conn) -> dict:
    """``{source: rows}`` (all rows, handled or not)."""
    ensure_applied_index(conn)
    return {r["source"]: r["n"] for r in conn.execute(f"SELECT source, COUNT(*) AS n FROM {TABLE} GROUP BY source")}


def file_fingerprint(path: Optional[str]) -> Optional[str]:
    """``"<size>:<mtime_ns>"`` of an existing file, else None."""
    if not path:
        return None
    try:
        st = os.stat(Path(path).expanduser())
    except OSError:
        return None
    return f"{st.st_size}:{st.st_mtime_ns}"


def stored_fingerprint(conn, source: str) -> Optional[str]:
    return store.get_kv(conn, FINGERPRINT_KEY.format(source=source))


def store_fingerprint(conn, source: str, fingerprint: Optional[str], now: Any = None) -> None:
    store.set_kv(conn, FINGERPRINT_KEY.format(source=source), fingerprint, now)
