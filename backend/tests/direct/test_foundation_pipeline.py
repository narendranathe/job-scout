from datetime import datetime, timedelta, timezone

import pytest

from direct import store
from direct.collectors.base import CollectResult, Collector
from direct.http import BudgetExceeded
from direct.models import CoverageEntry, NormalizedRole, Target
from direct.pipeline import diff_coverage, run_sweep
from direct.stages.base import Stage

T0 = datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)


class FakeCollector(Collector):
    """Serves roles from a dict {company: list[NormalizedRole] | Exception | status-str}."""

    def __init__(self, ats, data, order=0):
        self.ats, self.order, self.data, self.calls = ats, order, data, []

    def collect(self, target, client, ctx):
        self.calls.append((target.company, ctx.previous_count, ctx.mode))
        item = self.data[target.company]
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            return CollectResult([], CoverageEntry(target.company, target.ats, item, detail="scripted"))
        return CollectResult(list(item), CoverageEntry(target.company, target.ats, "ok", http_status=200))


class TitleStage(Stage):
    name, order = "fake_title", 10

    def apply(self, ctx, roles):
        for pr in roles:
            if "intern" in pr.title.lower():
                pr.set_verdict("KNOCKOUT", 0.0, stage=self.name, rule="intern", detail="title")
                ctx.cut(self.name, "intern")
        return roles


class ScoreStage(Stage):
    name, order = "fake_score", 30

    def apply(self, ctx, roles):
        for pr in roles:
            if pr.knocked_out:
                continue
            pr.score = 0.9 if "senior" in pr.title.lower() else 0.4
            pr.verdict = "PASS" if pr.score >= 0.6 else "LOW"
            pr.add_reason(self.name, "threshold", f"{pr.score}")
        return roles


def role(n, title, company="Acme", ats="fake"):
    return NormalizedRole(url=f"https://jobs.example.test/{company}/{n}", company=company, title=title,
                          location="Remote", ats=ats, description=f"desc {n}")


@pytest.fixture
def targets():
    return [Target("Acme", "fake", tier=0, params={"slug": "acme"}),
            Target("Boom", "fake", tier=1), Target("Cold", "fake", tier=3)]


def sweep(conn, targets, collector, client, candidate, now=T0, stages=None, mode="full", **kw):
    st = [TitleStage(), ScoreStage()] if stages is None else stages
    return run_sweep(conn, targets, {"fake": [collector]}, st, client, candidate, now, mode, **kw)


def test_smoke_verdicts_persisted_counts_and_coverage_shape(tmp_db, fake_client, synthetic_candidate, targets):
    data = {
        "Acme": [role(1, "Senior Data Engineer"), role(2, "Data Engineer Intern"), role(3, "Junior Analyst")],
        "Boom": [role(4, "Senior ML Engineer", "Boom")],
        "Cold": "blocked",
    }
    res = sweep(tmp_db, targets, FakeCollector("fake", data), fake_client, synthetic_candidate)
    rows = {r["title"]: r for r in store.list_roles(tmp_db)}
    assert rows["Senior Data Engineer"]["verdict"] == "PASS" and rows["Senior Data Engineer"]["score"] == 0.9
    assert rows["Data Engineer Intern"]["verdict"] == "KNOCKOUT"
    assert rows["Data Engineer Intern"]["reasons"][0]["rule"] == "intern"
    assert rows["Junior Analyst"]["verdict"] == "LOW"
    assert res.pass_count == 2
    assert res.cut_counts == {"fake_title.intern": 1}
    cov = res.coverage
    assert cov["schema_version"] == 1
    assert cov["flags"] == {"candidate_is_example": False, "degraded": [], "run": {}}
    assert cov["stages_run"] == ["fake_title", "fake_score"]
    assert cov["errors"] == [] and isinstance(cov["request_counts"], dict)
    by = {t["company"]: t for t in cov["targets"]}
    assert by["Acme"]["status"] == "ok" and by["Acme"]["count"] == 3
    assert by["Cold"]["status"] == "blocked"
    assert set(by["Acme"]) == {"company", "ats", "status", "http_status", "count", "previous_count",
                               "tenant_used", "detail", "duration_ms", "requests"}
    assert cov["summary"]["new_pass"] == 2 and cov["summary"]["roles_seen"] == 4
    run = store.latest_runs(tmp_db, 1)[0]
    assert run["id"] == res.run_id and run["pass_count"] == 2 and run["cut_counts"] == {"fake_title.intern": 1}
    assert run["coverage"]["started_at"] == "2026-12-16T08:00:00Z"


