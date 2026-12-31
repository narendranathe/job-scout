"""Public export mode: metadata only, built from explicit ALLOW-LISTS.

Everything that is derived from the candidate profile (verdict, score, reasons,
claim or approval state, applied or skipped status, compensation fit) is private.
So is the *selection* of roles by those things: which roles pass says what the
candidate is looking for.  The public document therefore lists **every open
role** (``closed_at IS NULL``) regardless of verdict or status, and each role
carries exactly these fields and nothing else:

``title``  ``company``  ``location``  ``url``  ``ats``  ``remote``
``first_seen_bucket`` (a coarse age bucket, never a timestamp)

No posting description, snippet or evidence text is ever read (the SQL selects
the allow-listed columns only), consistent with the v4 stance (#133) that
employer posting text is not published.

The same allow-list approach applies to the coverage document: a field that is
not named below is dropped, so a column added to ``build_coverage`` tomorrow is
private by default.  Every writer validates its document against the allow-lists
immediately before writing (:class:`~direct.safe.guard.PublicationError`).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from core import private
from direct.exporters._db import clip, has_table, safe_url
from direct.safe.guard import MODE_PUBLIC, PublicationError, assert_may_write

PUBLIC_SCHEMA_VERSION = 2
DEFAULT_PER_PAGE = 100
MAX_PAGE_BYTES = 200 * 1024

#: the ONLY per-role fields of a public page
PUBLIC_ROLE_FIELDS = ("title", "company", "location", "url", "ats", "remote", "first_seen_bucket")
PUBLIC_PAGE_FIELDS = ("schema_version", "mode", "page", "pages", "per_page", "total", "generated_at", "roles")
PUBLIC_INDEX_FIELDS = ("schema_version", "mode", "generated_at", "per_page", "pages", "total", "sort")

#: columns the public query may read (``first_seen_at`` only feeds the bucket)
_SELECT_COLUMNS = ("url", "company", "title", "location", "ats", "first_seen_at")

#: age buckets by hours since OUR ``first_seen_at`` (upper bound exclusive)
AGE_BUCKETS = ((24, "<1d"), (72, "1-3d"), (168, "3-7d"), (720, "7-30d"))
AGE_BUCKET_OLDEST = ">30d"
AGE_BUCKET_LABELS = tuple(label for _, label in AGE_BUCKETS) + (AGE_BUCKET_OLDEST,)

_PAGE_RE = re.compile(r"^page-(\d+)\.json$")

# coverage allow-lists ------------------------------------------------------- #

COVERAGE_TOP_FIELDS = ("schema_version", "mode", "generated_at", "latest_run", "health", "alarms", "targets",
                       "not_covered", "freshness", "posted_lag", "truncated", "targets_omitted",
                       "not_covered_omitted")
COVERAGE_RUN_FIELDS = ("id", "started_at", "finished_at", "mode", "age_hours", "targets", "status_counts",
                       "roles_seen", "new_roles", "duration_ms", "requests", "errors")
COVERAGE_HEALTH_FIELDS = ("level", "reasons", "critical", "warning")
COVERAGE_ALARM_FIELDS = ("key", "kind", "severity", "company", "ats", "status", "count", "previous_count",
                         "detail")
COVERAGE_TARGET_FIELDS = ("company", "ats", "status", "http_status", "count", "previous_count", "delta",
                          "last_ok_at", "tenant_used", "detail", "observed_at", "in_latest_run", "tier",
                          "careers_url")
COVERAGE_NOT_COVERED_FIELDS = ("company", "ats", "status", "reason", "detail", "careers_url", "observed_at")
COVERAGE_FRESHNESS_FIELDS = ("basis", "scope", "total", "buckets")
COVERAGE_FRESHNESS_BUCKET_FIELDS = ("label", "min_hours", "max_hours", "all")
COVERAGE_LAG_FIELDS = ("basis", "scope", "n", "missing_posted_at", "negative", "median_hours", "p90_hours",
                       "max_hours", "buckets", "note")


def _now(now: Any = None) -> datetime:
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if isinstance(now, str):
        return datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_bucket(first_seen_at: Any, now: Any = None) -> str:
    """Coarse age of a role since our first sighting (``<1d`` ... ``>30d``)."""
    try:
        seen = datetime.strptime(str(first_seen_at), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return AGE_BUCKET_OLDEST
    hours = (_now(now) - seen).total_seconds() / 3600.0
    for upper, label in AGE_BUCKETS:
        if hours < upper:
            return label
    return AGE_BUCKET_OLDEST


def is_remote(location: Any, title: Any = "") -> bool:
    return "remote" in f"{location or ''} {title or ''}".casefold()


def public_role(row: Union[sqlite3.Row, Mapping[str, Any]], now: Any = None) -> dict:
    """The public projection of one ``roles`` row: the allow-listed fields, nothing else."""
    get = row.__getitem__ if isinstance(row, sqlite3.Row) else row.get
    url = safe_url(get("url"))
    return {
        "title": clip(get("title"), 200),
        "company": clip(get("company"), 120),
        "location": clip(get("location"), 120),
        "url": url or "",
        "ats": str(get("ats") or ""),
        "remote": is_remote(get("location"), get("title")),
        "first_seen_bucket": age_bucket(get("first_seen_at"), now),
    }


def query_public_roles(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every open role, newest first sighting first; allow-listed columns only.

    Private companies (core/private.py) are left out.
    """
    if not has_table(conn, "roles"):
        return []
    private.register(conn)
    cols = ", ".join(_SELECT_COLUMNS)
    return conn.execute(
        f"SELECT {cols} FROM roles WHERE closed_at IS NULL AND NOT private_company(company) "
        "ORDER BY first_seen_at DESC, url ASC"
    ).fetchall()


