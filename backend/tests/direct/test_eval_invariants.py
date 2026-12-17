"""Stream 06: invariants over real sweeps (06-A5 first_seen_at, closure, hash and cache) (offline)."""

import sqlite3
from pathlib import Path

import pytest

from direct import store
from direct.evalkit import invariants as inv, simulate as S
from direct.evalkit.golden import load_golden
from direct.evalkit.synthetic import eval_candidate
from direct.models import NormalizedRole, compute_content_hash, iso_utc
from tests.direct.test_eval_support import needs_stages


@pytest.fixture(scope="module")
def sim(tmp_path_factory):
    s = S.run_simulation(load_golden(), tmp_path_factory.mktemp("sim"))
    yield s
    s.conn.close()


# ------------------------------------------------------------------ 06-A5: first_seen_at over two sweeps


@needs_stages
def test_first_seen_is_set_once_and_identical_after_the_second_sweep(sim):
    day0, day1 = iso_utc(S.at(0)), iso_utc(S.at(1))
    for case in sim.cases:
        want = day0 if case.wave == 0 else day1
        assert sim.second[case.id]["first_seen_at"] == want, case.id
        assert sim.third[case.id]["first_seen_at"] == want, case.id
        before = sim.first.get(case.id)
        if before is not None:
            assert before["first_seen_at"] == sim.second[case.id]["first_seen_at"]
    # last_seen_at moves, first_seen_at does not
    wave0 = next(c for c in sim.cases if c.wave == 0)
    assert sim.third[wave0.id]["last_seen_at"] == iso_utc(S.at(2))


@needs_stages
def test_first_seen_survives_changed_content_and_a_hidden_duplicate(tmp_path):
    cand, client, stages = eval_candidate(), S.make_client(tmp_path), S.build_chain()
    conn = store.open_db(tmp_path / "fs.db")
    r = NormalizedRole(url="https://jobs.example.test/fs/1", company="FS Co", title="Senior Data Engineer", location="Remote",
                       ats=S.ATS, description="Build data pipelines.")
    S.sweep(conn, [r], S.at(0), cand, client, stages)
    r2 = NormalizedRole(url=r.url, company="FS Co", title="Senior Data Engineer", location="Remote", ats=S.ATS,
                        description="A completely different description of the same role.")
    copy = NormalizedRole(url="https://jobs.example.test/fs/2", company="FS Co", title="Sr. Data Engineer", location="Remote",
                          ats=S.ATS, description="Build data pipelines.")
    S.sweep(conn, [r2, copy], S.at(3), cand, client, stages)
    first, second = store.get_role(conn, r.url), store.get_role(conn, copy.url)
    assert first["first_seen_at"] == iso_utc(S.at(0)) and first["content_hash"] != compute_content_hash(
        "Senior Data Engineer", "Remote", "Build data pipelines.")
    assert second["first_seen_at"] == iso_utc(S.at(3)) and second["status"] == "skipped"
    conn.close()


def test_database_trigger_rejects_a_changed_first_seen(tmp_db, make_role, fixed_now):
    r = make_role()
    store.upsert_role(tmp_db, r, fixed_now)
    with pytest.raises(sqlite3.Error):
        tmp_db.execute("UPDATE roles SET first_seen_at = '2000-01-01T00:00:00Z' WHERE url = ?", (r.url,))


@needs_stages
def test_the_invariant_check_flags_a_changed_first_seen(sim):
    ok = inv.first_seen_immutable(sim)
    assert ok.passed, ok.detail
    victim = sim.cases[0].id
    tampered = dict(sim.second[victim], first_seen_at="2000-01-01T00:00:00Z")
    bad = S.Simulation(conn=sim.conn, cases=sim.cases, first=sim.first, second={**sim.second, victim: tampered}, third=sim.third)
    res = inv.first_seen_immutable(bad)
    assert not res.passed and victim in res.detail


# ------------------------------------------------------------------ the other invariants on the simulation


@needs_stages
@pytest.mark.parametrize("name", [
    "verdicts_stable", "no_role_deleted", "dedupe_hides_never_deletes",
])
def test_simulation_invariants_hold(sim, name):
    assert getattr(inv, name)(sim).passed


@needs_stages
def test_lane_title_invariant_holds(sim):
    res = inv.lane_titles_never_silent(sim, eval_candidate())
    assert res.passed, res.detail


@needs_stages
def test_a_verdict_change_between_sweeps_is_flagged(sim):
    victim = next(c.id for c in sim.cases if c.wave == 0)
    bad = S.Simulation(conn=sim.conn, cases=sim.cases, first={**sim.first, victim: dict(sim.second[victim], verdict="LOW", score=0.0)},
                       second=sim.second, third=sim.third)
    res = inv.verdicts_stable(bad)
    assert not res.passed and victim in res.detail


@needs_stages
def test_dedupe_invariant_flags_a_hidden_role_that_lost_its_verdict(sim):
    dup = next(c.id for c in sim.cases if c.dedupe == "DUP_SOURCE")
    bad = S.Simulation(conn=sim.conn, cases=sim.cases, first=sim.first, third=sim.third,
                       second={**sim.second, dup: dict(sim.second[dup], verdict="UNSCORED")})
    assert not inv.dedupe_hides_never_deletes(bad).passed


