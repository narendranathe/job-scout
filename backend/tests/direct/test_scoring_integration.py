"""03-A7: the foundation pipeline end to end with a fake collector and 12 synthetic roles."""

import json

from direct import store
from direct.models import Target
from direct.pipeline import run_sweep
from direct.stages.base import discover_stages
from direct.stages.knockouts import KnockoutsDescStage, KnockoutsTitleStage
from direct.stages.rerank import RerankStage
from direct.stages.semantic import SemanticStage
from direct.testing import error_reply, make_candidate

from .test_scoring_support import NOW, FixedCollector, chat_reply, load_roles, ollama_client, profile_path

HOST = "http://ollama.test:11434"


def candidate():
    return make_candidate(
        profile_text_path=profile_path(),
        thresholds={"pass": 0.6, "lane_floor": 0.2},
        work_authorization={"needs_sponsorship": True, "refusal_phrases": ["unable to sponsor"],
                            "clearance_terms": ["fake clearance"], "citizenship_terms": ["fake citizenship"]},
        models={"embedder": "none", "ollama_host": HOST, "rerank_model": "fake-rerank"},
    )


def stages():
    return [KnockoutsTitleStage(), KnockoutsDescStage(), SemanticStage(), RerankStage()]


def sweep(tmp_db, fake_client, now=NOW, **flags):
    return run_sweep(tmp_db, [Target("ExampleCo", "examplehub")], {"examplehub": [FixedCollector(load_roles())]},
                     stages(), fake_client, candidate(), now, run_flags=flags)


EXPECTED_VERDICTS = {
    "r01": "PASS", "r02": "PASS",
    "r03": "MAYBE", "r10": "MAYBE",
    "r11": "LOW",
    "r04": "KNOCKOUT", "r05": "KNOCKOUT", "r06": "KNOCKOUT", "r07": "KNOCKOUT",
    "r08": "KNOCKOUT", "r09": "KNOCKOUT", "r12": "KNOCKOUT",
}
EXPECTED_RULE = {
    "r04": "knockouts_desc.KO_SPONSORSHIP_REFUSED", "r05": "knockouts_desc.KO_CLEARANCE_REQUIRED",
    "r06": "knockouts_title.KO_TITLE_REJECT_TERM", "r07": "knockouts_title.KO_SENIORITY_JUNIOR",
    "r08": "knockouts_title.KO_SENIORITY_MANAGER", "r09": "knockouts_title.KO_LOCATION_REJECT_TERM",
    "r12": "knockouts_desc.KO_HARD_GAP_REQUIRED",
}


def by_id(res):
    return {pr.url.rsplit("/", 1)[1]: pr for pr in res.roles}


def test_twelve_roles_end_to_end_without_ollama(tmp_db, fake_client, tmp_path):
    client, transport = ollama_client(tmp_path, error_reply())
    res = sweep(tmp_db, fake_client, ollama_client=client)
    assert res.errors == []
    roles = by_id(res)
    assert {k: v.verdict for k, v in roles.items()} == EXPECTED_VERDICTS

    assert res.cut_counts == {
        "knockouts_title.KO_TITLE_REJECT_TERM": 1,
        "knockouts_title.KO_SENIORITY_JUNIOR": 1,
        "knockouts_title.KO_SENIORITY_MANAGER": 1,
        "knockouts_title.KO_LOCATION_REJECT_TERM": 1,
        "knockouts_title.lane_title_knocked_out": 3,
        "knockouts_title.TITLE_NOT_LANE": 1,
        "knockouts_desc.KO_SPONSORSHIP_REFUSED": 1,
        "knockouts_desc.KO_CLEARANCE_REQUIRED": 1,
        "knockouts_desc.KO_HARD_GAP_REQUIRED": 1,
        "semantic.SEM_PASS": 2,
        "semantic.SEM_LANE_MAYBE": 2,
        "semantic.SEM_LOW": 1,
    }
    summary = res.coverage["summary"]
    assert summary["verdict_counts"] == {"PASS": 2, "MAYBE": 2, "LOW": 1, "KNOCKOUT": 7}
    assert res.pass_count == 2 and summary["new_pass"] == 2 and summary["roles_seen"] == 12
    assert res.coverage["stages_run"] == ["knockouts_title", "knockouts_desc", "semantic", "rerank"]

    # degraded flags are visible in coverage
    degraded = res.coverage["flags"]["degraded"]
    assert any(d.startswith("semantic: embedder=hash") for d in degraded)
    assert any(d.startswith("rerank: rerank=skipped") for d in degraded)
    assert len(transport.data_calls()) == 1                                           # one probe, then the breaker held


