"""Shared helpers for the stream-07 (dashboard coverage) tests.  Contains no tests."""

from datetime import datetime, timedelta, timezone

from direct import store
from direct.models import NormalizedRole

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
RUN1 = "2026-12-15T06:00:00Z"
RUN2 = "2026-12-16T06:00:00Z"


def ts(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def entry(company, ats, status="ok", count=0, previous_count=None, http_status=200, detail="", tenant_used=None):
    return {
        "company": company, "ats": ats, "status": status, "http_status": http_status,
        "count": count, "previous_count": previous_count, "tenant_used": tenant_used, "detail": detail,
        "duration_ms": 5, "requests": 1,
    }


def coverage(targets, *, roles_seen=0, verdicts=None, flags=None, errors=None, mode="full", started=RUN2):
    status_counts = {}
    for t in targets:
        status_counts[t["status"]] = status_counts.get(t["status"], 0) + 1
    return {
        "schema_version": 1, "started_at": started, "mode": mode, "targets": targets,
        "flags": flags or {"candidate_is_example": False, "degraded": []},
        "request_counts": {"api.example.test": 7}, "stages_run": ["knockouts_title", "semantic"],
        "errors": errors or [],
        "summary": {"targets": len(targets), "status_counts": status_counts, "roles_seen": roles_seen,
                    "new_roles": 3, "new_pass": 1, "verdict_counts": verdicts or {}, "duration_ms": 900},
    }


def add_role(conn, url, *, first_seen_hours_ago=1.0, verdict="UNSCORED", company="Acme", title="Senior Data Engineer",
             posted_hours_before_seen=None, score=None, reasons=None, closed=False, status=None):
    seen = ts(first_seen_hours_ago)
    posted = None
    if posted_hours_before_seen is not None:
        posted = (datetime.strptime(seen, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                  - timedelta(hours=posted_hours_before_seen)).strftime("%Y-%m-%dT%H:%M:%SZ")
    role = NormalizedRole(url=url, company=company, title=title, location="Remote", ats="examplehub",
                          description="Synthetic posting.", posted_at=posted)
    store.upsert_role(conn, role, seen)
    if verdict != "UNSCORED":
        store.set_verdict(conn, url, verdict, score=score, reasons=reasons or [])
    if status:
        store.set_status(conn, url, status)
    if closed:
        conn.execute("UPDATE roles SET closed_at = ?, status = 'closed' WHERE url = ?", (ts(0.5), url))


def seed_runs(conn):
    """Two runs that exercise every status, delta, alarm kind and funnel cut."""
    run1 = coverage([
        entry("Acme", "greenhouse", count=10),
        entry("Beta", "workday", count=40),
        entry("Gamma", "ashby", count=8),
        entry("Delta", "lever", count=5),
        entry("Epsilon", "playwright", status="unsupported", http_status=None),
        entry("Zeta", "workday", count=20),
        entry("Iota", "greenhouse", count=3),
    ], roles_seen=80, verdicts={"PASS": 4, "KNOCKOUT": 20, "LOW": 40, "MAYBE": 6, "UNSCORED": 10}, started=RUN1)
    store.record_run(conn, RUN1, run1, 4, {"rerank.RERANK_FIT": 9}, finished_at=RUN1, mode="full")
    run2 = coverage([
        entry("Acme", "greenhouse", count=12, previous_count=10),
        entry("Beta", "workday", status="rate_limited", http_status=429, count=0, previous_count=40, detail="Retry-After 60"),
        entry("Gamma", "ashby", count=2, previous_count=8),
        entry("Delta", "lever", status="not_found", http_status=404, previous_count=5, detail="dead board token"),
        entry("Epsilon", "playwright", status="unsupported", http_status=None, detail="needs a headless browser"),
        entry("Zeta", "workday", status="tenant_migrated", http_status=422, previous_count=20, tenant_used="wd1"),
        entry("Theta", "greenhouse", status="blocked", http_status=403),
        entry("Kappa", "greenhouse", status="restricted", http_status=None),
    ], roles_seen=100,
        verdicts={"PASS": 5, "MAYBE": 10, "LOW": 40, "KNOCKOUT": 30, "UNSCORED": 15},
        flags={"candidate_is_example": True, "degraded": ["semantic: embedder missing"]},
        errors=[{"kind": "collector", "company": "Zeta", "error": "InvalidResult"}])
    store.record_run(conn, RUN2, run2, 5,
                     {"dedupe.DUP_APPLIED": 3, "dedupe.DUP_SOURCE": 5, "dedupe.restored": 4, "rerank.RERANK_FIT": 12, "collect.duplicate_url": 2},
                     finished_at=RUN2, mode="full")