@needs_stages
def test_thin_sweep_keeps_every_verdict(sim):
    res = inv.thin_sweep_stable(sim)
    assert res.passed and res.known == ()


@needs_stages
def test_thin_sweep_keeps_the_verdict_of_a_foreign_currency_role(sim):
    case = next(c for c in sim.cases if c.id == "cmp-06")
    assert sim.third[case.id]["verdict"] == sim.second[case.id]["verdict"]


# ------------------------------------------------------------------ closure, hash and cache


@needs_stages
def test_closed_roles_scenario(tmp_path):
    res = inv.closed_roles(tmp_path)
    assert res.passed, res.detail


@needs_stages
def test_closed_roles_invariant_catches_a_collector_failure_that_closes_things(tmp_path, monkeypatch):
    real = store.reconcile_closed
    monkeypatch.setattr(store, "reconcile_closed", lambda conn, company, seen, ok, now, min_missing_runs=2:
                        real(conn, company, seen, True, now, min_missing_runs))
    res = inv.closed_roles(tmp_path)
    assert not res.passed and "blocked collector" in res.detail


@needs_stages
def test_closed_roles_invariant_catches_a_closed_original_that_hides_a_new_role(tmp_path, monkeypatch):
    import direct.stages.dedupe as D

    monkeypatch.setattr(D.DbRecord, "open", property(lambda self: True))
    res = inv.closed_roles(tmp_path)
    assert not res.passed


def test_content_hash_invariants_hold():
    assert inv.content_hash().passed


def test_content_hash_rules_directly():
    base = compute_content_hash("Senior Data Engineer", "Austin, TX", "Build <b>pipelines</b> &amp; keep tests green.")
    assert base == compute_content_hash("Senior Data Engineer", "Austin, TX", "Build <b>pipelines</b> &amp; keep tests green.")
    for noisy in ("Build pipelines &amp; keep tests green.", "  build   PIPELINES & keep\n tests green. ",
                  "<p>Build&nbsp;pipelines &amp;amp; keep tests green.</p>"):
        assert compute_content_hash("Senior Data Engineer", "Austin, TX", noisy) == base
    assert compute_content_hash("Senior Data Engineer", "Austin, TX", "Build pipelines & keep tests green!") != base
    assert compute_content_hash("Senior Data Engineer", "Austin, TX", "") != base


def test_content_hash_check_fails_when_the_hash_ignores_the_description(monkeypatch):
    monkeypatch.setattr(inv, "compute_content_hash", lambda title, loc, desc: compute_content_hash(title, loc, ""))
    res = inv.content_hash()
    assert not res.passed


@needs_stages
def test_embedding_cache_reuses_unchanged_and_invalidates_changed(tmp_path):
    res = inv.embedding_cache(tmp_path)
    assert res.passed, res.detail


@needs_stages
def test_stale_embedding_cache_is_detected(tmp_path, monkeypatch):
    import direct.stages.semantic as Sem
    from direct.models import unpack_embedding

    monkeypatch.setattr(Sem, "reusable_embedding",
                        lambda probe, model_id, fresh_hash, dim: unpack_embedding(probe["embedding"]) if probe["embedding"] else None)
    res = inv.embedding_cache(tmp_path)
    assert not res.passed and "stale cache" in res.detail


@needs_stages
def test_changed_description_changes_stored_hash_and_embedding_end_to_end(tmp_path):
    cand, client = eval_candidate(), S.make_client(tmp_path)
    stages = S.build_chain(["knockouts_title", "knockouts_desc", "semantic"])
    conn = store.open_db(tmp_path / "h.db")
    url = "https://jobs.example.test/h/1"

    def sweep(desc, day):
        S.sweep(conn, [NormalizedRole(url=url, company="H Co", title="Senior Data Engineer", location="Remote", ats=S.ATS,
                                      description=desc)], S.at(day), cand, client, stages)
        return store.get_role(conn, url, include_embedding=True)

    a = sweep("Build batch pipelines and warehouse tables.", 0)
    changed = sweep("Build streaming pipelines and warehouse tables.", 1)
    noisy = sweep("Build   streaming pipelines &amp; warehouse tables.".replace("&amp;", "and"), 2)  # whitespace only
    assert a["content_hash"] != changed["content_hash"] and a["embedding"] != changed["embedding"]
    assert changed["content_hash"] == noisy["content_hash"] and changed["embedding"] == noisy["embedding"]
    conn.close()


@needs_stages
def test_run_all_returns_every_named_invariant(sim, tmp_path):
    names = [r.name for r in inv.run_all(sim, tmp_path)]
    assert names == ["first_seen_at_immutable", "verdicts_stable", "thin_sweep_stable", "no_role_deleted",
                     "lane_titles_never_silent", "dedupe_hides_never_deletes", "closed_roles", "content_hash",
                     "embedding_cache"]
