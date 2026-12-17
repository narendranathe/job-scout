"""SQLite access layer (WAL).  Every stream reads/writes roles through here.

The connection runs in autocommit mode (``isolation_level=None``): each
statement is atomic on its own and no transaction lingers between calls.  Use
:func:`transaction` for multi-statement atomicity.

Timestamps are ISO-8601 UTC strings ``YYYY-MM-DDTHH:MM:SSZ`` (lexicographic
order == chronological order).  ``now`` arguments accept a datetime, epoch
number or such a string.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence, Union

from direct.models import STATUSES, VERDICTS, NormalizedRole, dumps_json, iso_utc
from direct.schema import ensure_schema

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PACKAGE_DIR / "direct.db"
DB_ENV_VAR = "DIRECT_DB_PATH"

#: Columns callers may set explicitly on upsert_role (everything else is
#: employer-derived or system managed).
EXPLICIT_COLUMNS = frozenset(
    {
        "verdict",
        "score",
        "reasons",
        "embedding",
        "embedding_model",
        "status",
        "claimed_by",
        "claimed_at",
        "claim_ttl_minutes",
    }
)
_TERMINAL_STATUSES = ("applied", "skipped", "closed")

TimeLike = Union[datetime, int, float, str]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(value: TimeLike) -> str:
    out = iso_utc(value)
    if out is None:
        raise ValueError(f"cannot interpret {value!r} as a timestamp")
    return out


def db_path_from_env() -> Path:
    return Path(os.environ.get(DB_ENV_VAR) or DEFAULT_DB_PATH)


def open_db(path: Union[str, os.PathLike, None] = None, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open (creating if needed) the direct-sourcing DB and ensure the schema.

    ``path`` defaults to ``$DIRECT_DB_PATH`` or ``backend/direct/direct.db``;
    ``":memory:"`` is allowed.  Rows come back as ``sqlite3.Row``.
    """
    target = str(path) if path is not None else str(db_path_from_env())
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        target, timeout=30.0, isolation_level=None, check_same_thread=check_same_thread
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    ensure_schema(conn)
    return conn


def resolve_db_path(path: Union[str, os.PathLike, None] = None) -> str:
    """The database location as a string: ``path``, else ``$DIRECT_DB_PATH``, else the default."""
    return str(path) if path is not None else str(db_path_from_env())


