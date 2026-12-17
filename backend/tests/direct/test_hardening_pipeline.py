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
