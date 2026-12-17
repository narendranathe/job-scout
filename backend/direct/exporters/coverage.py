"""Coverage document for the dashboard: make silent gaps visible.

``build_coverage(conn, now=...)`` turns ``direct.db`` into one stable,
versioned JSON document (``schema_version``), well under 200 KB:

``targets``     latest known coverage per target (company, ats, status,
                http_status, count, previous_count, delta, last_ok_at,
                tenant_used, detail) - "latest known" because a fast sweep only
                visits tier 0/1, so a target may last have been seen a few
                runs ago (``in_latest_run`` says which)
``alarms``      structured problems, critical first (see below)
``health``      ``green`` / ``amber`` / ``red`` plus the reasons
``funnel``      how many roles survive each stage of the latest run
``freshness``   histogram of open roles by hours since OUR ``first_seen_at``
``posted_lag``  separate summary of ``first_seen_at - posted_at``
``flags``       ``candidate_is_example`` and ``degraded`` components
``not_covered`` targets nobody is collecting from (unsupported / restricted /
                blocked / robots-disallowed / never swept), so a gap is shown
                as a gap and never as an empty list of roles

Funnel arithmetic (all from the latest run's ``summary`` and ``cut_counts``)::

    collected        = summary.roles_seen
    dedupe cuts      = cut_counts["dedupe.DUP_APPLIED"] + ["dedupe.DUP_SOURCE"]
                       ("dedupe.restored" is a restore, not a duplicate)
    after_dedupe     = collected - dedupe cuts
    knockout cuts    = verdict_counts.KNOCKOUT (as-is; the dedupe stage hides a
                       duplicate with status "skipped" and leaves its verdict)
    after_knockouts  = after_dedupe - knockout cuts
    scored           = min(verdict_counts PASS + MAYBE + LOW, after_knockouts)
    unscored         = after_knockouts - scored (degraded model, or no verdict)
    PASS / MAYBE     = verdict_counts
    reranked         = cut_counts["rerank.RERANK_FIT"]

The document holds no candidate facts (R5): only employer/target data, counts
and verdict totals.
"""

from __future__ import annotations

import bisect
import json
import math
import os
import sqlite3
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union

from direct.exporters._db import clip, has_table, loads, open_readonly, safe_url
from direct.models import COVERAGE_NEUTRAL_STATUSES, COVERAGE_OK_STATUSES, COVERAGE_STATUSES
from direct.pipeline import diff_coverage

COVERAGE_EXPORT_SCHEMA_VERSION = 1
MAX_DOCUMENT_BYTES = 200 * 1024
DEFAULT_HISTORY_RUNS = 100
DEFAULT_STALE_HOURS = 36.0

#: Freshness bucket lower edges in hours since first_seen_at; the last bucket
#: is open-ended.  Buckets are half-open: [lo, hi).
FRESHNESS_EDGES = (0, 1, 6, 24, 72, 168, 720)
FRESHNESS_LABELS = ("<1h", "1-6h", "6-24h", "1-3d", "3-7d", "7-30d", ">30d")
#: Posted-lag buckets (hours of first_seen_at - posted_at); first is negative.
LAG_EDGES = (0, 1, 6, 24, 72)
LAG_LABELS = ("before first seen", "<1h", "1-6h", "6-24h", "1-3d", ">3d")

#: Statuses reported in ``not_covered`` (a rate limit is transient: an alarm, not a gap).
NOT_COVERED_STATUSES = ("unsupported", "restricted", "blocked", "robots_disallowed")
#: Derived from the vocabulary, as the scheduler does, so a new status such as
#: ``partial`` cannot be left out of the dashboard's failing count by accident.
_FAILING_STATUSES = COVERAGE_STATUSES - COVERAGE_OK_STATUSES - COVERAGE_NEUTRAL_STATUSES
_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


# --------------------------------------------------------------------------- #
# Time helpers
# --------------------------------------------------------------------------- #