def test_example_candidate_is_flagged_in_coverage(tmp_db, fake_client, targets):
    from direct.config import load_candidate

    res = sweep(tmp_db, targets[:1], FakeCollector("fake", {"Acme": []}), fake_client, load_candidate())
    assert res.coverage["flags"]["candidate_is_example"] is True
    assert res.coverage["targets"][0]["status"] == "empty"


def test_double_sweep_is_idempotent_and_first_seen_never_changes(tmp_db, fake_client, synthetic_candidate, targets):
    data = {"Acme": [role(1, "Senior Data Engineer"), role(2, "Data Engineer Intern")],
            "Boom": [role(4, "Senior ML Engineer", "Boom")], "Cold": []}
    col = FakeCollector("fake", data)
    sweep(tmp_db, targets, col, fake_client, synthetic_candidate, now=T0)
    first = {r["url"]: r for r in store.list_roles(tmp_db)}
    res2 = sweep(tmp_db, targets, col, fake_client, synthetic_candidate, now=T0 + timedelta(hours=6))
    second = {r["url"]: r for r in store.list_roles(tmp_db)}
    assert first.keys() == second.keys() and len(second) == 3
    for url, row in second.items():
        assert row["first_seen_at"] == first[url]["first_seen_at"] == "2026-12-16T08:00:00Z"
        assert row["last_seen_at"] == "2026-12-16T14:00:00Z"
        assert (row["verdict"], row["score"], row["reasons"]) == (first[url]["verdict"], first[url]["score"], first[url]["reasons"])
    assert res2.coverage["summary"]["new_roles"] == 0 and res2.coverage["summary"]["new_pass"] == 0
    assert res2.pass_count == 2
    prev = {t["company"]: t["previous_count"] for t in res2.coverage["targets"]}
    assert prev == {"Acme": 2, "Boom": 1, "Cold": 0}
    assert tmp_db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2


def test_collector_crash_is_isolated(tmp_db, fake_client, synthetic_candidate, targets):
    data = {"Acme": RuntimeError("kaboom"), "Boom": [role(4, "Senior ML Engineer", "Boom")], "Cold": ValueError("x")}
    res = sweep(tmp_db, targets, FakeCollector("fake", data), fake_client, synthetic_candidate)
    by = {t["company"]: t for t in res.coverage["targets"]}
    assert by["Acme"]["status"] == "error" and "RuntimeError" in by["Acme"]["detail"]
    assert by["Boom"]["status"] == "ok"
    kinds = {(e["company"], e["error"]) for e in res.coverage["errors"]}
    assert kinds == {("Acme", "RuntimeError"), ("Cold", "ValueError")}
    assert store.count_roles(tmp_db, "verdict") == {"PASS": 1}


def test_stage_crash_is_isolated_and_marked_degraded(tmp_db, fake_client, synthetic_candidate, targets):
    class Boom(Stage):
        name, order = "boom_stage", 20

        def apply(self, ctx, roles):
            raise RuntimeError("stage down")

    data = {"Acme": [role(1, "Senior Data Engineer")], "Boom": [], "Cold": []}
    res = sweep(tmp_db, targets, FakeCollector("fake", data), fake_client, synthetic_candidate,
                stages=[TitleStage(), Boom(), ScoreStage()])
    assert res.coverage["stages_run"] == ["fake_title", "boom_stage", "fake_score"]
    assert any(e["kind"] == "stage" and e["stage"] == "boom_stage" for e in res.coverage["errors"])
    assert any("boom_stage" in d for d in res.coverage["flags"]["degraded"])
    assert store.list_roles(tmp_db)[0]["verdict"] == "PASS"  # later stages still ran