# --------------------------------------------------------------------------- #
# Validation: the last line of defence before a write
# --------------------------------------------------------------------------- #


def _check_keys(obj: Any, allowed: tuple, what: str) -> None:
    if not isinstance(obj, Mapping):
        raise PublicationError(f"public {what} is not an object")
    extra = sorted(set(obj) - set(allowed))
    if extra:
        raise PublicationError(f"public {what} carries non-allow-listed field(s): {', '.join(extra)}")


def validate_public_shard(doc: Any) -> None:
    _check_keys(doc, PUBLIC_PAGE_FIELDS, "role page")
    roles = doc.get("roles")
    if not isinstance(roles, list):
        raise PublicationError("public role page has no roles list")
    for role in roles:
        _check_keys(role, PUBLIC_ROLE_FIELDS, "role")


def validate_public_index(doc: Any) -> None:
    _check_keys(doc, PUBLIC_INDEX_FIELDS, "role index")


def validate_public_coverage(doc: Any) -> None:
    _check_keys(doc, COVERAGE_TOP_FIELDS, "coverage document")
    if doc.get("latest_run") is not None:
        _check_keys(doc["latest_run"], COVERAGE_RUN_FIELDS, "coverage latest_run")
    if doc.get("health") is not None:
        _check_keys(doc["health"], COVERAGE_HEALTH_FIELDS, "coverage health")
    for key, allowed in (("alarms", COVERAGE_ALARM_FIELDS), ("targets", COVERAGE_TARGET_FIELDS),
                         ("not_covered", COVERAGE_NOT_COVERED_FIELDS)):
        for item in doc.get(key) or []:
            _check_keys(item, allowed, f"coverage {key} entry")
    fresh = doc.get("freshness")
    if fresh is not None:
        _check_keys(fresh, COVERAGE_FRESHNESS_FIELDS, "coverage freshness")
        for bucket in fresh.get("buckets") or []:
            _check_keys(bucket, COVERAGE_FRESHNESS_BUCKET_FIELDS, "coverage freshness bucket")
    if doc.get("posted_lag") is not None:
        _check_keys(doc["posted_lag"], COVERAGE_LAG_FIELDS, "coverage posted_lag")


# --------------------------------------------------------------------------- #
# Coverage projection
# --------------------------------------------------------------------------- #


def _pick(obj: Mapping[str, Any], allowed: tuple) -> dict:
    return {k: obj[k] for k in allowed if k in obj}