def _as_dt(now: Any = None) -> datetime:
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if isinstance(now, str):
        parsed = _parse_ts(now)
        if parsed is not None:
            return parsed
    return datetime.now(timezone.utc)


def _parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hours(delta_seconds: float) -> float:
    return delta_seconds / 3600.0


def _r1(value: float) -> float:
    return round(value, 1)


# --------------------------------------------------------------------------- #
# Runs and targets
# --------------------------------------------------------------------------- #


def _load_runs(conn: sqlite3.Connection, limit: int) -> list[dict]:
    if not has_table(conn, "runs"):
        return []
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(runs)")}
    mode = "mode" if "mode" in cols else "NULL AS mode"
    fin = "finished_at" if "finished_at" in cols else "NULL AS finished_at"
    rows = conn.execute(
        f"SELECT id, started_at, coverage, pass_count, cut_counts, {fin}, {mode} "
        "FROM runs ORDER BY id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    out = []
    for row in rows:
        out.append(
            {
                "id": row["id"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "mode": row["mode"],
                "pass_count": row["pass_count"] or 0,
                "coverage": loads(row["coverage"], {}) or {},
                "cut_counts": loads(row["cut_counts"], {}) or {},
            }
        )
    return out


def _int_or_none(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _target_rows(runs: list[dict], config_targets: Mapping[str, Any]) -> list[dict]:
    """Latest known entry per company across the scanned runs (newest first)."""
    latest: dict[str, tuple[dict, dict]] = {}
    previous: dict[str, dict] = {}
    last_ok: dict[str, str] = {}
    for run in runs:
        for entry in run["coverage"].get("targets", []) or []:
            company = entry.get("company")
            if not isinstance(company, str):
                continue
            if company not in latest:
                latest[company] = (entry, run)
            elif company not in previous:
                previous[company] = entry
            if company not in last_ok and entry.get("status") in COVERAGE_OK_STATUSES:
                last_ok[company] = run["started_at"]
    newest_id = runs[0]["id"] if runs else None
    rows = []
    for company, (entry, run) in latest.items():
        status = entry.get("status") or "error"
        count = _int_or_none(entry.get("count")) or 0
        prev_count = _int_or_none(entry.get("previous_count"))
        if prev_count is None and company in previous:
            prev_count = _int_or_none(previous[company].get("count"))
        delta = count - prev_count if status in COVERAGE_OK_STATUSES and prev_count is not None else None
        cfg = config_targets.get(company)
        rows.append(
            {
                "company": company,
                "ats": entry.get("ats") or "",
                "status": status,
                "http_status": _int_or_none(entry.get("http_status")),
                "count": count,
                "previous_count": prev_count,
                "delta": delta,
                "last_ok_at": last_ok.get(company),
                "tenant_used": entry.get("tenant_used") or None,
                "detail": clip(entry.get("detail"), 160),
                "observed_at": run["started_at"],
                "in_latest_run": run["id"] == newest_id,
                "tier": getattr(cfg, "tier", None) if cfg is not None else None,
                "careers_url": safe_url(getattr(cfg, "careers_url", None)) if cfg is not None else None,
            }
        )
    rows.sort(key=lambda r: (r["company"].casefold(), r["ats"]))
    return rows


# --------------------------------------------------------------------------- #
# Alarms and health
# --------------------------------------------------------------------------- #


def _alarm(kind: str, severity: str, company: Optional[str], ats: str, status: str, detail: str,
           count: Optional[int] = None, previous_count: Optional[int] = None) -> dict:
    return {
        "key": f"{kind}:{company}" if company else kind,
        "kind": kind,
        "severity": severity,
        "company": company,
        "ats": ats,
        "status": status,
        "count": count,
        "previous_count": previous_count,
        "detail": clip(detail, 200),
    }


def _alarms(runs: list[dict], rows: list[dict], now: datetime, stale_hours: float) -> list[dict]:
    if not runs:
        return [_alarm("no_runs", "critical", None, "", "", "no sweep has ever been recorded in direct.db")]
    alarms: list[dict] = []
    latest = runs[0]
    started = _parse_ts(latest["finished_at"]) or _parse_ts(latest["started_at"])
    if started is not None and _hours((now - started).total_seconds()) > stale_hours:
        age = _hours((now - started).total_seconds())
        alarms.append(_alarm("stale_run", "critical", None, "", "",
                             f"last sweep finished {age:.0f}h ago (limit {stale_hours:g}h)"))
    prev_cov = runs[1]["coverage"] if len(runs) > 1 else None
    seen_new_failure = set()
    for c in diff_coverage(prev_cov, latest["coverage"]):
        kind = c["kind"]
        severity = "critical" if kind in ("new_failure", "tenant_migrated") else "warning"
        if kind == "new_failure":
            seen_new_failure.add(c["company"])
        alarms.append(_alarm(kind, severity, c["company"], c.get("ats") or "", c.get("status") or "",
                             c.get("detail") or "", c.get("count"), c.get("previous_count")))
    have = {a["key"] for a in alarms}
    for row in rows:  # level-triggered: a failure stays visible until it clears
        status = row["status"]
        if status not in _FAILING_STATUSES:
            continue
        kind = {"tenant_migrated": "tenant_migrated", "not_found": "token_404"}.get(status, "failing")
        if kind == "failing" and row["company"] in seen_new_failure:
            continue
        key = f"{kind}:{row['company']}"
        if key in have:
            continue
        severity = "critical" if kind == "tenant_migrated" else "warning"
        alarms.append(_alarm(kind, severity, row["company"], row["ats"], status, row["detail"],
                             row["count"], row["previous_count"]))
        have.add(key)
    alarms.sort(key=lambda a: (_SEVERITY_ORDER.get(a["severity"], 9), a["kind"], a["company"] or ""))
    return alarms


def _health(alarms: list[dict], flags: dict, targets: list[dict]) -> dict:
    reasons: list[str] = []
    level = "green"
    crit = sum(1 for a in alarms if a["severity"] == "critical")
    warn = sum(1 for a in alarms if a["severity"] == "warning")
    if crit:
        level = "red"
        reasons.append(f"{crit} critical alarm{'s' if crit != 1 else ''}")
    if warn:
        level = level if level == "red" else "amber"
        reasons.append(f"{warn} warning{'s' if warn != 1 else ''}")
    if flags.get("degraded"):
        level = level if level == "red" else "amber"
        reasons.append(f"{len(flags['degraded'])} degraded component{'s' if len(flags['degraded']) != 1 else ''}")
    if flags.get("candidate_is_example"):
        level = level if level == "red" else "amber"
        reasons.append("run used the placeholder example profile")
    if not targets and level == "green":
        level = "amber"
        reasons.append("no targets recorded yet")
    if level == "green":
        reasons.append("all collectors healthy")
    return {"level": level, "reasons": reasons, "critical": crit, "warning": warn}


# --------------------------------------------------------------------------- #
# Funnel
# --------------------------------------------------------------------------- #


DEDUPE_DUP_KEYS = ("dedupe.DUP_APPLIED", "dedupe.DUP_SOURCE")


def _funnel(run: Optional[dict]) -> Optional[dict]:
    if run is None:
        return None
    cov, cuts = run["coverage"], run["cut_counts"]
    summary = cov.get("summary", {}) or {}
    verdicts = summary.get("verdict_counts", {}) or {}
    v = lambda name: max(int(verdicts.get(name, 0) or 0), 0)  # noqa: E731
    collected = summary.get("roles_seen")
    if not isinstance(collected, int):
        collected = sum(_int_or_none(t.get("count")) or 0 for t in cov.get("targets", []) or [])
    dedupe = min(sum(int(cuts.get(k, 0) or 0) for k in DEDUPE_DUP_KEYS), collected)
    after_dedupe = collected - dedupe
    knockout_only = min(v("KNOCKOUT"), after_dedupe)
    after_knockouts = after_dedupe - knockout_only
    scored = min(v("PASS") + v("MAYBE") + v("LOW"), after_knockouts)
    return {
        "run_id": run["id"],
        "mode": run["mode"],
        "collected": collected,
        "after_dedupe": after_dedupe,
        "after_knockouts": after_knockouts,
        "scored": scored,
        "unscored": max(after_knockouts - scored, 0),
        "PASS": v("PASS"),
        "MAYBE": v("MAYBE"),
        "reranked": int(cuts.get("rerank.RERANK_FIT", 0) or 0),
        "cuts": {"dedupe": dedupe, "knockouts": knockout_only,
                 "collect_dropped": int(cuts.get("collect.duplicate_url", 0) or 0)
                 + int(cuts.get("collect.invalid_role", 0) or 0)},
    }


# --------------------------------------------------------------------------- #
# Freshness (first_seen_at based) and posted_at lag
# --------------------------------------------------------------------------- #


def _freshness(conn: sqlite3.Connection, now: datetime) -> dict:
    n = len(FRESHNESS_EDGES)
    rows_all, rows_pass, rows_maybe = [0] * n, [0] * n, [0] * n
    total = 0
    if has_table(conn, "roles"):
        for row in conn.execute("SELECT first_seen_at, verdict FROM roles WHERE closed_at IS NULL"):
            seen = _parse_ts(row["first_seen_at"])
            if seen is None:
                continue
            hours = _hours((now - seen).total_seconds())
            idx = 0 if hours < 0 else bisect.bisect_right(FRESHNESS_EDGES, hours) - 1
            rows_all[idx] += 1
            total += 1
            if row["verdict"] == "PASS":
                rows_pass[idx] += 1
            elif row["verdict"] == "MAYBE":
                rows_maybe[idx] += 1
    buckets = []
    for i, label in enumerate(FRESHNESS_LABELS):
        hi = FRESHNESS_EDGES[i + 1] if i + 1 < n else None
        buckets.append({"label": label, "min_hours": FRESHNESS_EDGES[i], "max_hours": hi,
                        "all": rows_all[i], "PASS": rows_pass[i], "MAYBE": rows_maybe[i]})
    return {"basis": "first_seen_at", "scope": "open roles", "total": total, "buckets": buckets}


def _percentile(sorted_values: list[float], pct: float) -> float:
    rank = max(math.ceil(pct / 100.0 * len(sorted_values)), 1)
    return sorted_values[rank - 1]


def _posted_lag(conn: sqlite3.Connection) -> dict:
    lags: list[float] = []
    missing = 0
    if has_table(conn, "roles"):
        for row in conn.execute("SELECT first_seen_at, posted_at FROM roles WHERE closed_at IS NULL"):
            seen, posted = _parse_ts(row["first_seen_at"]), _parse_ts(row["posted_at"])
            if seen is None:
                continue
            if posted is None:
                missing += 1
                continue
            lags.append(_hours((seen - posted).total_seconds()))
    counts = [0] * len(LAG_LABELS)
    for lag in lags:
        counts[0 if lag < 0 else bisect.bisect_right(LAG_EDGES, lag)] += 1
    buckets = []
    for i, label in enumerate(LAG_LABELS):
        lo = None if i == 0 else LAG_EDGES[i - 1]
        hi = LAG_EDGES[0] if i == 0 else (LAG_EDGES[i] if i < len(LAG_EDGES) else None)
        buckets.append({"label": label, "min_hours": lo, "max_hours": hi, "count": counts[i]})
    ordered = sorted(lags)
    return {
        "basis": "first_seen_at - posted_at",
        "scope": "open roles",
        "n": len(lags),
        "missing_posted_at": missing,
        "negative": counts[0],
        "median_hours": _r1(statistics.median(ordered)) if ordered else None,
        "p90_hours": _r1(_percentile(ordered, 90)) if ordered else None,
        "max_hours": _r1(ordered[-1]) if ordered else None,
        "buckets": buckets,
        "note": "the first sweep of a target backfills existing postings, so their lag is the posting's age, "
                "not collection delay",
    }


# --------------------------------------------------------------------------- #
# Not covered
# --------------------------------------------------------------------------- #

_REASONS = {
    "unsupported": "no collector for this ATS (nothing is fetched; a headless browser is out of scope)",
    "restricted": "access policy forbids automated collection",
    "blocked": "the host refused automated access (401/403/challenge); not worked around",
    "robots_disallowed": "robots.txt disallows this path",
    "never_swept": "configured but never swept",
}


def _not_covered(rows: list[dict], config_targets: Mapping[str, Any]) -> list[dict]:
    out = []
    seen = set()
    for row in rows:
        seen.add(row["company"])
        if row["status"] in NOT_COVERED_STATUSES:
            out.append({
                "company": row["company"], "ats": row["ats"], "status": row["status"],
                "reason": _REASONS[row["status"]], "detail": row["detail"],
                "careers_url": row["careers_url"], "observed_at": row["observed_at"],
            })
    for company, cfg in config_targets.items():
        if company in seen:
            continue
        out.append({
            "company": company, "ats": getattr(cfg, "ats", ""), "status": "never_swept",
            "reason": _REASONS["never_swept"], "detail": "",
            "careers_url": safe_url(getattr(cfg, "careers_url", None)), "observed_at": None,
        })
    out.sort(key=lambda r: (r["status"], r["company"].casefold()))
    return out


# --------------------------------------------------------------------------- #
# Document assembly and size guard
# --------------------------------------------------------------------------- #


def _latest_run_info(run: dict, now: datetime) -> dict:
    cov = run["coverage"]
    summary = cov.get("summary", {}) or {}
    finished = _parse_ts(run["finished_at"]) or _parse_ts(run["started_at"])
    errors = cov.get("errors", []) or []
    by_kind: dict[str, int] = {}
    for err in errors:
        kind = str(err.get("kind", "unknown")) if isinstance(err, Mapping) else "unknown"
        by_kind[kind] = by_kind.get(kind, 0) + 1
    return {
        "id": run["id"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "mode": run["mode"],
        "age_hours": _r1(_hours((now - finished).total_seconds())) if finished else None,
        "pass_count": run["pass_count"],
        "stages_run": list(cov.get("stages_run", []) or [])[:20],
        "targets": summary.get("targets", len(cov.get("targets", []) or [])),
        "status_counts": summary.get("status_counts", {}),
        "roles_seen": summary.get("roles_seen"),
        "new_roles": summary.get("new_roles"),
        "new_pass": summary.get("new_pass"),
        "duration_ms": summary.get("duration_ms"),
        "requests": sum(v for v in (cov.get("request_counts", {}) or {}).values() if isinstance(v, int)),
        "errors": {"count": len(errors), "by_kind": by_kind},
    }


def _role_counts(conn: sqlite3.Connection) -> dict:
    if not has_table(conn, "roles"):
        return {"total": 0, "open": 0, "by_verdict": {}}
    total = conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0]
    by_verdict = {r["verdict"]: r["n"] for r in conn.execute(
        "SELECT verdict, COUNT(*) AS n FROM roles WHERE closed_at IS NULL GROUP BY verdict")}
    return {"total": total, "open": sum(by_verdict.values()), "by_verdict": by_verdict}


def _size(doc: Mapping[str, Any]) -> int:
    return len(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def enforce_size(doc: dict, max_bytes: int = MAX_DOCUMENT_BYTES) -> dict:
    """Shrink ``doc`` in place until it fits; never drops alarms or gaps first.

    Order: shorten free-text details, drop details, drop healthy table rows
    (counted in ``targets_omitted``), drop remaining non-problem rows.
    """
    if _size(doc) <= max_bytes:
        return doc
    for limit in (80, 0):
        for coll in (doc["targets"], doc["not_covered"], doc["alarms"]):
            for item in coll:
                item["detail"] = clip(item.get("detail"), limit)
        doc["truncated"] = True
        if _size(doc) <= max_bytes:
            return doc
    healthy = [t for t in doc["targets"] if t["status"] in COVERAGE_OK_STATUSES]
    keep = [t for t in doc["targets"] if t["status"] not in COVERAGE_OK_STATUSES]
    # drop healthy rows from the quietest end (smallest counts) until it fits
    healthy.sort(key=lambda t: (-t["count"], t["company"].casefold()))
    omitted = 0
    while healthy and _size({**doc, "targets": keep + healthy, "targets_omitted": omitted}) > max_bytes:
        healthy.pop()
        omitted += 1
    doc["targets"] = sorted(keep + healthy, key=lambda t: (t["company"].casefold(), t["ats"]))
    doc["targets_omitted"] = omitted
    while _size(doc) > max_bytes and doc["not_covered"]:
        doc["not_covered"].pop()
        doc["not_covered_omitted"] = doc.get("not_covered_omitted", 0) + 1
    return doc


def build_coverage(
    conn: sqlite3.Connection,
    now: Any = None,
    *,
    targets: Optional[Iterable[Any]] = None,
    history_runs: int = DEFAULT_HISTORY_RUNS,
    stale_hours: float = DEFAULT_STALE_HOURS,
    max_bytes: int = MAX_DOCUMENT_BYTES,
) -> dict:
    """Build the coverage document from an open (ideally read-only) connection.

    ``targets`` is the configured target list (``direct.config.load_targets()``);
    it supplies tiers and careers links and lets never-swept targets show up
    in ``not_covered``.  Omit it for a DB-only view.
    """
    now_dt = _as_dt(now)
    config_targets = {t.company: t for t in (targets or [])}
    runs = _load_runs(conn, max(int(history_runs), 2))
    latest = runs[0] if runs else None
    rows = _target_rows(runs, config_targets)
    cov_flags = (latest["coverage"].get("flags", {}) if latest else {}) or {}
    flags = {
        "candidate_is_example": bool(cov_flags.get("candidate_is_example")),
        "degraded": [clip(d, 160) for d in (cov_flags.get("degraded") or [])][:20],
    }
    alarms = _alarms(runs, rows, now_dt, stale_hours)
    doc = {
        "schema_version": COVERAGE_EXPORT_SCHEMA_VERSION,
        "generated_at": _iso(now_dt),
        "latest_run": _latest_run_info(latest, now_dt) if latest else None,
        "health": _health(alarms, flags, rows),
        "alarms": alarms,
        "targets": rows,
        "funnel": _funnel(latest),
        "freshness": _freshness(conn, now_dt),
        "posted_lag": _posted_lag(conn),
        "flags": flags,
        "not_covered": _not_covered(rows, config_targets),
        "roles": _role_counts(conn),
    }
    return enforce_size(doc, max_bytes)


def dump_json(doc: Mapping[str, Any]) -> str:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def write_coverage(doc: Mapping[str, Any], path: Union[str, os.PathLike], *, mode: Optional[str] = None) -> Path:
    """Write ``doc`` atomically; refuses a document over the size limit.

    ``mode`` as in :func:`direct.exporters.shards.write_role_shards` (PRD #159): a
    public destination gets the allow-listed projection (no funnel, verdict totals
    or flags); a ``private`` write to a public path raises ``PublicationError``.
    """
    from direct.safe import guard

    resolved = guard.resolve_mode(mode, path)
    if resolved == guard.MODE_PUBLIC:
        from direct.exporters.public import write_public_coverage

        return write_public_coverage(doc, path, max_bytes=MAX_DOCUMENT_BYTES)
    guard.assert_may_write(path, resolved)
    text = dump_json(doc)
    if len(text.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"coverage document exceeds {MAX_DOCUMENT_BYTES} bytes")
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, out)
    return out


def coverage_from_path(db_path: Union[str, os.PathLike, None] = None, **kwargs: Any) -> Optional[dict]:
    """Open the DB read-only and build coverage; ``None`` when there is no DB file."""
    conn = open_readonly(db_path)
    if conn is None:
        return None
    try:
        return build_coverage(conn, **kwargs)
    finally:
        conn.close()