def test_stage_returning_a_different_role_set_is_rejected(tmp_db, fake_client, synthetic_candidate, targets):
    class Dropper(Stage):
        name, order = "dropper", 20

        def apply(self, ctx, roles):
            return roles[:1]

    data = {"Acme": [role(1, "Senior A"), role(2, "Senior B")], "Boom": [], "Cold": []}
    res = sweep(tmp_db, targets, FakeCollector("fake", data), fake_client, synthetic_candidate,
                stages=[Dropper(), ScoreStage()])
    assert any(e.get("error") == "ContractViolation" for e in res.coverage["errors"])
    assert store.count_roles(tmp_db, "verdict") == {"PASS": 2}  # nothing silently dropped


def test_knockout_without_reason_gets_one(tmp_db, fake_client, synthetic_candidate, targets):
    class Silent(Stage):
        name, order = "silent", 10

        def apply(self, ctx, roles):
            for pr in roles:
                pr.verdict = "KNOCKOUT"
            return roles

    res = sweep(tmp_db, targets[:1], FakeCollector("fake", {"Acme": [role(1, "Senior A")]}), fake_client,
                synthetic_candidate, stages=[Silent()])
    row = store.list_roles(tmp_db)[0]
    assert row["verdict"] == "KNOCKOUT" and row["reasons"][0]["rule"] == "knockout_without_reason"
    assert res.cut_counts["pipeline.knockout_without_reason"] == 1


def test_degraded_stage_leaves_prior_verdict_untouched(tmp_db, fake_client, synthetic_candidate, targets):
    data = {"Acme": [role(1, "Senior A")], "Boom": [], "Cold": []}
    col = FakeCollector("fake", data)
    sweep(tmp_db, targets, col, fake_client, synthetic_candidate)

    class Degraded(Stage):
        name, order = "needs_model", 30

        def apply(self, ctx, roles):
            ctx.degrade("semantic", "embedder missing")
            return roles

    res = sweep(tmp_db, targets, col, fake_client, synthetic_candidate, now=T0 + timedelta(hours=1), stages=[Degraded()])
    assert res.coverage["flags"]["degraded"] == ["semantic: embedder missing"]
    assert store.list_roles(tmp_db)[0]["verdict"] == "PASS"


def test_closed_only_for_ok_collectors(tmp_db, fake_client, synthetic_candidate, targets):
    acme = [role(1, "Senior A"), role(2, "Senior B")]
    col = FakeCollector("fake", {"Acme": acme, "Boom": [], "Cold": []})
    sweep(tmp_db, targets, col, fake_client, synthetic_candidate, now=T0)
    # outage twice: must never close anything
    col.data["Acme"] = "error"
    for h in (1, 2, 3):
        sweep(tmp_db, targets, col, fake_client, synthetic_candidate, now=T0 + timedelta(hours=h))
    assert all(r["closed_at"] is None for r in store.list_roles(tmp_db))
    # role 2 genuinely disappears: closed after 2 consecutive ok runs
    col.data["Acme"] = [acme[0]]
    sweep(tmp_db, targets, col, fake_client, synthetic_candidate, now=T0 + timedelta(hours=4))
    assert store.get_role(tmp_db, acme[1].url)["closed_at"] is None
    res = sweep(tmp_db, targets, col, fake_client, synthetic_candidate, now=T0 + timedelta(hours=5))
    assert store.get_role(tmp_db, acme[1].url)["closed_at"] is not None
    assert res.cut_counts["pipeline.closed"] == 1


