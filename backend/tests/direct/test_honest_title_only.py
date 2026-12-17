"""PRD #158 slice 1: the title-only marker, one test per layer (semantic, digest, MCP, export)."""

import json

import pytest

from direct import store
from direct.exporters import shards
from direct.models import NormalizedRole
from direct.scheduler import digest
from direct.scoring import provenance
from direct.scoring.embedder import Embedder
from direct.stages.semantic import SemanticStage
from direct.testing import make_candidate

from .test_mcp_support import URL, Clock, box, seed
from .test_scheduler_support import NOW, add_role, add_run, cov_target, hours_ago
from .test_scoring_support import make_ctx, make_pr

LONG_JD = "Build and run data pipelines with fakeskill-a and fakeskill-b. " * 6  # well over the minimum
TITLE_ONLY_REASON = {"stage": "semantic", "rule": "SEM_TITLE_ONLY", "detail": "scored from the title alone",
                     "embedder": "scripted:v1", "description_chars": 0}


class Scripted(Embedder):
    backend = "scripted"
    model_id = "scripted:v1"
    degraded = False
    calibration = (0.0, 1.0)

    def embed(self, texts):
        return [[1.0, 0.0] if "match" in t.lower() else [0.0, 1.0] for t in texts]


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / "profile.txt"
    path.write_text("match match match", "utf-8")
    return str(path)


def codes(pr):
    return [r["rule"] for r in pr.reasons]


# ------------------------------------------------------------------ provenance helpers


def test_plain_length_strips_tags_and_whitespace():
    assert provenance.plain_length(None) == 0
    assert provenance.plain_length("<p>  </p>\n") == 0
    assert provenance.plain_length("<p>ab</p> <b>cd</b>") == 5
    assert provenance.is_title_only_description("short") and not provenance.is_title_only_description(LONG_JD)


def test_scored_with_reads_embedder_rerank_and_title_only():
    reasons = [dict(TITLE_ONLY_REASON), {"stage": "semantic", "rule": "SEM_PASS", "embedder": "scripted:v1"},
               {"stage": "rerank", "rule": "RERANK_FIT", "fit": 80}]
    sw = provenance.scored_with(reasons)
    assert sw["title_only"] and sw["description"] == "title_only" and sw["reranked"]
    assert sw["embedder"] == "scripted:v1" and sw["warning"]
    full = provenance.scored_with([{"stage": "semantic", "rule": "SEM_PASS", "embedder": "x"}], LONG_JD)
    assert not full["title_only"] and full["description"] == "present" and "warning" not in full
    assert provenance.scored_with("garbage")["embedder"] is None


# ------------------------------------------------------------------ layer 1: semantic stage


def test_semantic_stage_persists_sem_title_only_for_empty_and_short_descriptions(tmp_db, fake_client, profile):
    cand = make_candidate(models={"embedder": "none"}, thresholds={"pass": 0.5, "lane_floor": 0.2})
    cand.profile_text_path = profile
    ctx = make_ctx(tmp_db, fake_client, cand, embedder=Scripted())
    empty = make_pr(title="Data Engineer match", description="")
    short = make_pr(title="Data Engineer match two", description="<p>match</p>")
    full = make_pr(title="Data Engineer match three", description=LONG_JD + " match")
    SemanticStage().apply(ctx, [empty, short, full])
    for pr in (empty, short):
        assert "SEM_TITLE_ONLY" in codes(pr)
        marker = next(r for r in pr.reasons if r["rule"] == "SEM_TITLE_ONLY")
        assert marker["stage"] == "semantic" and marker["embedder"] == "scripted:v1"
    assert "SEM_TITLE_ONLY" not in codes(full)
    assert ctx.cut_counts["semantic.SEM_TITLE_ONLY"] == 2
    assert empty.verdict == "PASS"  # the marker never changes the verdict policy


def test_semantic_lane_only_mode_also_marks_title_only(tmp_db, fake_client):
    cand = make_candidate()  # no profile text -> lane-only
    ctx = make_ctx(tmp_db, fake_client, cand)
    pr = make_pr(title="Senior Data Engineer", description="")
    SemanticStage().apply(ctx, [pr])
    marker = next(r for r in pr.reasons if r["rule"] == "SEM_TITLE_ONLY")
    assert marker["embedder"] == "none"


