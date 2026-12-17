"""Agent-facing tools as plain Python (no MCP SDK needed).

Every tool returns ``{"ok": bool, "data": ..., "error": "<code>: <message>",
"error_code": "<code>"}`` (``error``/``error_code`` only when ``ok`` is false,
``data`` is ``None`` then unless the error carries context).  Nothing here
submits, fills in or posts an application, and nothing fetches a third-party
page: the tools only read and update the local SQLite store.

Approval rule (enforced in code, see ``approval.py``):

* an agent claims a role, prepares its application, then calls
  :func:`request_approval`; the role becomes ``awaiting_approval``;
* only a human can run ``python -m direct approve <url>``, which prints a
  one-time code (15 minutes, bound to that url) that no tool ever returns;
* :func:`record_outcome` refuses status ``applied`` without that valid code.

Layout: module-level functions take an open ``conn`` first (and a keyword
``now``) so they are easy to test; :class:`Toolbox` binds a DB path and a clock
and exposes the same tools without ``conn`` (a fresh connection per call, so it
is safe to call from many threads).
"""

from __future__ import annotations

import functools
import html
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

from direct import store
from direct.mcp_server import approval
from direct.models import VERDICTS, iso_utc
from direct.scoring import provenance

log = logging.getLogger(__name__)

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_OFFSET = 100_000
DEFAULT_CLAIM_TTL_MINUTES = 120
MIN_CLAIM_TTL_MINUTES = 1
MAX_CLAIM_TTL_MINUTES = 24 * 60
EXCERPT_CHARS = 300
FULL_DESCRIPTION_CHARS = 20_000
MAX_NOTE_CHARS = 500
MAX_QUERY_TERMS = 8
MAX_TERM_CHARS = 64
MAX_URL_CHARS = 2048
MAX_PROBLEM_TARGETS = 50
MAX_ALARMS = 30

_OPEN_STATUSES = ("new", "digested", "claimed", "awaiting_approval")
_TERMINAL_STATUSES = ("applied", "skipped", "closed")
_AGENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")

#: name -> (read_only, description).  server.py registers exactly these.
APPROVAL_RULE = (
    "Approval rule: this server never submits, fills in or posts an application and never "
    "fetches third-party pages. A role can only be recorded as 'applied' with a one-time "
    "approval code that a human mints with `python -m direct approve <url>`; no tool returns "
    "or creates such a code."
)
TOOL_SPECS: dict[str, tuple[bool, str]] = {
    "list_new_pass": (
        True,
        "List open roles the pipeline judged PASS (best score first), with claim status. "
        "Compact: descriptions are short excerpts (use get_role for the full text). "
        "limit<=100, default 20.",
    ),
    "search_roles": (
        True,
        "Search stored roles by text (title/company/location/description), verdict and company. "
        "Compact, paginated (limit<=100, default 20; offset), with claim status.",
    ),
    "get_role": (True, "Full record for one role url: description, reasons, claim and approval state."),
    "claim_role": (
        False,
        "Claim a role for agent_id so no other agent works on it. A lease (ttl_minutes, default 120, "
        "1..1440) that expires unless refreshed with heartbeat_claim; another agent can claim it after "
        "expiry. Claiming does not apply to anything.",
    ),
    "release_role": (False, "Release a claim you hold (only the owner can). Role returns to the queue."),
    "heartbeat_claim": (
        False,
        "Refresh your claim's lease. Call it more often than the ttl while you work or wait for a human.",
    ),
    "request_approval": (
        False,
        "Mark a role you hold as awaiting_approval and leave a note for the human. Returns no code: "
        "the human must run `python -m direct approve <url>` and hand you the one-time code.",
    ),
    "coverage_report": (
        True,
        "Latest sweep coverage: per-ATS status counts, failures/alarms (blocked, rate_limited, "
        "tenant_migrated, 404 tokens, count drops), degraded components and role counts.",
    ),
    "record_outcome": (
        False,
        "Record how a role ended. status 'applied' REQUIRES the valid one-time approval_code the human "
        "gave you (wrong, expired, reused or other-role codes are rejected); status 'skipped' needs "
        "agent_id of the claim holder. This records a decision; it does not submit anything.",
    ),
}
TOOL_NAMES = tuple(TOOL_SPECS)
#: Tools that only read; they open the database read-only (``store.open_db_readonly``).
READ_TOOL_NAMES = frozenset(name for name, (read_only, _) in TOOL_SPECS.items() if read_only)


