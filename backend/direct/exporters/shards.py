"""Paginated, public-safe role pages for the static dashboard.

``frontend/public/direct-roles/page-N.json`` (1-based, 100 roles per page,
PASS/MAYBE only, newest ``first_seen_at`` first) lets the GitHub Pages
dashboard list every direct role without the 500-row cap of ``api-data.json``.

PRIVACY (R5): the output is deployed publicly.  A shard role carries employer
data (title, location, url, disclosed comp), our own timestamps, the verdict /
score, and reasons reduced to ``{stage, rule, snippet?}``:

* ``stage`` / ``rule`` are codes,
* ``snippet`` is the employer-text *evidence* quote, clipped to 80 characters,
  and is omitted for reasons flagged ``private`` (derived from the candidate
  profile) or containing any caller-supplied privacy term,
* reasons of stage ``dedupe`` and any reason flagged ``private`` are dropped
  entirely, and roles with status ``skipped`` (already handled / duplicate
  copies) are not exported at all,
* the free-text ``detail`` of a reason is never exported (it can describe
  candidate facts),
* no role of a private company (core/private.py) is exported.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from core import private
from direct.exporters._db import clip, has_table, loads, safe_url

log = logging.getLogger(__name__)

SHARD_SCHEMA_VERSION = 1
DEFAULT_PER_PAGE = 100
DEFAULT_VERDICTS = ("PASS", "MAYBE")
MAX_PAGE_BYTES = 200 * 1024
SNIPPET_CHARS = 80
MAX_REASONS = 6

_PAGE_RE = re.compile(r"^page-(\d+)\.json$")

PUBLIC_COLUMNS = (
    "url", "company", "title", "location", "ats", "posted_at", "first_seen_at",
    "last_seen_at", "comp_min", "comp_max", "verdict", "score", "status", "reasons",
)


def _now_iso(now: Any = None) -> str:
    if isinstance(now, str):
        return now
    dt = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def privacy_terms_from_candidate() -> list[str]:
    """Candidate skill terms that must never appear in a public snippet.

    Read from ``direct.config.load_candidate()`` (the gitignored profile);
    returns ``[]`` when the profile cannot be loaded.  Terms are used only to
    *drop* snippets, never exported.
    """
    try:
        from direct.config import load_candidate

        skills = load_candidate().skills
        terms = [*skills.never_claim, *skills.hard_gaps, *skills.claimed, *skills.in_progress]
    except Exception as exc:  # noqa: BLE001 - exporting must not depend on the profile loading
        log.warning("candidate profile unavailable (%s); snippets are not term-scrubbed", type(exc).__name__)
        return []
    return [t for t in terms if isinstance(t, str) and len(t.strip()) >= 3]


def public_reasons(reasons: Any, privacy_terms: Sequence[str] = ()) -> list[dict]:
    """Reduce stored reasons to codes plus short employer-text snippets."""
    if not isinstance(reasons, list):
        return []
    terms = [t.casefold() for t in privacy_terms if isinstance(t, str) and t.strip()]
    out: list[dict] = []
    for item in reasons:
        if not isinstance(item, Mapping):
            continue
        stage, rule = item.get("stage"), item.get("rule")
        if not isinstance(stage, str) or not isinstance(rule, str):
            continue
        if stage == "dedupe" or item.get("private"):
            continue  # application history / cross-source matches are never public (R5)
        entry = {"stage": clip(stage, 40), "rule": clip(rule, 60)}
        evidence = item.get("evidence")
        if isinstance(evidence, str) and evidence.strip() and not item.get("private"):
            snippet = clip(evidence, SNIPPET_CHARS)
            if not any(term in snippet.casefold() for term in terms):
                entry["snippet"] = snippet
        out.append(entry)
        if len(out) >= MAX_REASONS:
            break
    return out


def public_role(row: Union[sqlite3.Row, Mapping[str, Any]], privacy_terms: Sequence[str] = ()) -> dict:
    """The public projection of one ``roles`` row."""
    get = row.__getitem__ if isinstance(row, sqlite3.Row) else row.get
    score = get("score")
    return {
        "url": get("url"),
        "company": clip(get("company"), 120),
        "title": clip(get("title"), 200),
        "location": clip(get("location"), 120),
        "ats": get("ats") or "",
        "posted_at": get("posted_at"),
        "first_seen_at": get("first_seen_at"),
        "last_seen_at": get("last_seen_at"),
        "comp_min": get("comp_min"),
        "comp_max": get("comp_max"),
        "verdict": get("verdict"),
        "score": round(float(score), 3) if isinstance(score, (int, float)) else None,
        "status": get("status"),
        "reasons": public_reasons(
            loads(get("reasons"), []) if isinstance(get("reasons"), str) else get("reasons"), privacy_terms
        ),
    }


def query_roles(
    conn: sqlite3.Connection,
    verdicts: Sequence[str] = DEFAULT_VERDICTS,
    company: Optional[str] = None,
    limit: int = DEFAULT_PER_PAGE,
    offset: int = 0,
) -> tuple[list[sqlite3.Row], int]:
    """Open, not skipped/closed roles with one of ``verdicts``, newest first; plus the total count."""
    if not has_table(conn, "roles") or not verdicts:
        return [], 0
    private.register(conn)
    where = [f"verdict IN ({', '.join('?' for _ in verdicts)})", "closed_at IS NULL",
             "COALESCE(status, '') NOT IN ('closed', 'skipped')", "NOT private_company(company)"]
    args: list[Any] = list(verdicts)
    if company:
        where.append("company = ?")
        args.append(company)
    clause = " WHERE " + " AND ".join(where)
    cols = ", ".join(PUBLIC_COLUMNS)
    total = conn.execute(f"SELECT COUNT(*) FROM roles{clause}", args).fetchone()[0]
    rows = conn.execute(
        f"SELECT {cols} FROM roles{clause} ORDER BY first_seen_at DESC, url ASC LIMIT ? OFFSET ?",
        [*args, int(limit), int(offset)],
    ).fetchall()
    return rows, int(total)


def _dump(doc: Mapping[str, Any]) -> str:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _fit_page(doc: dict, max_bytes: int) -> str:
    """Serialize ``doc``; shed reason snippets, then reasons, to honour ``max_bytes``."""
    text = _dump(doc)
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    for role in doc["roles"]:
        for reason in role["reasons"]:
            reason.pop("snippet", None)
    text = _dump(doc)
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    for role in doc["roles"]:
        role["reasons"] = []
    text = _dump(doc)
    if len(text.encode("utf-8")) > max_bytes:
        raise ValueError(f"role page {doc.get('page')} exceeds {max_bytes} bytes even without reasons")
    return text


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_role_shards(
    conn: sqlite3.Connection,
    out_dir: Union[str, os.PathLike],
    *,
    per_page: int = DEFAULT_PER_PAGE,
    verdicts: Sequence[str] = DEFAULT_VERDICTS,
    now: Any = None,
    privacy_terms: Sequence[str] = (),
    max_page_bytes: int = MAX_PAGE_BYTES,
    mode: Optional[str] = None,
) -> dict:
    """Write ``page-N.json`` files and an ``index.json``; returns the index doc.

    Pages left over from an earlier, larger export are removed.  Only files
    named ``page-<n>.json`` inside ``out_dir`` are ever deleted.

    ``mode`` (see :mod:`direct.safe.guard`): ``public`` writes the
    metadata-only allow-list of :mod:`direct.exporters.public` (no verdict,
    score, reason or snippet; every open role).  ``private`` (verdicts and
    reasons) raises :class:`~direct.safe.guard.PublicationError` for a public
    path.  Left unset, a public destination such as ``frontend/public`` selects
    ``public`` and any other destination keeps the historical private content.
    """
    if per_page < 1:
        raise ValueError("per_page must be >= 1")
    out = Path(out_dir)
    from direct.safe import guard

    resolved = guard.resolve_mode(mode, out)
    if resolved == guard.MODE_PUBLIC:
        from direct.exporters.public import write_public_shards

        return write_public_shards(conn, out, per_page=per_page, now=now)
    guard.assert_may_write(out, resolved)
    out.mkdir(parents=True, exist_ok=True)
    generated = _now_iso(now)
    rows, total = query_roles(conn, verdicts, limit=10**9)
    roles = [public_role(r, privacy_terms) for r in rows]
    pages = (total + per_page - 1) // per_page
    for n in range(1, pages + 1):
        chunk = roles[(n - 1) * per_page : n * per_page]
        doc = {
            "schema_version": SHARD_SCHEMA_VERSION,
            "page": n,
            "pages": pages,
            "per_page": per_page,
            "total": total,
            "generated_at": generated,
            "roles": chunk,
        }
        _atomic_write(out / f"page-{n}.json", _fit_page(doc, max_page_bytes))
    for stale in out.iterdir():
        m = _PAGE_RE.match(stale.name)
        if m and int(m.group(1)) > pages:
            stale.unlink()
    by_verdict: dict[str, int] = {}
    for r in roles:
        by_verdict[r["verdict"]] = by_verdict.get(r["verdict"], 0) + 1
    index = {
        "schema_version": SHARD_SCHEMA_VERSION,
        "generated_at": generated,
        "per_page": per_page,
        "pages": pages,
        "total": total,
        "verdicts": list(verdicts),
        "by_verdict": by_verdict,
        "sort": "first_seen_at desc",
    }
    _atomic_write(out / "index.json", _dump(index))
    return index