def test_empty_result_never_closes(tmp_db, fake_client, synthetic_candidate, targets):
    col = FakeCollector("fake", {"Acme": [role(1, "Senior A")], "Boom": [], "Cold": []})
    sweep(tmp_db, targets, col, fake_client, synthetic_candidate)
    col.data["Acme"] = []
    for h in (1, 2, 3):
        res = sweep(tmp_db, targets, col, fake_client, synthetic_candidate, now=T0 + timedelta(hours=h))
    assert res.coverage["targets"][0]["status"] == "empty"
    assert store.list_roles(tmp_db)[0]["closed_at"] is None


def test_restricted_disabled_and_unsupported_targets_make_no_collector_call(tmp_db, fake_client, synthetic_candidate):
    tg = [
        Target("Off", "fake", access={"enabled": False, "note": "owner request"}),
        Target("Tos", "fake", access={"tos": "restricted"}),
        Target("Forbidden", "fake", access={"tos": "disallowed"}),
        Target("NoCollector", "playwright"),
    ]
    col = FakeCollector("fake", {})
    res = sweep(tmp_db, tg, col, fake_client, synthetic_candidate)
    st = {t["company"]: t["status"] for t in res.coverage["targets"]}
    assert st == {"Off": "restricted", "Tos": "restricted", "Forbidden": "restricted", "NoCollector": "unsupported"}
    assert col.calls == [] and fake_client.total_requests == 0


def test_collector_fallback_chain_only_for_unsupported_error_timeout(tmp_db, fake_client, synthetic_candidate):
    tg = [Target("T1", "fake"), Target("T2", "fake"), Target("T3", "fake")]
    primary = FakeCollector("fake", {"T1": "unsupported", "T2": "blocked", "T3": "timeout"}, order=0)
    secondary = FakeCollector("fake", {"T1": [role(1, "Senior A", "T1")], "T2": [role(2, "Senior A", "T2")],
                                       "T3": "error"}, order=10)
    res = run_sweep(tmp_db, tg, {"fake": [primary, secondary]}, [], fake_client, synthetic_candidate, T0)
    by = {t["company"]: t for t in res.coverage["targets"]}
    assert by["T1"]["status"] == "ok" and "fallbacks tried" in by["T1"]["detail"]
    assert by["T2"]["status"] == "blocked"  # never worked around by another collector
    assert [c for c in secondary.calls if c[0] == "T2"] == []
    assert by["T3"]["status"] == "error"
    assert "FakeCollector:timeout" in by["T3"]["detail"]


def test_invalid_coverage_status_becomes_error(tmp_db, fake_client, synthetic_candidate):
    col = FakeCollector("fake", {"X": "kinda_ok"})
    res = sweep(tmp_db, [Target("X", "fake")], col, fake_client, synthetic_candidate)
    assert res.coverage["targets"][0]["status"] == "error"
    assert any(e["kind"] == "coverage_status" for e in res.coverage["errors"])


def test_fast_mode_runs_only_tier_0_and_1(tmp_db, fake_client, synthetic_candidate, targets):
    col = FakeCollector("fake", {"Acme": [], "Boom": [], "Cold": []})
    res = sweep(tmp_db, targets, col, fake_client, synthetic_candidate, mode="fast")
    assert [t["company"] for t in res.coverage["targets"]] == ["Acme", "Boom"]
    assert {c[2] for c in col.calls} == {"fast"}
    assert store.latest_runs(tmp_db, 1)[0]["mode"] == "fast"


def test_budget_exceeded_propagates_and_is_not_swallowed(tmp_db, synthetic_candidate, targets):
    col = FakeCollector("fake", {"Acme": BudgetExceeded("budget")})
    from direct.http import PoliteClient
    from direct.testing import FakeTransport

    with pytest.raises(BudgetExceeded):
        sweep(tmp_db, targets, col, PoliteClient(FakeTransport()), synthetic_candidate)
    assert tmp_db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_requests_per_target_are_counted(tmp_db, fake_client, synthetic_candidate):
    class Fetcher(Collector):
        ats = "fake"

        def collect(self, target, client, ctx):
            res = client.get("https://api.example.test/x")
            return CollectResult([], CoverageEntry(target.company, target.ats, res.suggested_status, http_status=res.status))

    fake_client.transport.add_json("GET", "https://api.example.test/x", {})
    res = run_sweep(tmp_db, [Target("Z", "fake")], {"fake": [Fetcher()]}, [], fake_client, synthetic_candidate, T0)
    assert res.coverage["targets"][0]["requests"] == 2  # robots.txt + data
    assert res.coverage["request_counts"] == {"api.example.test": 2}