def test_knocked_out_roles_get_no_marker(tmp_db, fake_client, profile):
    cand = make_candidate()
    cand.profile_text_path = profile
    ctx = make_ctx(tmp_db, fake_client, cand, embedder=Scripted())
    ko = make_pr(description="")
    ko.set_verdict("KNOCKOUT", 0.0, stage="knockouts_title", rule="KO_X", detail="x")
    SemanticStage().apply(ctx, [ko])
    assert "SEM_TITLE_ONLY" not in codes(ko)


# ------------------------------------------------------------------ layer 2: digest


def test_digest_shows_title_only_pass_differently_from_a_full_pass(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("ExampleCo")])
    add_run(tmp_db, hours_ago(1), [cov_target("ExampleCo")])
    full = add_role(tmp_db, 1, company="FullCo", score=0.9)
    thin = add_role(tmp_db, 2, company="ThinCo", score=0.8, reasons=[
        {"stage": "semantic", "rule": "SEM_PASS", "detail": "x"}, dict(TITLE_ONLY_REASON)])
    maybe = add_role(tmp_db, 3, company="MaybeCo", verdict="MAYBE", score=0.4, reasons=[dict(TITLE_ONLY_REASON)])
    d = digest.build_digest(tmp_db, True, NOW)
    text = d.render("discord")
    block = {u: [b for b in text.split("\n\n") if u in b][0] for u in (full, thin, maybe)}
    assert "title-only" not in block[full]
    assert "title-only" in block[thin] and "title-only" in block[maybe]
    entries = {e["url"]: e for e in d.pass_roles + d.maybe_roles}
    assert entries[thin]["title_only"] is True and entries[full]["title_only"] is False


def test_digest_marker_survives_the_reason_code_cap(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("ExampleCo")])
    add_run(tmp_db, hours_ago(1), [cov_target("ExampleCo")])
    add_role(tmp_db, 1, reasons=[{"stage": "a", "rule": f"r{i}", "detail": ""} for i in range(5)] + [dict(TITLE_ONLY_REASON)])
    assert "title-only" in digest.build_digest(tmp_db, True, NOW).render("plain")


# ------------------------------------------------------------------ layer 3: MCP


def test_mcp_list_and_get_role_carry_scored_with_and_warn_when_title_only(tmp_db, db_path):
    seed(tmp_db, URL, score=0.9)
    thin = "https://jobs.example.test/role/thin"
    seed(tmp_db, thin, description="", score=0.8)
    tb = box(db_path, Clock())
    items = {i["url"]: i for i in tb.list_new_pass()["data"]["items"]}
    assert items[thin]["scored_with"]["title_only"] is True and items[thin]["scored_with"]["warning"]
    assert items[URL]["scored_with"]["title_only"] is False and "warning" not in items[URL]["scored_with"]
    got = tb.get_role(thin)["data"]
    assert got["scored_with"]["description"] == "title_only" and "do not tailor" in got["scored_with"]["warning"].lower()
    assert tb.get_role(URL)["data"]["scored_with"]["description"] == "present"
    found = {i["url"]: i for i in tb.search_roles("data")["data"]["items"]}
    assert found[URL]["scored_with"]["description"] == "present"
    json.dumps(tb.get_role(thin))


def test_mcp_marker_from_the_stored_reason_even_with_a_description(tmp_db, db_path):
    url = "https://jobs.example.test/role/reasoned"
    role = NormalizedRole(url=url, company="ExampleCo", title="Data Engineer", location="Remote", ats="examplehub",
                          description="<p>tiny</p>")
    store.upsert_role(tmp_db, role, NOW, verdict="PASS", score=0.7, status="digested", reasons=[dict(TITLE_ONLY_REASON)])
    got = box(db_path, Clock()).get_role(url)["data"]
    assert got["scored_with"]["title_only"] and got["scored_with"]["embedder"] == "scripted:v1"


# ------------------------------------------------------------------ layer 4: export


def test_exported_role_carries_the_reason_code_and_a_boolean_is_derivable(tmp_db):
    url = add_role(tmp_db, 1, reasons=[dict(TITLE_ONLY_REASON)])
    row = tmp_db.execute("SELECT * FROM roles WHERE url = ?", (url,)).fetchone()
    exported = shards.public_role(row)
    assert {"stage": "semantic", "rule": "SEM_TITLE_ONLY"} in exported["reasons"]
    assert provenance.has_title_only_reason(exported["reasons"]) is True
    assert "description_chars" not in json.dumps(exported)  # codes only, no extra detail
