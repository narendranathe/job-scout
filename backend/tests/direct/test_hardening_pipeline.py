"""PRD #161 slices 4 and 5: reasons for every verdict; atomic stages (savepoint per stage)."""

from datetime import datetime, timedelta, timezone

from direct import store
from direct.collectors.base import CollectResult, Collector
from direct.models import CoverageEntry, NormalizedRole, Target
from direct.pipeline import run_sweep
from direct.stages.base import Stage

T0 = datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)
T1 = T0 + timedelta(hours=1)


class FakeCollector(Collector):
    def __init__(self, ats, roles):
        self.ats, self.order, self.roles = ats, 0, roles

    def collect(self, target, client, ctx):
        return CollectResult(list(self.roles), CoverageEntry(target.company, target.ats, "ok", http_status=200))


def role(n, title="Data Engineer"):
    return NormalizedRole(url=f"https://jobs.example.test/Acme/{n}", company="Acme", title=title,
                          location="Remote", ats="fake", description=f"desc {n}")


TARGETS = [Target("Acme", "fake", tier=0, params={"slug": "acme"})]


def sweep(conn, roles, stages, client, candidate, now=T0):
    return run_sweep(conn, TARGETS, {"fake": [FakeCollector("fake", roles)]}, stages, client, candidate, now)


# ------------------------------------------------- slice 4: UNSCORED reasons ---

class NoteStage(Stage):
    """Leaves every role UNSCORED but explains why."""

    name, order = "fake_note", 30

    def apply(self, ctx, roles):
        for pr in roles:
            pr.add_reason(self.name, "model_missing", "no embedder installed")
        return roles


class PassStage(Stage):
    name, order = "fake_pass", 30

    def apply(self, ctx, roles):
        for pr in roles:
            pr.set_verdict("PASS", 0.9, stage=self.name, rule="fit", detail="good")
        return roles


def test_an_unscored_role_keeps_its_reasons(tmp_db, fake_client, synthetic_candidate):
    r = role(1)
    sweep(tmp_db, [r], [NoteStage()], fake_client, synthetic_candidate)
    row = store.get_role(tmp_db, r.url)
    assert row["verdict"] == "UNSCORED" and row["score"] is None and row["status"] == "new"
    assert [(x["stage"], x["rule"]) for x in row["reasons"]] == [("fake_note", "model_missing")]


def test_an_unscored_role_without_reasons_keeps_what_is_stored(tmp_db, fake_client, synthetic_candidate):
    r = role(1)
    sweep(tmp_db, [r], [PassStage()], fake_client, synthetic_candidate)
    before = store.get_role(tmp_db, r.url)
    sweep(tmp_db, [r], [], fake_client, synthetic_candidate, now=T1)  # no stage runs: UNSCORED, no reasons
    after = store.get_role(tmp_db, r.url)
    assert (after["verdict"], after["score"], after["reasons"]) == (before["verdict"], before["score"], before["reasons"])


def test_unscored_reasons_never_overwrite_a_stored_verdict_and_are_merged(tmp_db, fake_client, synthetic_candidate):
    r = role(1)
    sweep(tmp_db, [r], [PassStage()], fake_client, synthetic_candidate)
    sweep(tmp_db, [r], [NoteStage()], fake_client, synthetic_candidate, now=T1)
    row = store.get_role(tmp_db, r.url)
    assert row["verdict"] == "PASS" and row["score"] == 0.9  # earlier verdict kept
    assert [(x["stage"], x["rule"]) for x in row["reasons"]] == [("fake_pass", "fit"), ("fake_note", "model_missing")]
    sweep(tmp_db, [r], [NoteStage()], fake_client, synthetic_candidate, now=T1 + timedelta(hours=1))
    again = store.get_role(tmp_db, r.url)
    assert len(again["reasons"]) == 2  # repeated runs do not grow the list


def test_scored_roles_behave_exactly_as_before(tmp_db, fake_client, synthetic_candidate):
    r = role(1)
    sweep(tmp_db, [r], [PassStage()], fake_client, synthetic_candidate)
    row = store.get_role(tmp_db, r.url)
    assert row["verdict"] == "PASS" and [x["rule"] for x in row["reasons"]] == ["fit"]


# --------------------------------------------------- slice 5: atomic stages ---

import pytest  # noqa: E402

from direct.http import BudgetExceeded  # noqa: E402


class WriteThenCrash(Stage):
    """Mutates memory and the database, then raises."""

    name, order = "write_then_crash", 20

    def apply(self, ctx, roles):
        store.set_kv(ctx.conn, "scratch.partial", "half-applied", ctx.now)
        for pr in roles:
            store.upsert_role(ctx.conn, NormalizedRole(
                url=pr.url, company=pr.company, title=pr.title, description="CRASHED STAGE TEXT"), ctx.now)
            store.set_verdict(ctx.conn, pr.url, "KNOCKOUT", 0.0, [{"stage": "x", "rule": "y", "detail": ""}], "skipped")
            pr.set_verdict("KNOCKOUT", 0.0, stage=self.name, rule="half", detail="never stored")
            pr.role.description = "CRASHED STAGE TEXT"
            pr.role.extra["touched"] = True
            pr.flags["touched"] = True
        ctx.cut(self.name, "half", 5)
        ctx.run_flags["half_flag"] = "x"
        raise RuntimeError("stage down mid-way")