# --------------------------------------------------------------------------- #
# Result helpers and validation
# --------------------------------------------------------------------------- #


class ToolError(Exception):
    def __init__(self, code: str, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def ok(data: Any) -> dict:
    return {"ok": True, "data": data}


def fail(code: str, message: str, data: Any = None) -> dict:
    return {"ok": False, "error": f"{code}: {message}", "error_code": code, "data": data}


class _Result(dict):
    """A ready-made failure a tool body returns after committing its transaction."""


def _tool(fn: Callable) -> Callable:
    """Wrap a tool body: ToolError -> structured failure; never raises."""

    @functools.wraps(fn)
    def wrapper(conn, *args, **kwargs):
        try:
            out = fn(conn, *args, **kwargs)
            return out if isinstance(out, _Result) else ok(out)
        except ToolError as exc:
            return fail(exc.code, exc.message, exc.data)
        except sqlite3.Error as exc:
            log.warning("direct mcp tool %s: storage error %s", fn.__name__, type(exc).__name__)
            return fail("storage_error", f"database error ({type(exc).__name__})")
        except Exception as exc:  # noqa: BLE001 - an agent-facing surface must not crash the server
            log.exception("direct mcp tool %s failed", fn.__name__)
            return fail("internal_error", f"unexpected {type(exc).__name__}")

    return wrapper


def _int_arg(value: Any, name: str, default: int, lo: int, hi: int) -> int:
    """Clamp a numeric argument into [lo, hi]; None -> default."""
    if value is None:
        return default
    if isinstance(value, bool):
        raise ToolError("invalid_argument", f"{name} must be an integer")
    if isinstance(value, str):
        value = value.strip()
        if not re.fullmatch(r"-?\d+", value):
            raise ToolError("invalid_argument", f"{name} must be an integer")
    try:
        number = int(float(value)) if isinstance(value, float) else int(value)
    except (TypeError, ValueError, OverflowError):
        raise ToolError("invalid_argument", f"{name} must be an integer") from None
    return max(lo, min(hi, number))


def _limit(value: Any) -> int:
    return _int_arg(value, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)


def _offset(value: Any) -> int:
    return _int_arg(value, "offset", 0, 0, MAX_OFFSET)


def _agent(agent_id: Any) -> str:
    if not isinstance(agent_id, str) or not _AGENT_RE.match(agent_id):
        raise ToolError(
            "invalid_argument",
            "agent_id must be 1-64 characters from A-Z a-z 0-9 . _ : @ - and start with a letter or digit",
        )
    return agent_id


def _url_arg(url: Any) -> str:
    if not isinstance(url, str) or not url or len(url) > MAX_URL_CHARS or _CONTROL_RE.search(url):
        raise ToolError("invalid_argument", f"url must be a non-empty string of at most {MAX_URL_CHARS} characters")
    return url


def _existing_role(conn, url: Any) -> dict:
    url = _url_arg(url)
    role = store.get_role(conn, url)
    if role is None:
        raise ToolError("not_found", "no role with that url in the store")
    return role


def _ts(now: Any) -> str:
    out = iso_utc(now if now is not None else store.now_iso())
    if out is None:
        raise ToolError("invalid_argument", "unusable clock value")
    return out


def _shift(ts: str, **delta) -> str:
    base = datetime.fromisoformat(ts.replace("Z", "+00:00")) + timedelta(**delta)
    return base.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(text: Any, limit: int) -> str:
    if text is None:
        return ""
    out = _CONTROL_RE.sub(" ", str(text))
    out = " ".join(out.split())
    return out[:limit]


def _plain(text: Optional[str]) -> str:
    if not text:
        return ""
    stripped = _TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", text))
    return " ".join(html.unescape(stripped).split())


def _excerpt(plain: str, limit: int) -> tuple[str, bool]:
    if len(plain) <= limit:
        return plain, False
    return plain[:limit].rstrip() + "...", True


# --------------------------------------------------------------------------- #
# Claim/lease helpers
# --------------------------------------------------------------------------- #


def _lease_seconds(conn, url: str) -> int:
    """Lease length chosen by the claim holder (stored with the claim; default 2 h).

    The foundation's ``claim_role`` takes the ttl from the *contender*, so a
    contender asking for ttl=1 could steal a 2-hour lease.  These tools store
    the holder's ttl in ``roles.claim_ttl_minutes`` and apply it themselves (see
    claim_role below).  Claims made before that column existed carry it in the
    legacy ``claim_lease:*`` kv key, which is still honoured."""
    try:
        row = conn.execute("SELECT claim_ttl_minutes FROM roles WHERE url = ?", (url,)).fetchone()
    except sqlite3.OperationalError:  # a read-only copy made before the column existed
        row = None
    secs = None
    if row is not None and row["claim_ttl_minutes"]:
        secs = int(row["claim_ttl_minutes"]) * 60
    else:
        raw = approval.kv_get(conn, approval.lease_key(url))
        try:
            secs = int(raw) if raw else None
        except ValueError:
            secs = None
    if secs is None:
        secs = DEFAULT_CLAIM_TTL_MINUTES * 60
    return max(MIN_CLAIM_TTL_MINUTES * 60, min(MAX_CLAIM_TTL_MINUTES * 60, secs))


def _claim_info(conn, url: str, claimed_by: Optional[str], claimed_at: Optional[str], now: str) -> Optional[dict]:
    if not claimed_by:
        return None
    lease = _lease_seconds(conn, url)
    expires = _shift(claimed_at, seconds=lease) if claimed_at else None
    # same comparison the store uses for takeover: claimed_at < now - lease
    active = bool(claimed_at) and claimed_at >= _shift(now, seconds=-lease)
    return {"by": claimed_by, "at": claimed_at, "expires_at": expires, "active": active}


_SUMMARY_SQL = (
    "SELECT url, company, title, location, ats, posted_at, first_seen_at, closed_at, comp_min, comp_max, "
    "verdict, score, reasons, claimed_by, claimed_at, status, "
    "substr(description, 1, 4000) AS desc_head, length(description) AS desc_len FROM roles"
)


def _reasons_brief(raw: Any, limit: int = 3) -> list[str]:
    try:
        items = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except ValueError:
        return []
    out = []
    for item in items[:limit]:
        if isinstance(item, dict):
            out.append(_clean(f"{item.get('stage', '')}.{item.get('rule', '')}: {item.get('detail', '')}", 140))
    return out


def _reasons_list(raw: Any) -> list:
    try:
        items = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except ValueError:
        return []
    return items if isinstance(items, list) else []


def _summary(conn, row: sqlite3.Row, now: str) -> dict:
    plain = _plain(row["desc_head"])
    excerpt, cut = _excerpt(plain, EXCERPT_CHARS)
    cut = cut or (row["desc_len"] or 0) > 4000
    return {
        "url": row["url"],
        "company": row["company"],
        "title": row["title"],
        "location": row["location"] or "",
        "ats": row["ats"] or "",
        "posted_at": row["posted_at"],
        "first_seen_at": row["first_seen_at"],
        "closed": row["closed_at"] is not None,
        "comp_min": row["comp_min"],
        "comp_max": row["comp_max"],
        "verdict": row["verdict"],
        "score": None if row["score"] is None else round(float(row["score"]), 3),
        "reasons": _reasons_brief(row["reasons"]),
        "scored_with": provenance.scored_with(_reasons_list(row["reasons"]), row["desc_head"] or ""),
        "status": row["status"],
        "claim": _claim_info(conn, row["url"], row["claimed_by"], row["claimed_at"], now),
        "description_excerpt": excerpt,
        "description_truncated": cut,
    }


def _page(items: list, total: int, limit: int, offset: int) -> dict:
    return {
        "items": items,
        "count": len(items),
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


def _verdict_filter(verdict: Any) -> Optional[list[str]]:
    if verdict is None or verdict == "":
        return None
    values = [verdict] if isinstance(verdict, str) else list(verdict) if isinstance(verdict, (list, tuple)) else None
    if not values or any(not isinstance(v, str) for v in values):
        raise ToolError("invalid_argument", "verdict must be a string or a list of strings")
    values = [v.upper() for v in values]
    bad = [v for v in values if v not in VERDICTS]
    if bad:
        raise ToolError("invalid_argument", f"verdict must be one of {sorted(VERDICTS)}")
    return values


def _like_escape(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --------------------------------------------------------------------------- #
# Read tools
# --------------------------------------------------------------------------- #


@_tool
def list_new_pass(
    conn,
    limit: Any = DEFAULT_LIMIT,
    since: Any = None,
    min_score: Any = None,
    include_claimed: bool = True,
    offset: Any = 0,
    sort: str = "score",
    *,
    now: Any = None,
) -> dict:
    """Open PASS roles, best score first (``sort="newest"`` for first_seen_at).

    ``since``: ISO date/time, only roles first seen at or after it.
    ``min_score``: 0..1 (clamped).  ``include_claimed=False`` hides roles whose
    claim lease is still active."""
    ts = _ts(now)
    limit, offset = _limit(limit), _offset(offset)
    where = ["verdict = 'PASS'", "closed_at IS NULL", f"status IN ({', '.join('?' for _ in _OPEN_STATUSES)})"]
    args: list = list(_OPEN_STATUSES)
    if since not in (None, ""):
        since_ts = iso_utc(since)
        if since_ts is None:
            raise ToolError("invalid_argument", "since must be an ISO-8601 date or timestamp")
        where.append("first_seen_at >= ?")
        args.append(since_ts)
    if min_score is not None:
        if isinstance(min_score, bool) or not isinstance(min_score, (int, float, str)):
            raise ToolError("invalid_argument", "min_score must be a number between 0 and 1")
        try:
            floor = max(0.0, min(1.0, float(min_score)))
        except ValueError:
            raise ToolError("invalid_argument", "min_score must be a number between 0 and 1") from None
        where.append("score >= ?")
        args.append(floor)
    if sort not in ("score", "newest"):
        raise ToolError("invalid_argument", "sort must be 'score' or 'newest'")
    order = (
        "score IS NULL, score DESC, first_seen_at DESC, url ASC"
        if sort == "score"
        else "first_seen_at DESC, score DESC, url ASC"
    )
    clause = " WHERE " + " AND ".join(where)
    if include_claimed:
        total = conn.execute("SELECT COUNT(*) AS n FROM roles" + clause, args).fetchone()["n"]
        rows = conn.execute(f"{_SUMMARY_SQL}{clause} ORDER BY {order} LIMIT ? OFFSET ?", args + [limit, offset]).fetchall()
    else:
        light = conn.execute(f"SELECT url, claimed_by, claimed_at FROM roles{clause} ORDER BY {order}", args).fetchall()
        free = [
            r["url"]
            for r in light
            if not (_claim_info(conn, r["url"], r["claimed_by"], r["claimed_at"], ts) or {}).get("active")
        ]
        total = len(free)
        page_urls = free[offset : offset + limit]
        by_url = {}
        if page_urls:
            marks = ", ".join("?" for _ in page_urls)
            by_url = {r["url"]: r for r in conn.execute(f"{_SUMMARY_SQL} WHERE url IN ({marks})", page_urls)}
        rows = [by_url[u] for u in page_urls if u in by_url]
    return _page([_summary(conn, r, ts) for r in rows], total, limit, offset)


@_tool
def search_roles(
    conn,
    query: Any = None,
    verdict: Any = None,
    company: Any = None,
    limit: Any = DEFAULT_LIMIT,
    offset: Any = 0,
    include_closed: bool = False,
    *,
    now: Any = None,
) -> dict:
    """Words in ``query`` must all appear (case-insensitive) in title, company,
    location or description.  ``company`` is an exact, case-insensitive match."""
    ts = _ts(now)
    limit, offset = _limit(limit), _offset(offset)
    where: list[str] = []
    args: list = []
    if query not in (None, ""):
        if not isinstance(query, str):
            raise ToolError("invalid_argument", "query must be a string")
        terms = [t[:MAX_TERM_CHARS] for t in query.split()][:MAX_QUERY_TERMS]
        for term in terms:
            pat = f"%{_like_escape(term)}%"
            where.append(
                "(title LIKE ? ESCAPE '\\' OR company LIKE ? ESCAPE '\\' "
                "OR location LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\')"
            )
            args.extend([pat] * 4)
    verdicts = _verdict_filter(verdict)
    if verdicts:
        where.append(f"verdict IN ({', '.join('?' for _ in verdicts)})")
        args.extend(verdicts)
    if company not in (None, ""):
        if not isinstance(company, str) or len(company) > 200:
            raise ToolError("invalid_argument", "company must be a string of at most 200 characters")
        where.append("company = ? COLLATE NOCASE")
        args.append(company)
    if not include_closed:
        where.append("closed_at IS NULL")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute("SELECT COUNT(*) AS n FROM roles" + clause, args).fetchone()["n"]
    rows = conn.execute(
        f"{_SUMMARY_SQL}{clause} ORDER BY first_seen_at DESC, url ASC LIMIT ? OFFSET ?", args + [limit, offset]
    ).fetchall()
    return _page([_summary(conn, r, ts) for r in rows], total, limit, offset)


@_tool
def get_role(conn, url: Any, *, now: Any = None) -> dict:
    """Full record (description up to 20k characters, then ``truncated``)."""
    ts = _ts(now)
    role = _existing_role(conn, url)
    plain = _plain(role.get("description"))
    text, cut = _excerpt(plain, FULL_DESCRIPTION_CHARS)
    reasons = role.get("reasons") or []
    return {
        "url": role["url"],
        "company": role["company"],
        "title": role["title"],
        "location": role.get("location") or "",
        "ats": role.get("ats") or "",
        "posted_at": role.get("posted_at"),
        "first_seen_at": role["first_seen_at"],
        "last_seen_at": role["last_seen_at"],
        "closed_at": role.get("closed_at"),
        "comp_min": role.get("comp_min"),
        "comp_max": role.get("comp_max"),
        "verdict": role["verdict"],
        "score": None if role.get("score") is None else round(float(role["score"]), 3),
        "reasons": [
            {k: (_clean(v, 300) if isinstance(v, str) else v) for k, v in r.items()}
            for r in reasons[:30]
            if isinstance(r, dict)
        ],
        "reasons_truncated": len(reasons) > 30,
        "scored_with": provenance.scored_with(reasons, role.get("description") or ""),
        "status": role["status"],
        "claim": _claim_info(conn, role["url"], role.get("claimed_by"), role.get("claimed_at"), ts),
        "approval_pending": approval.has_active_code(conn, role["url"], ts),
        "description": text,
        "description_truncated": cut,
    }


# --------------------------------------------------------------------------- #
# Claim tools
# --------------------------------------------------------------------------- #


def _claim_payload(conn, url: str, now: str) -> dict:
    role = store.get_role(conn, url) or {}
    return {
        "url": url,
        "status": role.get("status"),
        "claim": _claim_info(conn, url, role.get("claimed_by"), role.get("claimed_at"), now),
    }


@_tool
def claim_role(
    conn, url: Any, agent_id: Any, ttl_minutes: Any = DEFAULT_CLAIM_TTL_MINUTES, *, now: Any = None
) -> dict:
    """Claim ``url`` for ``agent_id`` with a lease of ``ttl_minutes`` (1..1440).

    Runs in one ``BEGIN IMMEDIATE`` transaction around the foundation's atomic
    ``store.claim_role``: exactly one of many concurrent claimers wins.  The
    holder's own lease length is honoured (the store would otherwise use the
    contender's ttl); an expired lease can be taken over by any agent."""
    agent = _agent(agent_id)
    ttl = _int_arg(ttl_minutes, "ttl_minutes", DEFAULT_CLAIM_TTL_MINUTES, MIN_CLAIM_TTL_MINUTES, MAX_CLAIM_TTL_MINUTES)
    ts = _ts(now)
    url = _url_arg(url)
    with store.transaction(conn):
        role = store.get_role(conn, url)
        if role is None:
            raise ToolError("not_found", "no role with that url in the store")
        if role.get("closed_at") or role["status"] == "closed":
            raise ToolError("role_closed", "the role is closed (no longer listed by the employer)")
        if role["status"] in ("applied", "skipped"):
            raise ToolError("role_finished", f"the role is already {role['status']}")
        holder = role.get("claimed_by")
        lease = _lease_seconds(conn, url)
        if holder and holder != agent and role.get("claimed_at") and role["claimed_at"] >= _shift(ts, seconds=-lease):
            raise ToolError(
                "already_claimed",
                "another agent holds an active claim on this role",
                {"claim": _claim_info(conn, url, holder, role["claimed_at"], ts)},
            )
        if holder == agent and role["status"] == "awaiting_approval":
            # a renewal by the holder must not silently undo an approval request
            store.heartbeat_claim(conn, url, agent, ts)
        elif not store.claim_role(conn, url, agent, ts, ttl_seconds=lease if holder else ttl):
            raise ToolError("already_claimed", "the role could not be claimed")
        store.set_claim_ttl(conn, url, agent, ttl)
        store.delete_kv(conn, approval.lease_key(url))  # legacy location of the lease length
    return _claim_payload(conn, url, ts)


@_tool
def release_role(conn, url: Any, agent_id: Any, *, now: Any = None) -> dict:
    """Release a claim; only the holder can.  Any outstanding approval code
    for the role is revoked and the role goes back to ``digested``."""
    agent = _agent(agent_id)
    ts = _ts(now)
    with store.transaction(conn):
        role = _existing_role(conn, url)
        if not role.get("claimed_by"):
            raise ToolError("not_claimed", "the role has no claim to release")
        if role["claimed_by"] != agent:
            raise ToolError("not_owner", "the claim is held by another agent")
        if not store.release_role(conn, role["url"], agent=agent):
            raise ToolError("not_owner", "the claim could not be released")
        approval.revoke(conn, role["url"])
        approval.kv_delete(conn, approval.lease_key(role["url"]))
        approval.kv_delete(conn, approval.request_key(role["url"]))
    return {"url": role["url"], "released": True, "status": store.get_role(conn, role["url"])["status"], "at": ts}


@_tool
def heartbeat_claim(conn, url: Any, agent_id: Any, *, now: Any = None) -> dict:
    """Refresh the lease; fails with ``lease_lost`` if you no longer hold it."""
    agent = _agent(agent_id)
    ts = _ts(now)
    role = _existing_role(conn, url)
    if role.get("claimed_by") != agent or not store.heartbeat_claim(conn, role["url"], agent, ts):
        raise ToolError("lease_lost", "you do not hold a claim on this role")
    return _claim_payload(conn, role["url"], ts)


@_tool
def request_approval(conn, url: Any, agent_id: Any, note: Any = "", *, now: Any = None) -> dict:
    """Set ``awaiting_approval`` for a role you hold and leave a note for the
    human.  Refreshes the lease.  The response never contains a code."""
    agent = _agent(agent_id)
    if note is not None and not isinstance(note, str):
        raise ToolError("invalid_argument", "note must be a string")
    ts = _ts(now)
    with store.transaction(conn):
        role = _existing_role(conn, url)
        if role.get("claimed_by") != agent:
            raise ToolError("not_owner", "claim the role first; only the holder can request approval")
        if role["status"] not in ("claimed", "awaiting_approval"):
            raise ToolError("invalid_state", f"cannot request approval for a role in status {role['status']}")
        store.set_status(conn, role["url"], "awaiting_approval")
        store.heartbeat_claim(conn, role["url"], agent, ts)
        req = {"agent": agent, "note": _clean(note, MAX_NOTE_CHARS), "requested_at": ts}
        store.set_kv(conn, approval.request_key(role["url"]), json.dumps(req, sort_keys=True), ts)
    out = _claim_payload(conn, role["url"], ts)
    out["next_step"] = (
        "A human must review this role and run `python -m direct approve <url>`; they will give you a "
        "one-time code (valid 15 minutes) to pass to record_outcome. Keep calling heartbeat_claim while you wait."
    )
    return out


# --------------------------------------------------------------------------- #
# Outcomes
# --------------------------------------------------------------------------- #

_OUTCOME_STATUSES = ("applied", "skipped")


@_tool
def record_outcome(
    conn, url: Any, status: Any, approval_code: Any = None, agent_id: Any = None, *, now: Any = None
) -> dict:
    """Record ``applied`` (needs the human's one-time code) or ``skipped``
    (needs ``agent_id`` of the claim holder).  Both are final."""
    ts = _ts(now)
    if status not in _OUTCOME_STATUSES:
        raise ToolError("invalid_argument", f"status must be one of {list(_OUTCOME_STATUSES)}")
    agent = _agent(agent_id) if agent_id is not None else None
    url = _url_arg(url)
    with store.transaction(conn):
        role = store.get_role(conn, url)
        if role is None:
            raise ToolError("not_found", "no role with that url in the store")
        if role["status"] in ("applied", "skipped"):
            raise ToolError("role_finished", f"the role is already {role['status']}")
        holder = role.get("claimed_by")
        if status == "skipped":
            if agent is None or holder != agent:
                raise ToolError("not_owner", "skipping requires agent_id of the agent that holds the claim")
        else:
            if approval_code in (None, ""):
                raise ToolError(
                    "approval_required",
                    "status 'applied' needs the one-time approval code a human mints with `python -m direct approve <url>`",
                )
            if agent is not None and holder and holder != agent:
                raise ToolError("not_owner", "the claim is held by another agent")
            reason = approval.verify_and_consume(conn, url, approval_code, ts)
            if reason == "locked":
                raise ToolError(
                    "approval_locked",
                    "too many invalid codes for this role; a human must mint a new code with `python -m direct approve <url>`",
                )
            if reason:
                # one answer for wrong / expired / reused / other-role codes; the failed
                # attempt is committed (counted) because we return instead of raising
                return _Result(fail("approval_invalid", "the approval code is not valid for this role"))
        store.set_status(conn, url, status)
        store.release_role(conn, url, status=status)  # clears the claim; terminal status is kept
        approval.kv_delete(conn, approval.lease_key(url))
        approval.kv_delete(conn, approval.request_key(url))
        approval.revoke(conn, url)
    return {"url": url, "status": status, "recorded_at": ts}


# --------------------------------------------------------------------------- #
# Coverage
# --------------------------------------------------------------------------- #

_NEUTRAL = ("ok", "empty", "restricted", "unsupported")


@_tool
def coverage_report(conn, *, now: Any = None) -> dict:
    """Compact summary of the latest sweep (no per-target dump)."""
    _ts(now)
    data: dict = {
        "roles": {
            "open": conn.execute("SELECT COUNT(*) AS n FROM roles WHERE closed_at IS NULL").fetchone()["n"],
            "by_verdict": store.count_roles(conn, "verdict"),
            "by_status": store.count_roles(conn, "status"),
        },
        "last_run": None,
    }
    runs = store.latest_runs(conn, 2)
    if not runs:
        return data
    cur, prev = runs[0], (runs[1] if len(runs) > 1 else None)
    cov = cur["coverage"] or {}
    targets = cov.get("targets", [])
    problems = [t for t in targets if t.get("status") not in _NEUTRAL]
    alarms: list[dict] = []
    try:
        from direct.pipeline import diff_coverage

        alarms = diff_coverage(prev["coverage"] if prev else None, cov)
    except Exception:  # noqa: BLE001 - alarms are a bonus; the report must still work
        log.warning("direct mcp coverage_report: diff_coverage unavailable", exc_info=True)
    data["last_run"] = {
        "id": cur["id"],
        "started_at": cur["started_at"],
        "finished_at": cur.get("finished_at"),
        "mode": cur.get("mode"),
        "pass_count": cur["pass_count"],
        "summary": cov.get("summary", {}),
        "flags": cov.get("flags", {}),
        "stages_run": cov.get("stages_run", []),
        "error_count": len(cov.get("errors", [])),
        "problems": [
            {
                "company": t.get("company"),
                "ats": t.get("ats"),
                "status": t.get("status"),
                "http_status": t.get("http_status"),
                "count": t.get("count"),
                "previous_count": t.get("previous_count"),
                "detail": _clean(t.get("detail"), 160),
            }
            for t in problems[:MAX_PROBLEM_TARGETS]
        ],
        "problems_total": len(problems),
        "problems_truncated": len(problems) > MAX_PROBLEM_TARGETS,
        "alarms": [{**a, "detail": _clean(a.get("detail"), 160)} for a in alarms[:MAX_ALARMS]],
        "alarms_total": len(alarms),
        "alarms_truncated": len(alarms) > MAX_ALARMS,
    }
    return data


# --------------------------------------------------------------------------- #
# Toolbox: binds DB + clock; fresh connection per call
# --------------------------------------------------------------------------- #


class Toolbox:
    """The tool surface as methods without ``conn``.

    ``db_path=None`` follows ``$DIRECT_DB_PATH`` / the default DB.  Each call
    opens (and closes) its own connection, so many threads may share one
    Toolbox.  Pass ``conn`` instead to reuse a single connection (tests with
    ``:memory:``; then calls must not be concurrent).  ``clock`` is a
    zero-argument callable returning a datetime or ISO string.
    """

    def __init__(self, db_path: Any = None, *, conn: Optional[sqlite3.Connection] = None,
                 clock: Optional[Callable[[], Any]] = None, read_only: bool = False):
        self._db_path = db_path
        self._conn = conn
        self._clock = clock or store.now_iso
        #: strict read-only mode: write tools answer ``read_only`` and the database is never created
        self._read_only = bool(read_only)

    def _open(self, reading: bool) -> sqlite3.Connection:
        """Read tools get a SQLite-level read-only connection; write tools a normal one."""
        if self._conn is not None:
            return self._conn
        target = store.resolve_db_path(self._db_path)
        if not reading or target == ":memory:":
            return store.open_db(self._db_path)
        if self._read_only or os.path.exists(target):
            return store.open_db_readonly(self._db_path)
        return store.open_db(self._db_path)  # first run: create the empty database once

    def _call(self, fn: Callable, *args, **kwargs) -> dict:
        reading = fn.__name__ in READ_TOOL_NAMES
        if self._read_only and not reading:
            return fail("read_only", "this server runs read-only; it cannot change claims, approvals or outcomes")
        try:
            conn = self._open(reading)
        except (sqlite3.Error, OSError, ValueError) as exc:
            log.warning("direct mcp: cannot open the database (%s)", type(exc).__name__)
            return fail("storage_error", f"cannot open the database ({type(exc).__name__})")
        try:
            return fn(conn, *args, now=self._clock(), **kwargs)
        finally:
            if self._conn is None:
                conn.close()

    def list_new_pass(self, limit=DEFAULT_LIMIT, since=None, min_score=None, include_claimed=True, offset=0, sort="score"):
        return self._call(list_new_pass, limit, since, min_score, include_claimed, offset, sort)

    def search_roles(self, query=None, verdict=None, company=None, limit=DEFAULT_LIMIT, offset=0, include_closed=False):
        return self._call(search_roles, query, verdict, company, limit, offset, include_closed)

    def get_role(self, url):
        return self._call(get_role, url)

    def claim_role(self, url, agent_id, ttl_minutes=DEFAULT_CLAIM_TTL_MINUTES):
        return self._call(claim_role, url, agent_id, ttl_minutes)

    def release_role(self, url, agent_id):
        return self._call(release_role, url, agent_id)

    def heartbeat_claim(self, url, agent_id):
        return self._call(heartbeat_claim, url, agent_id)

    def request_approval(self, url, agent_id, note=""):
        return self._call(request_approval, url, agent_id, note)

    def coverage_report(self):
        return self._call(coverage_report)

    def record_outcome(self, url, status, approval_code=None, agent_id=None):
        return self._call(record_outcome, url, status, approval_code, agent_id)


def public_tool_names() -> Iterable[str]:
    """Names of the agent-callable tools (what server.py registers)."""
    return TOOL_NAMES