def test_import_errors_surface_in_coverage_errors(tmp_db, fake_client, synthetic_candidate):
    res = run_sweep(tmp_db, [], {}, [], fake_client, synthetic_candidate, T0, import_errors={"direct.collectors.x": "ImportError: no"})
    assert res.coverage["errors"] == [{"kind": "import", "module": "direct.collectors.x", "error": "ImportError: no"}]


def test_detail_hydration_and_persisted_stage_edits(tmp_db, fake_client, synthetic_candidate):
    class Detail(Stage):
        name, order = "detail", 15

        def apply(self, ctx, roles):
            for pr in roles:
                if not pr.description:
                    pr.role.description = "fetched detail"
            return roles

    thin = NormalizedRole(url="https://jobs.example.test/t/1", company="T", title="Senior A", ats="fake")
    col = FakeCollector("fake", {"T": [thin]})
    tg = [Target("T", "fake")]
    sweep(tmp_db, tg, col, fake_client, synthetic_candidate, stages=[Detail()])
    row = store.get_role(tmp_db, thin.url)
    assert row["description"] == "fetched detail"
    assert row["content_hash"] == NormalizedRole(url="u", company="T", title="Senior A", description="fetched detail").content_hash
    # next sweep: list endpoint is thin again; the pipeline hydrates from the stored detail
    seen = []

    class Spy(Stage):
        name, order = "spy", 15

        def apply(self, ctx, roles):
            seen.extend((pr.description, pr.content_changed, pr.is_new) for pr in roles)
            return roles

    thin2 = NormalizedRole(url=thin.url, company="T", title="Senior A", ats="fake")
    sweep(tmp_db, tg, FakeCollector("fake", {"T": [thin2]}), fake_client, synthetic_candidate,
          now=T0 + timedelta(hours=1), stages=[Spy()])
    assert seen == [("fetched detail", False, False)]


# ------------------------------------------------------------ diff_coverage --


def cov(*entries):
    return {"targets": [dict(company=c, ats="x", status=s, count=n, detail="") for c, s, n in entries]}


def test_diff_coverage_alarm_candidates():
    prev = cov(("Ok", "ok", 10), ("Drop", "ok", 100), ("Wd", "ok", 5), ("Tok", "ok", 3), ("Fine", "ok", 10),
               ("Empty", "ok", 4), ("Policy", "ok", 2))
    cur = cov(("Ok", "blocked", 0), ("Drop", "ok", 40), ("Wd", "tenant_migrated", 0), ("Tok", "not_found", 0),
              ("Fine", "ok", 9), ("Empty", "empty", 0), ("Policy", "restricted", 0), ("New404", "not_found", 0))
    alarms = {(a["kind"], a["company"]) for a in diff_coverage(prev, cur)}
    assert alarms == {
        ("new_failure", "Ok"), ("count_drop", "Drop"), ("tenant_migrated", "Wd"),
        ("token_404", "Tok"), ("token_404", "New404"), ("count_drop", "Empty"),
    }


def test_diff_coverage_first_run_and_stability():
    cur = cov(("A", "ok", 5), ("B", "error", 0))
    assert diff_coverage(None, cur) == []
    assert diff_coverage(cur, cur) == []
    a = diff_coverage(cov(("B", "ok", 3)), cov(("B", "rate_limited", 0)))[0]
    assert a["kind"] == "new_failure" and a["previous_status"] == "ok" and a["status"] == "rate_limited"
    assert diff_coverage(cov(("A", "ok", 10)), cov(("A", "ok", 5))) == []  # exactly 50% is not "> 50%"