def public_coverage(doc: Mapping[str, Any]) -> dict:
    """Project a full coverage document onto the allow-list.

    Dropped on purpose: ``funnel`` and ``roles`` (verdict totals), ``flags``, the
    PASS / MAYBE columns of ``freshness``, ``pass_count`` / ``new_pass`` and the
    stage list of ``latest_run``.
    """
    out = _pick(doc, COVERAGE_TOP_FIELDS)
    out["mode"] = MODE_PUBLIC
    if isinstance(doc.get("latest_run"), Mapping):
        out["latest_run"] = _pick(doc["latest_run"], COVERAGE_RUN_FIELDS)
    if isinstance(doc.get("health"), Mapping):
        out["health"] = _pick(doc["health"], COVERAGE_HEALTH_FIELDS)
    for key, allowed in (("alarms", COVERAGE_ALARM_FIELDS), ("targets", COVERAGE_TARGET_FIELDS),
                         ("not_covered", COVERAGE_NOT_COVERED_FIELDS)):
        out[key] = [_pick(item, allowed) for item in doc.get(key) or [] if isinstance(item, Mapping)]
    fresh = doc.get("freshness")
    if isinstance(fresh, Mapping):
        out["freshness"] = {
            **_pick(fresh, COVERAGE_FRESHNESS_FIELDS),
            "buckets": [_pick(b, COVERAGE_FRESHNESS_BUCKET_FIELDS) for b in fresh.get("buckets") or []],
        }
    if isinstance(doc.get("posted_lag"), Mapping):
        out["posted_lag"] = _pick(doc["posted_lag"], COVERAGE_LAG_FIELDS)
    validate_public_coverage(out)
    return out


# --------------------------------------------------------------------------- #
# Writers
# --------------------------------------------------------------------------- #


def _dump(doc: Mapping[str, Any]) -> str:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_public_coverage(doc: Mapping[str, Any], path: Union[str, os.PathLike], *,
                          max_bytes: int = 200 * 1024) -> Path:
    """Write the allow-listed projection of ``doc`` (already projected documents pass unchanged)."""
    out = Path(path)
    projected = public_coverage(doc)
    assert_may_write(out, MODE_PUBLIC)
    text = _dump(projected)
    if len(text.encode("utf-8")) > max_bytes:
        raise ValueError(f"coverage document exceeds {max_bytes} bytes")
    out.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(out, text)
    return out


def write_public_shards(conn: sqlite3.Connection, out_dir: Union[str, os.PathLike], *,
                        per_page: int = DEFAULT_PER_PAGE, now: Any = None,
                        max_page_bytes: int = MAX_PAGE_BYTES) -> dict:
    """Write ``page-N.json`` + ``index.json`` with allow-listed role metadata; returns the index.

    Pages left over from an earlier, larger export are removed (only files named
    ``page-<n>.json`` inside ``out_dir`` are ever deleted).
    """
    if per_page < 1:
        raise ValueError("per_page must be >= 1")
    out = Path(out_dir)
    assert_may_write(out, MODE_PUBLIC)
    now_dt = _now(now)
    generated = _iso(now_dt)
    roles = [public_role(r, now_dt) for r in query_public_roles(conn)]
    total = len(roles)
    pages = (total + per_page - 1) // per_page
    out.mkdir(parents=True, exist_ok=True)
    for n in range(1, pages + 1):
        doc = {
            "schema_version": PUBLIC_SCHEMA_VERSION, "mode": MODE_PUBLIC, "page": n, "pages": pages,
            "per_page": per_page, "total": total, "generated_at": generated,
            "roles": roles[(n - 1) * per_page: n * per_page],
        }
        validate_public_shard(doc)
        text = _dump(doc)
        if len(text.encode("utf-8")) > max_page_bytes:
            raise ValueError(f"role page {n} exceeds {max_page_bytes} bytes")
        _atomic_write(out / f"page-{n}.json", text)
    for stale in out.iterdir():
        m = _PAGE_RE.match(stale.name)
        if m and int(m.group(1)) > pages:
            stale.unlink()
    index = {"schema_version": PUBLIC_SCHEMA_VERSION, "mode": MODE_PUBLIC, "generated_at": generated,
             "per_page": per_page, "pages": pages, "total": total, "sort": "first_seen_at desc"}
    validate_public_index(index)
    _atomic_write(out / "index.json", _dump(index))
    return index


def write_public_export(conn: sqlite3.Connection, doc: Mapping[str, Any], out_dir: Union[str, os.PathLike], *,
                        per_page: int = DEFAULT_PER_PAGE, now: Any = None, shards: bool = True) -> dict:
    """Coverage + shards into ``out_dir`` (public mode).  Returns ``{"coverage": Path, "index": dict|None}``."""
    out = Path(out_dir)
    cov = write_public_coverage(doc, out / "direct-coverage.json")
    index = write_public_shards(conn, out / "direct-roles", per_page=per_page, now=now) if shards else None
    return {"coverage": cov, "index": index}
