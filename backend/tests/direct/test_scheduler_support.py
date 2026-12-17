"""Shared helpers for the scheduler tests (stream 05).  Synthetic data only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from direct import store
from direct.models import NormalizedRole
from direct.scheduler.delivery import DISCORD_LIMIT, TELEGRAM_LIMIT, Sender

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)


def hours_ago(h: float, now: datetime = NOW) -> datetime:
    return now - timedelta(hours=h)


def add_role(conn, n: int, *, verdict: str = "PASS", status: str = "new", score: Optional[float] = 0.8,
             company: str = "ExampleCo", first_seen: Optional[datetime] = None, reasons: Any = None,
             comp: Optional[tuple[int, int]] = None, claimed_by: Optional[str] = None,
             title: Optional[str] = None, location: str = "Remote") -> str:
    url = f"https://jobs.example.test/{company.replace(' ', '-').lower()}/{n}"
    role = NormalizedRole(
        url=url, company=company, title=title or f"Senior Data Engineer {n}", location=location,
        ats="examplehub", description=f"Synthetic posting {n}.",
        comp_min=comp[0] if comp else None, comp_max=comp[1] if comp else None,
    )
    extra: dict[str, Any] = dict(verdict=verdict, score=score, status=status)
    extra["reasons"] = reasons if reasons is not None else [
        {"stage": "semantic", "rule": "above_pass", "detail": "SECRET-FREE synthetic detail"}]
    if claimed_by:
        extra["claimed_by"] = claimed_by
    store.upsert_role(conn, role, first_seen or hours_ago(5), **extra)
    return url


def cov_target(company: str, status: str = "ok", count: int = 10, ats: str = "examplehub", detail: str = "") -> dict:
    return {"company": company, "ats": ats, "status": status, "count": count, "detail": detail,
            "http_status": 200 if status == "ok" else None}


def add_run(conn, started: datetime, targets: list[dict], *, flags: Optional[dict] = None,
            errors: Optional[list] = None, mode: str = "full") -> int:
    counts: dict[str, int] = {}
    for t in targets:
        counts[t["status"]] = counts.get(t["status"], 0) + 1
    cov = {
        "schema_version": 1, "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": mode,
        "targets": targets,
        "flags": {"candidate_is_example": False, "degraded": [], **(flags or {})},
        "request_counts": {}, "stages_run": [], "errors": errors or [],
        "summary": {"targets": len(targets), "status_counts": counts, "roles_seen": 0, "new_roles": 0,
                    "new_pass": 0, "verdict_counts": {}, "duration_ms": 1},
    }
    return store.record_run(conn, started, cov, 0, {}, mode=mode)


class FakeChannel:
    """A fake sender recording what it was asked to send; ``script`` decides each call's outcome."""

    def __init__(self, name: str = "discord", limit: Optional[int] = None, script: Optional[list] = None,
                 default: Any = True):
        self.name = name
        self.limit = limit or (DISCORD_LIMIT if name == "discord" else TELEGRAM_LIMIT)
        self.script = list(script or [])
        self.default = default
        self.messages: list[str] = []

    def __call__(self, text: str) -> bool:
        self.messages.append(text)
        outcome = self.script.pop(0) if self.script else self.default
        if isinstance(outcome, BaseException):
            raise outcome
        return bool(outcome)

    @property
    def sender(self) -> Sender:
        return Sender(self.name, self.limit, self)


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def statuses(conn) -> dict[str, str]:
    return {r["url"]: r["status"] for r in conn.execute("SELECT url, status FROM roles")}
