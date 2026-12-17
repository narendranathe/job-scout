"""Shared helpers for the PRD #159 (safe real-profile mode) tests.  Contains no tests.

Every "candidate fact" here is an obviously fake sentinel string, so a leak is a
plain substring match.  The synthetic profile is ``fixtures/safe/candidate_sentinel.json``.
"""

from __future__ import annotations

import base64
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from direct import store
from direct.models import NormalizedRole

FIXTURES = Path(__file__).parent / "fixtures" / "safe"
CANDIDATE_FIXTURE = FIXTURES / "candidate_sentinel.json"

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)

#: strings that must never reach a public path or a plain artifact
PRIVATE_SENTINELS = (
    "SECRETSKILL123", "SECRETPROGRESS-888", "SECRETNEVER-999", "SECRETGAP-666", "SECRETVISA-555",
    "SECRETLANE-777", "424242", "313131",
    "SECRETREASON-DETAIL", "SECRETEVIDENCE-SNIPPET", "SECRETDESCRIPTION-TEXT", "SECRETCLAIMER-AGENT",
)
#: employer metadata that IS allowed to be public
PUBLIC_TITLE = "Senior Data Engineer"
PUBLIC_COMPANY = "Acme Synthetic"


def candidate_json_bytes() -> bytes:
    return CANDIDATE_FIXTURE.read_bytes()


def candidate_b64() -> str:
    return base64.b64encode(candidate_json_bytes()).decode("ascii")


def ts(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_private_db(conn) -> None:
    """Roles of every verdict, carrying sentinel private data in every private column."""
    specs = [
        ("https://jobs.example.test/pass", "PASS", 0.91, None, 2),
        ("https://jobs.example.test/maybe", "MAYBE", 0.55, None, 30),
        ("https://jobs.example.test/knockout", "KNOCKOUT", 0.0, None, 100),
        ("https://jobs.example.test/applied", "PASS", 0.8, "applied", 5),
        ("https://jobs.example.test/skipped", "LOW", 0.2, "skipped", 800),
    ]
    for i, (url, verdict, score, status, age) in enumerate(specs):
        role = NormalizedRole(
            url=url, company=PUBLIC_COMPANY, title=f"{PUBLIC_TITLE} {i}", location="Remote - Testland",
            ats="examplehub", description="SECRETDESCRIPTION-TEXT employer posting body " + "x" * 50,
            comp_min=424242, comp_max=500000,
        )
        store.upsert_role(conn, role, ts(age))
        store.set_verdict(
            conn, url, verdict, score=score,
            reasons=[{"stage": "knockouts", "rule": "R1", "detail": "SECRETREASON-DETAIL SECRETSKILL123",
                      "evidence": "SECRETEVIDENCE-SNIPPET SECRETGAP-666", "private": True}],
        )
        if status:
            store.set_status(conn, url, status)
    store.claim_role(conn, "https://jobs.example.test/pass", "SECRETCLAIMER-AGENT", ts(1))
    closed = NormalizedRole(url="https://jobs.example.test/closed", company=PUBLIC_COMPANY, title="Closed Role",
                            location="Nowhere", ats="examplehub", description="SECRETDESCRIPTION-TEXT")
    store.upsert_role(conn, closed, ts(50))
    conn.execute("UPDATE roles SET closed_at = ?, status = 'closed' WHERE url = ?",
                 (ts(1), "https://jobs.example.test/closed"))
    cov = {
        "schema_version": 1, "started_at": ts(3), "mode": "full",
        "targets": [{"company": PUBLIC_COMPANY, "ats": "examplehub", "status": "ok", "http_status": 200,
                     "count": 5, "previous_count": 5, "tenant_used": None, "detail": "", "duration_ms": 5,
                     "requests": 1}],
        "flags": {"candidate_is_example": False, "degraded": ["rerank: SECRETREASON-DETAIL"]},
        "request_counts": {"api.example.test": 3}, "stages_run": ["knockouts_title"], "errors": [],
        "summary": {"targets": 1, "status_counts": {"ok": 1}, "roles_seen": 5, "new_roles": 2, "new_pass": 2,
                    "verdict_counts": {"PASS": 2, "MAYBE": 1, "KNOCKOUT": 1, "LOW": 1}, "duration_ms": 900},
    }
    store.record_run(conn, ts(3), cov, 2, {"dedupe.DUP_APPLIED": 1}, finished_at=ts(3), mode="full")


def all_files(*roots) -> list:
    out = []
    for root in roots:
        root = Path(root)
        if root.is_dir():
            out.extend(p for p in sorted(root.rglob("*")) if p.is_file())
    return out


def leaked(files, sentinels=PRIVATE_SENTINELS) -> list:
    """``(file name, sentinel)`` for every sentinel found as raw bytes in ``files``."""
    hits = []
    for path in files:
        data = Path(path).read_bytes()
        for s in sentinels:
            if s.encode() in data:
                hits.append((Path(path).name, s))
    return hits


def set_public_layout(monkeypatch, tmp_path):
    """Point the guard at ``tmp_path/frontend/public`` and ``tmp_path/.direct-staging``."""
    public = tmp_path / "frontend" / "public"
    staging = tmp_path / ".direct-staging"
    public.mkdir(parents=True)
    staging.mkdir()
    monkeypatch.setenv("DIRECT_PUBLIC_DIRS", str(public))
    monkeypatch.setenv("DIRECT_STAGING_DIR", str(staging))
    return public, staging
