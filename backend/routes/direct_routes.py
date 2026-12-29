"""Direct Sourcing read-only endpoints.

    GET /api/direct/coverage   coverage document (targets, alarms, funnel, ...)
    GET /api/direct/roles      PASS/MAYBE roles, newest first_seen_at first

Public, unauthenticated, GET-only, mirroring /api/data. Both read
``direct.db`` (``$DIRECT_DB_PATH`` or ``backend/direct/direct.db``) through a
read-only connection, so a request can never create or modify it. When the
database is absent (the normal state on Render, where it is gitignored) both
endpoints answer 404 with a JSON hint; the rest of the server is unaffected.

The ``direct`` package is imported lazily inside the handlers so the server
boots even if it (or an optional dependency) is missing.

Privacy (R5): responses contain employer data, our timestamps, verdicts and
reason codes only; see ``direct.exporters.shards``. A role's status (which
includes "applied") is never sent.
"""
import logging
import threading
import time

from flask import Blueprint, jsonify, request

log = logging.getLogger("jobscout.direct")

direct_bp = Blueprint("direct", __name__)

MAX_LIMIT = 200
DEFAULT_LIMIT = 50
_CACHE_TTL = 10.0
_cache = {}          # path -> (signature, expires_at, document)
_cache_lock = threading.Lock()

_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Cache-Control": "public, max-age=60",
}
_HINT = (
    "No direct-sourcing database found. Run `cd backend && python -m direct sweep` "
    "(see backend/direct/CONTRACT.md); the static dashboard falls back to "
    "direct-coverage.json from `python -m direct export-coverage`."
)


def _not_found(what):
    body = {"error": f"direct {what} unavailable", "hint": _HINT}
    return jsonify(body), 404, {"Access-Control-Allow-Origin": "*"}


_terms_cache = {"expires": 0.0, "terms": []}


def _privacy_terms(loader):
    """Candidate-derived snippet scrub terms, re-read at most once a minute."""
    now = time.monotonic()
    with _cache_lock:
        if _terms_cache["expires"] > now:
            return _terms_cache["terms"]
    terms = loader()
    with _cache_lock:
        _terms_cache.update(expires=now + 60.0, terms=terms)
    return terms


def _clamp_int(raw, default, lo, hi):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, value))


def _signature(path):
    parts = []
    for suffix in ("", "-wal"):
        try:
            st = path.with_name(path.name + suffix).stat()
            parts.append((st.st_mtime_ns, st.st_size))
        except OSError:
            parts.append(None)
    return tuple(parts)


@direct_bp.route("/api/direct/coverage")
def direct_coverage():
    try:
        from direct.exporters._db import open_readonly, resolve_db_path
        from direct.exporters.coverage import build_coverage
    except Exception:  # pragma: no cover - package missing/broken
        log.exception("direct package unavailable")
        return _not_found("coverage")

    path = resolve_db_path()
    key = str(path)
    sig = _signature(path)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] == sig and hit[1] > now:
            return jsonify(hit[2]), 200, _HEADERS
    conn = open_readonly(path)
    if conn is None:
        return _not_found("coverage")
    try:
        doc = build_coverage(conn)
    except Exception:
        log.exception("direct coverage build failed")
        return jsonify({"error": "direct coverage could not be read", "hint": _HINT}), 500, {
            "Access-Control-Allow-Origin": "*"}
    finally:
        conn.close()
    with _cache_lock:
        _cache[key] = (sig, now + _CACHE_TTL, doc)
    return jsonify(doc), 200, _HEADERS


@direct_bp.route("/api/direct/roles")
def direct_roles():
    try:
        from direct.exporters._db import open_readonly, resolve_db_path
        from direct.exporters.shards import DEFAULT_VERDICTS, privacy_terms_from_candidate, public_role, query_roles
        from direct.models import VERDICTS
    except Exception:  # pragma: no cover - package missing/broken
        log.exception("direct package unavailable")
        return _not_found("roles")

    raw_verdict = (request.args.get("verdict") or "").strip()
    if raw_verdict:
        verdicts = [v.strip().upper() for v in raw_verdict.split(",") if v.strip()]
        bad = [v for v in verdicts if v not in VERDICTS]
        if bad:
            return jsonify({"error": f"unknown verdict {bad[0][:20]!r}; expected one of {sorted(VERDICTS)}"}), 400, {
                "Access-Control-Allow-Origin": "*"}
    else:
        verdicts = list(DEFAULT_VERDICTS)
    company = (request.args.get("company") or "").strip()[:120] or None
    limit = _clamp_int(request.args.get("limit"), DEFAULT_LIMIT, 1, MAX_LIMIT)
    offset = _clamp_int(request.args.get("offset"), 0, 0, 10**9)

    conn = open_readonly(resolve_db_path())
    if conn is None:
        return _not_found("roles")
    try:
        rows, total = query_roles(conn, verdicts, company=company, limit=limit, offset=offset)
        terms = _privacy_terms(privacy_terms_from_candidate)
        roles = [public_role(r, terms) for r in rows]
        # A role's status says what the owner did with it (claimed, awaiting
        # approval, applied). This route needs no token, so it is left out.
        for role in roles:
            role.pop("status", None)
    except Exception:
        log.exception("direct roles query failed")
        return jsonify({"error": "direct roles could not be read", "hint": _HINT}), 500, {
            "Access-Control-Allow-Origin": "*"}
    finally:
        conn.close()
    return jsonify({
        "roles": roles,
        "total": total,
        "limit": limit,
        "offset": offset,
        "verdict": verdicts,
        "company": company,
    }), 200, _HEADERS