class WriteAndSucceed(Stage):
    name, order = "write_ok", 10

    def apply(self, ctx, roles):
        store.set_kv(ctx.conn, "scratch.kept", "yes", ctx.now)
        return roles


def test_a_crashing_stage_leaves_no_partial_writes(tmp_db, fake_client, synthetic_candidate):
    r = role(1)
    sweep(tmp_db, [r], [PassStage()], fake_client, synthetic_candidate)  # an existing, scored role
    before = store.get_role(tmp_db, r.url)
    res = sweep(tmp_db, [r], [WriteAndSucceed(), WriteThenCrash(), PassStage()], fake_client, synthetic_candidate, now=T1)
    row = store.get_role(tmp_db, r.url)
    assert row["description"] == before["description"] != "CRASHED STAGE TEXT"
    assert store.get_kv(tmp_db, "scratch.partial") is None  # the kv write was rolled back
    assert store.get_kv(tmp_db, "scratch.kept") == "yes"  # the stage before it was committed
    assert row["status"] == before["status"]
    assert not tmp_db.in_transaction  # no savepoint left open
    # the error is recorded and the sweep carried on with the next stage
    errs = [e for e in res.coverage["errors"] if e["kind"] == "stage"]
    assert errs == [{"kind": "stage", "stage": "write_then_crash", "error": "RuntimeError",
                     "detail": "stage down mid-way", "rolled_back": True}]
    assert res.coverage["stages_run"] == ["write_ok", "write_then_crash", "fake_pass"]
    assert any("write_then_crash" in d and "rolled back" in d for d in res.coverage["flags"]["degraded"])
    assert row["verdict"] == "PASS" and [x["rule"] for x in row["reasons"]] == ["fit"]  # later stage persisted


def test_a_crashing_stage_leaves_no_partial_state_in_memory_either(tmp_db, fake_client, synthetic_candidate):
    r = role(1)
    res = sweep(tmp_db, [r], [WriteThenCrash()], fake_client, synthetic_candidate)
    pr = res.roles[0]
    assert pr.verdict == "UNSCORED" and pr.reasons == [] and pr.flags == {}
    assert pr.role.description == "desc 1" and "touched" not in pr.role.extra
    assert "write_then_crash.half" not in res.cut_counts
    assert "half_flag" not in res.coverage["flags"]["run"]
    row = store.get_role(tmp_db, r.url)
    assert row["description"] == "desc 1" and row["verdict"] == "UNSCORED" and row["status"] == "new"


def test_a_crash_in_the_first_ever_sweep_stores_the_collected_roles_only(tmp_db, fake_client, synthetic_candidate):
    r = role(1)
    sweep(tmp_db, [r], [WriteThenCrash()], fake_client, synthetic_candidate)
    assert store.count_roles(tmp_db, "verdict") == {"UNSCORED": 1}
    assert store.get_kv(tmp_db, "scratch.partial") is None


def test_a_successful_stage_is_committed_and_may_use_store_transaction(tmp_db, fake_client, synthetic_candidate):
    class Nested(Stage):
        name, order = "nested_tx", 10

        def apply(self, ctx, roles):
            with store.transaction(ctx.conn):  # joins the stage's savepoint
                store.set_kv(ctx.conn, "scratch.nested", "1", ctx.now)
            return roles

    sweep(tmp_db, [role(1)], [Nested()], fake_client, synthetic_candidate)
    assert store.get_kv(tmp_db, "scratch.nested") == "1"
    assert not tmp_db.in_transaction


def test_budget_exceeded_rolls_the_stage_back_and_still_aborts(tmp_db, fake_client, synthetic_candidate):
    class Budget(Stage):
        name, order = "budget_stage", 20

        def apply(self, ctx, roles):
            store.set_kv(ctx.conn, "scratch.partial", "x", ctx.now)
            raise BudgetExceeded("out of requests")

    with pytest.raises(BudgetExceeded):
        sweep(tmp_db, [role(1)], [Budget()], fake_client, synthetic_candidate)
    assert store.get_kv(tmp_db, "scratch.partial") is None
    assert not tmp_db.in_transaction


def test_a_stage_that_commits_the_savepoint_away_is_reported_not_fatal(tmp_db, fake_client, synthetic_candidate):
    class Rude(Stage):
        name, order = "rude_stage", 20

        def apply(self, ctx, roles):
            ctx.conn.execute("COMMIT")  # destroys the savepoint
            raise RuntimeError("after commit")

    res = sweep(tmp_db, [role(1)], [Rude(), PassStage()], fake_client, synthetic_candidate)
    err = [e for e in res.coverage["errors"] if e["kind"] == "stage"][0]
    assert err["stage"] == "rude_stage" and err["rolled_back"] is False
    assert res.coverage["stages_run"] == ["rude_stage", "fake_pass"]
    assert store.list_roles(tmp_db)[0]["verdict"] == "PASS"
    assert not tmp_db.in_transaction


def test_stages_that_do_not_run_open_no_savepoint(tmp_db, fake_client, synthetic_candidate):
    seen = []

    class Skipped(Stage):
        name, order = "skipped_stage", 10

        def should_run(self, ctx):
            seen.append(ctx.conn.in_transaction)
            return False

        def apply(self, ctx, roles):  # pragma: no cover
            raise AssertionError

    res = sweep(tmp_db, [role(1)], [Skipped()], fake_client, synthetic_candidate)
    assert seen == [False] and res.coverage["stages_run"] == []