def open_db_readonly(path: Union[str, os.PathLike, None] = None, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open an EXISTING database strictly read-only (SQLite ``mode=ro`` URI).

    Writes fail inside SQLite itself (``attempt to write a readonly database``),
    whatever the caller does; ``PRAGMA query_only`` is set on top as a second
    lock.  Unlike :func:`open_db` this never creates the file, never runs
    ``ensure_schema`` (so a database from an older schema is read as it is) and
    never changes the journal mode.  A WAL database needs its directory (or its
    ``-wal``/``-shm`` files) readable by the reading process; see the MCP
    README for the split deployment.  ``:memory:`` is rejected.
    """
    target = resolve_db_path(path)
    if target == ":memory:":
        raise ValueError("a read-only connection needs a database file, not ':memory:'")
    uri = Path(target).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0, isolation_level=None, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA query_only = ON")
    return conn


def snapshot_readonly_copy(dest: Union[str, os.PathLike], path: Union[str, os.PathLike, None] = None) -> Path:
    """Write a consistent, non-WAL copy of the database to ``dest`` (``VACUUM INTO``).

    The copy is meant for a reader that cannot write next to the file (a
    read-only mount, another OS user): a rollback-journal database needs no
    ``-shm``/``-wal`` files, which :func:`open_db_readonly` could not create
    there.  The source is opened read-only; ``dest`` is replaced atomically, so
    a reader never sees a half-written file.  Returns ``dest``.
    """
    dest_path = Path(dest)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_path.with_name(dest_path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    # VACUUM is refused under query_only, so use a bare mode=ro connection (still unable to write the source)
    src = sqlite3.connect(Path(resolve_db_path(path)).resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
    try:
        src.execute("VACUUM INTO ?", (str(tmp),))
    finally:
        src.close()
    os.replace(tmp, dest_path)
    return dest_path


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT/ROLLBACK.  Nested use joins the outer one."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


# --------------------------------------------------------------------------- #
# Row helpers
# --------------------------------------------------------------------------- #


def _loads(text: Optional[str], default: Any) -> Any:
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _role_dict(row: sqlite3.Row, include_embedding: bool = False) -> dict:
    out = {k: row[k] for k in row.keys()}
    out["reasons"] = _loads(out.get("reasons"), [])
    if not include_embedding:
        out.pop("embedding", None)
    return out


def _check_choice(value: str, allowed: frozenset, label: str) -> str:
    if value not in allowed:
        raise ValueError(f"unknown {label} {value!r}; expected one of {sorted(allowed)}")
    return value


def _comp_currency(data: Mapping[str, Any]) -> Optional[str]:
    """Currency of the disclosed comp: a ``comp_currency`` key, else ``extra['comp_currency']``."""
    cur = data.get("comp_currency")
    if not cur and isinstance(data.get("extra"), Mapping):
        cur = data["extra"].get("comp_currency")
    cur = str(cur).strip().upper() if cur else ""
    return cur or None


def _role_values(role: Union[NormalizedRole, Mapping[str, Any]]) -> dict:
    if isinstance(role, NormalizedRole):
        data = role.to_dict()
    else:
        data = dict(role)
        if not data.get("content_hash"):
            from direct.models import compute_content_hash

            data["content_hash"] = compute_content_hash(
                data.get("title", ""), data.get("location", ""), data.get("description", "")
            )
    return {
        "url": data["url"],
        "company": data["company"],
        "title": data["title"],
        "location": data.get("location") or "",
        "ats": data.get("ats") or "",
        "posted_at": iso_utc(data.get("posted_at")),
        "description": data.get("description") or "",
        "comp_min": data.get("comp_min"),
        "comp_max": data.get("comp_max"),
        "comp_currency": _comp_currency(data),
        "content_hash": data.get("content_hash") or None,
        "external_id": None if data.get("external_id") is None else str(data["external_id"]),
    }


# --------------------------------------------------------------------------- #
# Roles
# --------------------------------------------------------------------------- #


def upsert_role(
    conn: sqlite3.Connection,
    role: Union[NormalizedRole, Mapping[str, Any]],
    now: TimeLike,
    **explicit: Any,
) -> str:
    """Insert or refresh a role; returns ``"inserted"`` or ``"updated"``.

    * Insert: ``first_seen_at = last_seen_at = now``, verdict ``UNSCORED``,
      status ``new``.
    * Conflict: only employer-derived fields and ``last_seen_at`` are
      refreshed; ``closed_at`` is cleared and ``missing_runs`` reset (the role
      is visibly open again; a ``closed`` status goes back to ``new``).
      ``first_seen_at`` is never written (and a DB trigger forbids changing it).
    * Empty ``description`` / missing ``posted_at`` / missing comp in the new
      data never wipe stored values (list endpoints often omit them).
    * ``verdict/score/reasons/embedding/embedding_model/status/claimed_by/
      claimed_at`` are untouched on conflict unless passed as keyword args.
    """
    unknown = set(explicit) - EXPLICIT_COLUMNS
    if unknown:
        raise TypeError(f"upsert_role got unexpected explicit columns: {sorted(unknown)}")
    if "verdict" in explicit:
        _check_choice(explicit["verdict"], VERDICTS, "verdict")
    if "status" in explicit:
        _check_choice(explicit["status"], STATUSES, "status")
    if "reasons" in explicit and not isinstance(explicit["reasons"], str):
        explicit["reasons"] = dumps_json(explicit["reasons"])

    ts = _ts(now)
    vals = _role_values(role)
    existed = conn.execute("SELECT 1 FROM roles WHERE url = ?", (vals["url"],)).fetchone() is not None

    insert_cols = dict(vals)
    insert_cols.update(first_seen_at=ts, last_seen_at=ts, closed_at=None, missing_runs=0)
    insert_cols.update(explicit)

    updates = {
        "company": "excluded.company",
        "title": "excluded.title",
        "location": "excluded.location",
        "ats": "excluded.ats",
        "posted_at": "COALESCE(excluded.posted_at, roles.posted_at)",
        "description": "CASE WHEN excluded.description IS NULL OR excluded.description = '' "
        "THEN roles.description ELSE excluded.description END",
        "content_hash": "CASE WHEN excluded.description IS NULL OR excluded.description = '' "
        "THEN COALESCE(roles.content_hash, excluded.content_hash) ELSE excluded.content_hash END",
        "comp_min": "COALESCE(excluded.comp_min, roles.comp_min)",
        "comp_max": "COALESCE(excluded.comp_max, roles.comp_max)",
        # the currency travels with the figures: keep the stored one only while the stored figures are kept
        "comp_currency": "CASE WHEN excluded.comp_min IS NULL AND excluded.comp_max IS NULL "
        "THEN roles.comp_currency ELSE excluded.comp_currency END",
        "external_id": "COALESCE(excluded.external_id, roles.external_id)",
        "last_seen_at": "excluded.last_seen_at",
        "closed_at": "NULL",
        "missing_runs": "0",
    }
    if "status" not in explicit:
        updates["status"] = "CASE WHEN roles.status = 'closed' THEN 'new' ELSE roles.status END"
    for col in explicit:
        updates[col] = f"excluded.{col}"

    cols = list(insert_cols)
    sql = (
        f"INSERT INTO roles ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
        f"ON CONFLICT(url) DO UPDATE SET "
        + ", ".join(f"{c} = {expr}" for c, expr in updates.items())
    )
    conn.execute(sql, [insert_cols[c] for c in cols])
    return "updated" if existed else "inserted"


def get_role(conn: sqlite3.Connection, url: str, *, include_embedding: bool = False) -> Optional[dict]:
    row = conn.execute("SELECT * FROM roles WHERE url = ?", (url,)).fetchone()
    return _role_dict(row, include_embedding) if row else None


def _as_list(value: Union[str, Sequence[str], None]) -> Optional[list]:
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    return list(value)


def list_roles(
    conn: sqlite3.Connection,
    verdict: Union[str, Sequence[str], None] = None,
    status: Union[str, Sequence[str], None] = None,
    since: Optional[TimeLike] = None,
    limit: int = 100,
    offset: int = 0,
    *,
    company: Optional[str] = None,
    include_closed: bool = True,
    include_embedding: bool = False,
) -> list[dict]:
    """Roles newest-first by ``first_seen_at`` (``since`` filters on it)."""
    where, args = [], []
    verdicts, statuses = _as_list(verdict), _as_list(status)
    if verdicts:
        where.append(f"verdict IN ({', '.join('?' for _ in verdicts)})")
        args.extend(verdicts)
    if statuses:
        where.append(f"status IN ({', '.join('?' for _ in statuses)})")
        args.extend(statuses)
    if since is not None:
        where.append("first_seen_at >= ?")
        args.append(_ts(since))
    if company:
        where.append("company = ?")
        args.append(company)
    if not include_closed:
        where.append("closed_at IS NULL")
    sql = "SELECT * FROM roles"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY first_seen_at DESC, url ASC LIMIT ? OFFSET ?"
    args.extend([int(limit), int(offset)])
    return [_role_dict(r, include_embedding) for r in conn.execute(sql, args)]


def count_roles(conn: sqlite3.Connection, group_by: str = "verdict") -> dict:
    if group_by not in {"verdict", "status", "company", "ats"}:
        raise ValueError("group_by must be verdict, status, company or ats")
    rows = conn.execute(f"SELECT {group_by} AS k, COUNT(*) AS n FROM roles GROUP BY {group_by}")
    return {r["k"]: r["n"] for r in rows}


def set_verdict(
    conn: sqlite3.Connection,
    url: str,
    verdict: str,
    score: Optional[float] = None,
    reasons: Optional[Any] = None,
    status: Optional[str] = None,
) -> bool:
    """Set verdict (+ score/reasons/status when given).  False if url unknown."""
    _check_choice(verdict, VERDICTS, "verdict")
    sets, args = ["verdict = ?"], [verdict]
    if score is not None:
        sets.append("score = ?")
        args.append(score)
    if reasons is not None:
        sets.append("reasons = ?")
        args.append(reasons if isinstance(reasons, str) else dumps_json(reasons))
    if status is not None:
        _check_choice(status, STATUSES, "status")
        sets.append("status = ?")
        args.append(status)
    args.append(url)
    return conn.execute(f"UPDATE roles SET {', '.join(sets)} WHERE url = ?", args).rowcount > 0


def set_status(conn: sqlite3.Connection, url: str, status: str) -> bool:
    _check_choice(status, STATUSES, "status")
    return conn.execute("UPDATE roles SET status = ? WHERE url = ?", (status, url)).rowcount > 0


def set_embedding(conn: sqlite3.Connection, url: str, embedding: Optional[bytes], model: Optional[str]) -> bool:
    return (
        conn.execute(
            "UPDATE roles SET embedding = ?, embedding_model = ? WHERE url = ?",
            (embedding, model, url),
        ).rowcount
        > 0
    )


def reconcile_closed(
    conn: sqlite3.Connection,
    company: str,
    seen_urls: Iterable[str],
    collector_ok: bool,
    now: TimeLike,
    min_missing_runs: int = 2,
) -> list[str]:
    """Close roles of ``company`` that vanished; returns the closed URLs.

    NEVER closes anything when ``collector_ok`` is False (a failed or partial
    collection says nothing about what is still open).  A role must be absent
    from ``min_missing_runs`` consecutive ok runs before it is closed; seen
    roles had their counter reset by :func:`upsert_role`.  Closing sets
    ``closed_at``; ``status`` becomes ``closed`` only for ``new``/``digested``
    roles so claims and applications are never silently overwritten.
    """
    if not collector_ok:
        return []
    ts = _ts(now)
    seen = set(seen_urls)
    closed: list[str] = []
    with transaction(conn):
        rows = conn.execute(
            "SELECT url, missing_runs FROM roles WHERE company = ? AND closed_at IS NULL",
            (company,),
        ).fetchall()
        for row in rows:
            if row["url"] in seen:
                continue
            misses = (row["missing_runs"] or 0) + 1
            if misses >= min_missing_runs:
                conn.execute(
                    "UPDATE roles SET missing_runs = ?, closed_at = ?, "
                    "status = CASE WHEN status IN ('new','digested') THEN 'closed' ELSE status END "
                    "WHERE url = ?",
                    (misses, ts, row["url"]),
                )
                closed.append(row["url"])
            else:
                conn.execute("UPDATE roles SET missing_runs = ? WHERE url = ?", (misses, row["url"]))
    return closed


# --------------------------------------------------------------------------- #
# Claims (agent coordination)
# --------------------------------------------------------------------------- #

DEFAULT_CLAIM_TTL_SECONDS = 900


def _ttl_minutes(ttl_seconds: int) -> int:
    """Whole minutes (rounded up, at least 1) for a ttl given in seconds."""
    return max(1, -(-int(ttl_seconds) // 60))


def claim_role(
    conn: sqlite3.Connection,
    url: str,
    agent: str,
    now: TimeLike,
    ttl_seconds: int = DEFAULT_CLAIM_TTL_SECONDS,
    *,
    claim_ttl_minutes: Optional[int] = None,
) -> bool:
    """Atomically claim a role for ``agent``; True iff this call got it.

    One UPDATE decides: the role must be open, not applied/skipped/closed, and
    unclaimed, claimed by the same agent, or claimed with a claim older than
    ``ttl_seconds``.  Sets ``claimed_by``, ``claimed_at`` and status ``claimed``.

    The lease length travels with the claim in ``claim_ttl_minutes``: the given
    value, else ``ttl_seconds`` rounded up to whole minutes.  A refused claim
    changes nothing.  ``release_role`` clears it again.
    """
    if not agent:
        raise ValueError("agent must be a non-empty string")
    ts = _ts(now)
    cutoff = _ts(datetime.fromisoformat(ts.replace("Z", "+00:00")) - timedelta(seconds=ttl_seconds))
    minutes = max(1, int(claim_ttl_minutes)) if claim_ttl_minutes is not None else _ttl_minutes(ttl_seconds)
    cur = conn.execute(
        "UPDATE roles SET claimed_by = ?, claimed_at = ?, status = 'claimed', claim_ttl_minutes = ? "
        "WHERE url = ? AND closed_at IS NULL "
        "AND status NOT IN ('applied','skipped','closed') "
        "AND (claimed_by IS NULL OR claimed_at IS NULL OR claimed_at < ? OR claimed_by = ?)",
        (agent, ts, minutes, url, cutoff, agent),
    )
    return cur.rowcount == 1


def set_claim_ttl(conn: sqlite3.Connection, url: str, agent: str, minutes: int) -> bool:
    """Change the lease length of a claim ``agent`` holds (whole minutes, at least 1)."""
    cur = conn.execute(
        "UPDATE roles SET claim_ttl_minutes = ? WHERE url = ? AND claimed_by = ?",
        (max(1, int(minutes)), url, agent),
    )
    return cur.rowcount == 1


def release_role(
    conn: sqlite3.Connection, url: str, agent: Optional[str] = None, status: str = "digested"
) -> bool:
    """Drop a claim (only ``agent``'s when given).  Roles still in
    ``claimed``/``awaiting_approval`` go back to ``status``; others keep theirs."""
    _check_choice(status, STATUSES, "status")
    cur = conn.execute(
        "UPDATE roles SET claimed_by = NULL, claimed_at = NULL, claim_ttl_minutes = NULL, "
        "status = CASE WHEN status IN ('claimed','awaiting_approval') THEN ? ELSE status END "
        "WHERE url = ? AND claimed_by IS NOT NULL AND (? IS NULL OR claimed_by = ?)",
        (status, url, agent, agent),
    )
    return cur.rowcount == 1


def heartbeat_claim(conn: sqlite3.Connection, url: str, agent: str, now: TimeLike) -> bool:
    """Refresh ``claimed_at`` for a claim ``agent`` still holds."""
    cur = conn.execute(
        "UPDATE roles SET claimed_at = ? WHERE url = ? AND claimed_by = ?", (_ts(now), url, agent)
    )
    return cur.rowcount == 1


# --------------------------------------------------------------------------- #
# Runs and kv
# --------------------------------------------------------------------------- #


def record_run(
    conn: sqlite3.Connection,
    started_at: TimeLike,
    coverage: Any,
    pass_count: int,
    cut_counts: Mapping[str, int],
    *,
    finished_at: Optional[TimeLike] = None,
    mode: Optional[str] = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO runs (started_at, coverage, pass_count, cut_counts, finished_at, mode) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            _ts(started_at),
            coverage if isinstance(coverage, str) else dumps_json(coverage),
            int(pass_count),
            dumps_json(dict(cut_counts)),
            _ts(finished_at) if finished_at is not None else None,
            mode,
        ),
    )
    return int(cur.lastrowid)


def latest_runs(conn: sqlite3.Connection, n: int = 1) -> list[dict]:
    """The ``n`` most recent runs, newest first, JSON columns parsed."""
    rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (int(n),)).fetchall()
    out = []
    for row in rows:
        d = {k: row[k] for k in row.keys()}
        d["coverage"] = _loads(d["coverage"], {})
        d["cut_counts"] = _loads(d["cut_counts"], {})
        out.append(d)
    return out


def get_kv(conn: sqlite3.Connection, key: str, default: Optional[str] = None) -> Optional[str]:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_kv(conn: sqlite3.Connection, key: str, value: Optional[str], now: Optional[TimeLike] = None) -> None:
    conn.execute(
        "INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, _ts(now) if now is not None else now_iso()),
    )


def delete_kv(conn: sqlite3.Connection, key: str) -> bool:
    """Remove ``key`` from the kv table; True iff a row was deleted (idempotent)."""
    return conn.execute("DELETE FROM kv WHERE key = ?", (key,)).rowcount > 0