def test_knockouts_are_persisted_with_reasons_never_deleted(tmp_db, fake_client, tmp_path):
    client, _ = ollama_client(tmp_path, error_reply())
    sweep(tmp_db, fake_client, ollama_client=client)
    assert tmp_db.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 12
    for rid, rule in EXPECTED_RULE.items():
        row = store.get_role(tmp_db, f"https://jobs.example.test/scoring/{rid}")
        assert row["verdict"] == "KNOCKOUT" and row["score"] == 0.0
        stage, code = rule.split(".")
        assert row["reasons"] and row["reasons"][0]["stage"] == stage and row["reasons"][0]["rule"] == code
        assert row["reasons"][0]["evidence"]
    ko_rows = store.list_roles(tmp_db, verdict="KNOCKOUT", limit=100)
    assert len(ko_rows) == 7 and all(r["reasons"] for r in ko_rows)


def test_knockouts_win_over_a_high_semantic_score(tmp_db, fake_client, tmp_path):
    client, _ = ollama_client(tmp_path, error_reply())
    res = sweep(tmp_db, fake_client, ollama_client=client)
    roles = by_id(res)
    # r04 has the same text as the PASS role r01 plus one refusal sentence: it must not be scored at all
    assert roles["r04"].verdict == "KNOCKOUT" and roles["r04"].score == 0.0 and roles["r04"].embedding is None
    assert roles["r01"].verdict == "PASS" and roles["r01"].score >= 0.6
    assert not any(r["stage"] == "semantic" for r in roles["r04"].reasons)


def test_lane_role_with_low_score_is_maybe_and_non_lane_is_low_and_both_persisted(tmp_db, fake_client, tmp_path):
    client, _ = ollama_client(tmp_path, error_reply())
    sweep(tmp_db, fake_client, ollama_client=client)
    r10 = store.get_role(tmp_db, "https://jobs.example.test/scoring/r10")       # lane title, off-topic text
    r11 = store.get_role(tmp_db, "https://jobs.example.test/scoring/r11")       # non-lane title, off-topic text
    assert (r10["verdict"], r11["verdict"]) == ("MAYBE", "LOW")
    assert r10["score"] < 0.2 and r10["reasons"][-1]["rule"] == "SEM_LANE_MAYBE" and r10["reasons"][-1]["below_lane_floor"]
    assert [r["rule"] for r in r11["reasons"]] == ["TITLE_NOT_LANE", "SEM_LOW"]


def test_with_a_fake_ollama_the_top_roles_are_reranked(tmp_db, fake_client, tmp_path):
    client, transport = ollama_client(tmp_path, chat_reply(84, ["builds pipelines", "fakeskill-never wizard"], ["thin"]))
    res = sweep(tmp_db, fake_client, ollama_client=client)
    chats = [c for c in transport.data_calls() if c.path == "/api/chat"]
    assert len(chats) == 4                                                          # 2 PASS + 2 MAYBE; knockouts and LOW never sent
    assert res.coverage["flags"]["degraded"] == [d for d in res.coverage["flags"]["degraded"] if d.startswith("semantic:")]
    row = store.get_role(tmp_db, "https://jobs.example.test/scoring/r01")
    fit = [r for r in row["reasons"] if r["rule"] == "RERANK_FIT"][0]
    assert fit["fit"] == 84 and fit["strengths"] == ["builds pipelines"]              # never_claim strength stripped
    assert res.cut_counts["rerank.RERANK_FIT"] == 4
    assert {pr.verdict for pr in res.roles} == {"PASS", "MAYBE", "LOW", "KNOCKOUT"}


def test_second_sweep_is_stable_and_keeps_first_seen(tmp_db, fake_client, tmp_path):
    client, _ = ollama_client(tmp_path, error_reply())
    sweep(tmp_db, fake_client, ollama_client=client)
    first = {r["url"]: (r["first_seen_at"], r["verdict"], r["score"]) for r in store.list_roles(tmp_db, limit=100)}
    from datetime import timedelta

    client2, _ = ollama_client(tmp_path, error_reply())
    res2 = sweep(tmp_db, fake_client, now=NOW + timedelta(hours=6), ollama_client=client2)
    second = {r["url"]: (r["first_seen_at"], r["verdict"], r["score"]) for r in store.list_roles(tmp_db, limit=100)}
    assert second == first
    assert res2.coverage["summary"]["new_roles"] == 0 and res2.pass_count == 2


def test_stages_are_discoverable_with_the_reserved_orders():
    found = {s.name: s.order for s in discover_stages()}
    for name, order in (("knockouts_title", 10), ("knockouts_desc", 20), ("semantic", 30), ("rerank", 40)):
        assert found[name] == order


def test_roles_in_the_fixture_are_synthetic():
    data = json.loads((__import__("pathlib").Path(__file__).parent / "fixtures" / "scoring" / "roles.json").read_text("utf-8"))
    assert len(data) == 12 and all(d["url"].startswith("https://jobs.example.test/") for d in data)
