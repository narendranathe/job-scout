"""PRD #160 slice 1: the ``partial`` status and the empty-board rule.

Offline and deterministic: scripted collectors, injected clock, synthetic data.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from direct import store
from direct.collectors.base import CollectResult, Collector
from direct.models import COVERAGE_STATUSES, CoverageEntry, NormalizedRole, Target
from direct.pipeline import run_sweep
from direct import coverage_rules

FIXTURES = Path(__file__).parent / "fixtures" / "breadth"
T0 = datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)


def role(key: str, company: str = "Acme") -> NormalizedRole:
    return NormalizedRole(url=f"https://jobs.example.test/{company}/{key}", company=company,
                          title=f"Senior Data Engineer {key}", location="Remote", ats="fake",
                          description=f"synthetic {key}")


class Scripted(Collector):
    """Serves the next scripted (status, detail, role keys) for each call."""

    def __init__(self, script):
        self.ats, self.order, self.script, self.i = "fake", 0, list(script), 0

    def collect(self, target, client, ctx):
        status, detail, keys = self.script[min(self.i, len(self.script) - 1)]
        self.i += 1
        entry = CoverageEntry(target.company, target.ats, status, http_status=200, detail=detail)
        return CollectResult([role(k, target.company) for k in keys], entry)


def sweep(conn, collector, client, candidate, n, targets=None):
    targets = targets or [Target("Acme", "fake", tier=0)]
    return run_sweep(conn, targets, {"fake": [collector]}, [], client, candidate, T0 + timedelta(hours=n))


def closed_urls(conn):
    return sorted(r["url"] for r in store.list_roles(conn) if r["closed_at"])


# --------------------------------------------------------------------------- vocabulary


def test_partial_is_a_coverage_status_and_a_failure_not_ok_or_neutral():
    from direct.models import COVERAGE_NEUTRAL_STATUSES, COVERAGE_OK_STATUSES
    from direct.scheduler.alarms import FAILURE_STATUSES

    assert "partial" in COVERAGE_STATUSES
    assert "partial" not in COVERAGE_OK_STATUSES | COVERAGE_NEUTRAL_STATUSES
    assert "partial" in FAILURE_STATUSES


# --------------------------------------------------------------------------- refine_status


def entry(status, detail="", count=0):
    return CoverageEntry("Acme", "fake", status, detail=detail, count=count)


def test_refine_error_with_roles_becomes_partial_and_keeps_detail():
    e = entry("error", "pages=2; roles=3; cap_hit=max_pages=2")
    coverage_rules.refine_status(e, roles_found=3)
    assert e.status == "partial"
    assert "cap_hit=max_pages=2" in e.detail


def test_refine_error_without_roles_stays_error():
    e = entry("error", "cap_hit=max_roles=0")
    coverage_rules.refine_status(e, roles_found=0)
    assert e.status == "error"


@pytest.mark.parametrize("status", ["ok", "empty", "rate_limited", "blocked", "timeout", "tenant_migrated"])
def test_refine_leaves_other_statuses_alone(status):
    e = entry(status, "cap_hit=x")
    coverage_rules.refine_status(e, roles_found=5)
    assert e.status == status


def test_refine_is_idempotent_for_an_already_partial_entry():
    e = entry("partial", "truncated")
    coverage_rules.refine_status(e, roles_found=1)
    assert e.status == "partial"


# --------------------------------------------------------------------------- the status matrix


def _matrix():
    return json.loads((FIXTURES / "status_matrix.json").read_text("utf-8"))["rows"]


def test_matrix_has_a_fixture_row_for_every_coverage_status():
    covered = {row["expected_status"] for row in _matrix()}
    assert covered == set(COVERAGE_STATUSES), sorted(set(COVERAGE_STATUSES) ^ covered)


@pytest.mark.parametrize("row", _matrix(), ids=lambda r: f"{r['collector_status']}:{r['expected_status']}:{len(r['roles'])}roles")
def test_matrix_row_status_and_closing(row, tmp_db, fake_client, synthetic_candidate):
    # first an ok sweep stores roles A and B ...
    first = Scripted([("ok", "roles=2", ["A", "B"])])
    sweep(tmp_db, first, fake_client, synthetic_candidate, 0)
    assert closed_urls(tmp_db) == []
    # ... then two sweeps return the scripted outcome without B
    script = Scripted([(row["collector_status"], row["detail"], row["roles"])])
    res = None
    for n in (1, 2):
        res = sweep(tmp_db, script, fake_client, synthetic_candidate, n)
    status = res.coverage["targets"][0]["status"]
    assert status == row["expected_status"]
    assert status in COVERAGE_STATUSES
    closed = closed_urls(tmp_db)
    if row["closes"]:
        assert closed == ["https://jobs.example.test/Acme/B"]
    else:
        assert closed == [], f"{status} must never close roles"


def test_partial_listing_is_stored_but_never_closes_even_after_many_runs(tmp_db, fake_client, synthetic_candidate):
    sweep(tmp_db, Scripted([("ok", "", ["A", "B", "C"])]), fake_client, synthetic_candidate, 0)
    partial = Scripted([("error", "pages=1; roles=1; cap_hit=max_pages=1", ["A"])])
    for n in range(1, 6):
        res = sweep(tmp_db, partial, fake_client, synthetic_candidate, n)
        assert res.coverage["targets"][0]["status"] == "partial"
        assert res.coverage["targets"][0]["count"] == 1
    assert closed_urls(tmp_db) == []
    assert res.coverage["summary"]["status_counts"] == {"partial": 1}


# --------------------------------------------------------------------------- empty-board rule (alarm)


def _runs(statuses, *, company="Acme", start_count=10):
    """Runs newest-first as ``store.latest_runs`` returns them."""
    runs = []
    for i, s in enumerate(statuses):
        status, count = s if isinstance(s, tuple) else (s, start_count if s == "ok" else 0)
        runs.append({"id": len(statuses) - i, "mode": "full",
                     "coverage": {"targets": [{"company": company, "ats": "fake", "status": status, "count": count}]}})
    return runs


def test_three_consecutive_empty_runs_after_a_nonzero_count_raise_suspicious_empty():
    found = coverage_rules.suspicious_empty(_runs(["empty", "empty", "empty", "ok"]), min_runs=3)
    assert [f["company"] for f in found] == ["Acme"]
    assert found[0]["kind"] == "suspicious_empty"
    assert found[0]["empty_runs"] == 3 and found[0]["last_nonzero_count"] == 10


def test_two_empty_runs_is_not_yet_suspicious():
    assert coverage_rules.suspicious_empty(_runs(["empty", "empty", "ok"]), min_runs=3) == []


def test_a_board_that_never_had_roles_is_legitimately_empty():
    assert coverage_rules.suspicious_empty(_runs(["empty"] * 6), min_runs=3) == []


def test_an_ok_run_between_empties_resets_the_streak():
    assert coverage_rules.suspicious_empty(_runs(["empty", "empty", "ok", "empty", "empty", "ok"]), min_runs=3) == []


def test_failed_runs_do_not_break_or_extend_the_streak():
    runs = _runs(["empty", "error", "empty", "rate_limited", "empty", "ok"])
    assert [f["empty_runs"] for f in coverage_rules.suspicious_empty(runs, min_runs=3)] == [3]
    assert coverage_rules.suspicious_empty(_runs(["empty", "error", "empty", "ok"]), min_runs=3) == []


def test_runs_that_did_not_visit_the_target_are_skipped():
    runs = _runs(["empty", "empty", "empty", "ok"])
    runs.insert(1, {"id": 99, "mode": "fast", "coverage": {"targets": []}})
    assert len(coverage_rules.suspicious_empty(runs, min_runs=3)) == 1


def test_partial_counts_as_the_nonzero_baseline_but_zero_count_partial_does_not():
    assert len(coverage_rules.suspicious_empty(_runs(["empty"] * 3 + [("partial", 4)]), min_runs=3)) == 1
    assert coverage_rules.suspicious_empty(_runs(["empty"] * 3 + [("partial", 0)]), min_runs=3) == []


def test_previous_count_on_the_oldest_empty_entry_is_a_baseline_when_history_is_short():
    runs = _runs(["empty", "empty", "empty"])
    runs[-1]["coverage"]["targets"][0]["previous_count"] = 7
    found = coverage_rules.suspicious_empty(runs, min_runs=3)
    assert len(found) == 1 and found[0]["last_nonzero_count"] == 7


def test_empty_never_closes_roles_however_many_runs(tmp_db, fake_client, synthetic_candidate):
    sweep(tmp_db, Scripted([("ok", "", ["A", "B"])]), fake_client, synthetic_candidate, 0)
    empty = Scripted([("ok", "roles=0", [])])
    for n in range(1, 8):
        res = sweep(tmp_db, empty, fake_client, synthetic_candidate, n)
        assert res.coverage["targets"][0]["status"] == "empty"
    assert closed_urls(tmp_db) == []


# --------------------------------------------------------------------------- scheduler integration

from io import StringIO  # noqa: E402

from direct.scheduler import alarms  # noqa: E402
from tests.direct.test_scheduler_support import NOW, FakeChannel, Sleeps, add_run, cov_target, hours_ago  # noqa: E402


def _tick(conn, ch, at=NOW):
    return alarms.run_alarms(conn, at, [ch.sender], env={}, sleep=Sleeps(), out=StringIO())


def _history(conn, statuses, step=6):
    n = len(statuses)
    for i, s in enumerate(statuses):          # oldest first
        status, count = s if isinstance(s, tuple) else (s, 10 if s == "ok" else 0)
        add_run(conn, hours_ago((n - i) * step - 1), [cov_target("Acme", status, count=count)])


def test_suspicious_empty_alarm_opens_after_three_empty_runs_and_resolves_on_data(tmp_db):
    _history(tmp_db, ["ok", "empty", "empty"])
    assert "suspicious_empty:Acme" not in _tick(tmp_db, FakeChannel()).active
    add_run(tmp_db, hours_ago(0.5), [cov_target("Acme", "empty", count=0)])
    ch = FakeChannel()
    out = _tick(tmp_db, ch)
    a = out.active["suspicious_empty:Acme"]
    assert a.severity == "warning" and a.kind == "suspicious_empty"
    assert "3 consecutive empty runs" in a.title and "10" in a.title
    assert "roles stay open" in a.detail
    assert "3 consecutive empty runs" in "\n".join(ch.messages)
    # same condition next tick: no new notice (de-duplicated)
    ch2 = FakeChannel()
    _tick(tmp_db, ch2, NOW + timedelta(hours=1))
    assert ch2.messages == []
    # data returns -> alarm resolves
    add_run(tmp_db, NOW + timedelta(hours=1, minutes=30), [cov_target("Acme", "ok", count=8)])
    ch3 = FakeChannel()
    out3 = _tick(tmp_db, ch3, NOW + timedelta(hours=2))
    assert "suspicious_empty:Acme" not in out3.active
    assert any("RESOLVED" in m for m in ch3.messages)


def test_suspicious_empty_alarm_is_sustained_after_the_baseline_leaves_the_history_window(tmp_db):
    _history(tmp_db, ["ok"] + ["empty"] * 3)
    assert "suspicious_empty:Acme" in _tick(tmp_db, FakeChannel()).active
    for i in range(alarms.HISTORY_WINDOW + 2):            # push the ok run out of the window
        add_run(tmp_db, NOW + timedelta(minutes=i + 1), [cov_target("Acme", "empty", count=0)])
    out = _tick(tmp_db, FakeChannel(), NOW + timedelta(hours=1))
    assert "suspicious_empty:Acme" in out.active


def test_never_nonempty_board_raises_no_suspicious_empty_alarm(tmp_db):
    _history(tmp_db, ["empty"] * 5)
    assert "suspicious_empty:Acme" not in _tick(tmp_db, FakeChannel()).active


def test_partial_ok_to_partial_raises_new_failure_warning(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("Acme")])
    add_run(tmp_db, hours_ago(1), [cov_target("Acme", "partial", count=4)])
    out = _tick(tmp_db, FakeChannel())
    assert out.active["new_failure:Acme"].severity == "warning"


# --------------------------------------------------------------------------- dashboard export


def test_a_target_that_stays_partial_keeps_a_failing_alarm_in_the_dashboard_export(tmp_db):
    """A truncated listing used to be ``error``, which the dashboard counted as failing.

    It is now ``partial``.  If the exporter's failing set misses it, the level-triggered
    alarm and the health count go quiet after the first partial run.
    """
    from direct.exporters import coverage as cov
    from tests.direct.test_dashboard_support import NOW, RUN1, RUN2, coverage, entry

    run3 = "2026-12-16T09:00:00Z"
    store.record_run(tmp_db, RUN1, coverage([entry("Acme", "greenhouse", count=40)]), 0, {}, mode="full")
    for started in (RUN2, run3):
        store.record_run(
            tmp_db, started,
            coverage([entry("Acme", "greenhouse", "partial", count=12, detail="listing cut at page 3")],
                     started=started),
            0, {}, finished_at=started, mode="full",
        )

    doc = cov.build_coverage(tmp_db, NOW)

    row = {t["company"]: t for t in doc["targets"]}["Acme"]
    assert row["status"] == "partial"
    assert ("failing", "Acme") in {(a["kind"], a["company"]) for a in doc["alarms"]}
    assert doc["health"]["level"] != "green"


def test_the_exporter_failing_set_cannot_drift_from_the_scheduler_failure_set():
    from direct.exporters.coverage import _FAILING_STATUSES
    from direct.scheduler.alarms import FAILURE_STATUSES

    assert _FAILING_STATUSES == FAILURE_STATUSES
