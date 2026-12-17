"""rerank stage (order 40) against a fake Ollama transport: cap, cache, malformed output, timeout, never_claim."""

import json

import pytest

from direct.scoring.ollama import OllamaHTTP
from direct.stages import rerank as R
from direct.stages.rerank import RerankStage, parse_result, strip_forbidden_claims
from direct.testing import Reply, error_reply, make_candidate, timeout_reply

from .test_scoring_support import chat_reply, make_ctx, make_pr, ollama_client, profile_path

HOST = "http://ollama.test:11434"
CHAT = HOST + "/api/chat"


def cand(**kw):
    models = {"ollama_host": HOST, "rerank_model": "fake-rerank"}
    return make_candidate(profile_text_path=profile_path(), models=models, **kw)


def scored(n, verdict="PASS", start=0.9, step=0.01, prefix="a"):
    out = []
    for i in range(n):
        pr = make_pr("Senior Data Engineer", description=f"role {prefix}{i}", url=f"https://jobs.example.test/{prefix}/{i}")
        pr.verdict, pr.score = verdict, round(start - i * step, 4)
        out.append(pr)
    return out


def run(tmp_db, fake_client, tmp_path, candidate, prs, *replies, **flags):
    client, transport = ollama_client(tmp_path, *replies)
    ctx = make_ctx(tmp_db, fake_client, candidate, ollama_client=client, **flags)
    out = RerankStage().apply(ctx, prs)
    return out, ctx, transport


def chat_calls(transport):
    return [c for c in transport.data_calls() if c.path == "/api/chat"]


# ---- top-30 cap -----------------------------------------------------------------------------
def test_only_the_top_30_pass_and_maybe_roles_are_reranked(tmp_db, fake_client, tmp_path):
    passes = scored(25, "PASS", 0.99, 0.001, "p")
    maybes = scored(10, "MAYBE", 0.5, 0.001, "m")
    low = scored(3, "LOW", 0.45, 0.001, "l")
    ko = scored(3, "KNOCKOUT", 0.0, 0.0, "k")
    out, ctx, transport = run(tmp_db, fake_client, tmp_path, cand(), passes + maybes + low + ko, chat_reply(77))
    assert len(chat_calls(transport)) == 30
    reranked = [p for p in out if any(r["rule"] == "RERANK_FIT" for r in p.reasons)]
    assert len(reranked) == 30
    assert {p.verdict for p in reranked} <= {"PASS", "MAYBE"}
    assert sum(1 for p in reranked if p in passes) == 25 and sum(1 for p in reranked if p in maybes) == 5   # top 5 maybes by score
    assert [p for p in maybes if p in reranked] == maybes[:5]
    assert not any(r["stage"] == "rerank" for p in low + ko for r in p.reasons)
    assert ctx.run_flags["rerank"] == "ok" and not ctx.degraded
    assert ctx.cut_counts["rerank.RERANK_FIT"] == 30


def test_exactly_thirty_and_fewer_than_thirty(tmp_db, fake_client, tmp_path):
    _, _, t = run(tmp_db, fake_client, tmp_path, cand(), scored(30, prefix="x"), chat_reply())
    assert len(chat_calls(t)) == 30
    _, _, t = run(tmp_db, fake_client, tmp_path, cand(), scored(3, prefix="y"), chat_reply())
    assert len(chat_calls(t)) == 3
    _, ctx, t = run(tmp_db, fake_client, tmp_path, cand(), scored(2, "LOW", prefix="z"), chat_reply())
    assert not chat_calls(t) and "rerank" not in ctx.run_flags               # nothing eligible: no flag, no call


def test_cap_cannot_be_raised_by_a_flag(tmp_db, fake_client, tmp_path):
    _, _, t = run(tmp_db, fake_client, tmp_path, cand(), scored(40, prefix="u"), chat_reply(), rerank_top_n=1000)
    assert len(chat_calls(t)) == 30
    _, _, t = run(tmp_db, fake_client, tmp_path, cand(), scored(40, prefix="v"), chat_reply(), rerank_top_n=2)
    assert len(chat_calls(t)) == 2


def test_request_shape_and_identity(tmp_db, fake_client, tmp_path):
    pr = scored(1)[0]
    _, _, t = run(tmp_db, fake_client, tmp_path, cand(), [pr], chat_reply())
    call = chat_calls(t)[0]
    body = call.json
    assert body["model"] == "fake-rerank" and body["stream"] is False and body["options"]["temperature"] == 0
    assert body["format"] == R.SCHEMA and [m["role"] for m in body["messages"]] == ["system", "user"]
    assert call.headers["User-Agent"] == "JobScoutDirect/1.0 (personal job-search tool)"
    assert "Senior Data Engineer" in body["messages"][1]["content"]


# ---- result attached, order kept -------------------------------------------------------------------
def test_result_is_a_reason_and_the_semantic_score_is_unchanged(tmp_db, fake_client, tmp_path):
    prs = scored(3)
    before = [(p.score, p.verdict) for p in prs]
    replies = [chat_reply(90, ["strong pipelines"], ["thin ml"]), chat_reply(40), chat_reply(65)]
    out, _, _ = run(tmp_db, fake_client, tmp_path, cand(), prs, *replies)
    assert [(p.score, p.verdict) for p in out] == before
    reason = next(r for r in out[0].reasons if r["rule"] == "RERANK_FIT")
    assert reason["fit"] == 90 and reason["strengths"] == ["strong pipelines"] and reason["risks"] == ["thin ml"]
    assert reason["private"] is True and reason["cached"] is False and reason["model"] == "fake-rerank"
    assert [p.flags["rerank_fit"] for p in out] == [90, 40, 65]


def test_knockouts_missed_demotes_pass_to_maybe_never_knocks_out(tmp_db, fake_client, tmp_path):
    p_pass, p_maybe = scored(1, "PASS")[0], scored(1, "MAYBE", prefix="m")[0]
    out, ctx, _ = run(tmp_db, fake_client, tmp_path, cand(), [p_pass, p_maybe],
                      chat_reply(30, knockouts_missed=["location is onsite only"]))
    assert p_pass.verdict == "MAYBE" and p_maybe.verdict == "MAYBE"
    assert any(r["rule"] == "RERANK_DEMOTED" for r in p_pass.reasons)
    assert not any(r["rule"] == "RERANK_DEMOTED" for r in p_maybe.reasons)
    assert ctx.cut_counts["rerank.RERANK_DEMOTED"] == 1


# ---- cache ---------------------------------------------------------------------------------------------
def test_results_are_cached_by_model_prompt_and_content(tmp_db, fake_client, tmp_path):
    c = cand()
    prs = scored(3)
    run(tmp_db, fake_client, tmp_path, c, prs, chat_reply(70))
    again = scored(3)
    out, ctx, t = run(tmp_db, fake_client, tmp_path, c, again, chat_reply(10))     # would be fit=10 if it called
    assert not chat_calls(t)
    assert [next(r for r in p.reasons if r["rule"] == "RERANK_FIT")["fit"] for p in out] == [70, 70, 70]
    assert all(next(r for r in p.reasons if r["rule"] == "RERANK_FIT")["cached"] for p in out)
    assert ctx.run_flags["rerank"] == "ok"


def test_cache_misses_when_model_content_or_prompt_changes(tmp_db, fake_client, tmp_path):
    base = scored(1)
    run(tmp_db, fake_client, tmp_path, cand(), base, chat_reply())
    # different model
    other_model = make_candidate(profile_text_path=profile_path(), models={"ollama_host": HOST, "rerank_model": "other-model"})
    _, _, t = run(tmp_db, fake_client, tmp_path, other_model, scored(1), chat_reply())
    assert len(chat_calls(t)) == 1
    # different role content
    changed = scored(1)
    changed[0].role.description = "different text"
    changed[0].role.refresh_hash()
    _, _, t = run(tmp_db, fake_client, tmp_path, cand(), changed, chat_reply())
    assert len(chat_calls(t)) == 1
    # different prompt (skill lists are part of it)
    _, _, t = run(tmp_db, fake_client, tmp_path, cand(skills={"never_claim": ["fakeskill-other"]}), scored(1), chat_reply())
    assert len(chat_calls(t)) == 1


def test_cache_key_parts_are_hashed_not_plain():
    key = R.cache_key("m", "p", "c")
    assert key.startswith("rerank:") and len(key) == len("rerank:") + 64
    assert R.cache_key("m", "p", "c") == key and R.cache_key("m2", "p", "c") != key


# ---- malformed output ----------------------------------------------------------------------------------------
def test_unparseable_output_is_retried_once_then_succeeds(tmp_db, fake_client, tmp_path):
    out, ctx, t = run(tmp_db, fake_client, tmp_path, cand(), scored(1), chat_reply(raw="sorry, I cannot do JSON"), chat_reply(55))
    assert len(chat_calls(t)) == 2 and "Reply with ONLY the JSON" in chat_calls(t)[1].json["messages"][-1]["content"]
    assert next(r for r in out[0].reasons if r["rule"] == "RERANK_FIT")["fit"] == 55
    assert ctx.run_flags["rerank"] == "ok"


def test_unparseable_twice_skips_that_role_and_flags_the_run(tmp_db, fake_client, tmp_path):
    prs = scored(2)
    out, ctx, t = run(tmp_db, fake_client, tmp_path, cand(), prs,
                      chat_reply(raw="nope"), chat_reply(raw="{still not json"), chat_reply(60))
    assert len(chat_calls(t)) == 3
    assert not any(r["rule"] == "RERANK_FIT" for r in out[0].reasons)           # skipped, order kept
    assert any(r["rule"] == "RERANK_FIT" for r in out[1].reasons)
    assert ctx.cut_counts["rerank.unparseable"] == 1
    assert ctx.run_flags["rerank"] == "partial"
    assert ctx.degraded and ctx.degraded[0].startswith("rerank: rerank=partial")


def test_everything_unparseable_is_skipped(tmp_db, fake_client, tmp_path):
    out, ctx, _ = run(tmp_db, fake_client, tmp_path, cand(), scored(2), chat_reply(raw="nope"))
    assert ctx.run_flags["rerank"] == "skipped" and ctx.cut_counts["rerank.unparseable"] == 2
    assert all(p.verdict == "PASS" for p in out)


@pytest.mark.parametrize(
    "content,expected_fit",
    [
        ('{"fit": 80, "strengths": ["a"], "risks": [], "knockouts_missed": []}', 80),
        ('```json\n{"fit": 80, "strengths": ["a"], "risks": [], "knockouts_missed": []}\n```', 80),
        ('Here you go: {"fit": 12.6, "strengths": [], "risks": ["r"], "knockouts_missed": []} thanks', 13),
        ('{"fit": "70", "strengths": ["a"]}', 70),                             # missing lists default to empty
        ('{"fit": 100, "strengths": [], "risks": [], "knockouts_missed": []}', 100),
        ('{"fit": 0, "strengths": [], "risks": [], "knockouts_missed": []}', 0),
        ('{"fit": 101, "strengths": []}', None),                              # out of range
        ('{"fit": -1, "strengths": []}', None),
        ('{"fit": true, "strengths": []}', None),
        ('{"strengths": []}', None),                                          # no fit
        ('{"fit": 50, "strengths": "not a list"}', None),
        ('{"fit": 50, "strengths": [1, 2]}', None),
        ('[1, 2, 3]', None),
        ('', None),
        (None, None),
    ],
)
def test_parse_result(content, expected_fit):
    res = parse_result(content)
    assert (res["fit"] if res else None) == expected_fit


def test_parse_result_clips_lists():
    res = parse_result(json.dumps({"fit": 1, "strengths": [f"s{i}" for i in range(20)], "risks": ["x" * 1000],
                                   "knockouts_missed": []}))
    assert len(res["strengths"]) == R.MAX_ITEMS and len(res["risks"][0]) == R.MAX_ITEM_CHARS


# ---- timeout / unavailable ----------------------------------------------------------------------------------------
def test_timeout_keeps_semantic_order_and_sets_skipped(tmp_db, fake_client, tmp_path):
    prs = scored(5)
    before = [(p.url, p.score, p.verdict, list(p.reasons)) for p in prs]
    out, ctx, t = run(tmp_db, fake_client, tmp_path, cand(), prs, timeout_reply())
    assert [(p.url, p.score, p.verdict, p.reasons) for p in out] == before
    assert ctx.run_flags["rerank"] == "skipped"
    assert ctx.degraded == ["rerank: rerank=skipped (ollama timed out; semantic order kept)"]
    assert len(chat_calls(t)) == 1                                            # breaker: no request per role


def test_ollama_unreachable_is_skipped(tmp_db, fake_client, tmp_path):
    _, ctx, t = run(tmp_db, fake_client, tmp_path, cand(), scored(4), error_reply())
    assert ctx.run_flags["rerank"] == "skipped" and len(chat_calls(t)) == 1 and "unreachable" in ctx.degraded[0]


def test_model_not_pulled_is_skipped(tmp_db, fake_client, tmp_path):
    _, ctx, t = run(tmp_db, fake_client, tmp_path, cand(), scored(4), Reply(status=404, json={"error": "model not found"}))
    assert ctx.run_flags["rerank"] == "skipped" and len(chat_calls(t)) == 1 and "HTTP 404" in ctx.degraded[0]


def test_timeout_midway_is_partial(tmp_db, fake_client, tmp_path):
    prs = scored(4)
    out, ctx, _ = run(tmp_db, fake_client, tmp_path, cand(), prs, chat_reply(66), chat_reply(67), timeout_reply())
    assert [any(r["rule"] == "RERANK_FIT" for r in p.reasons) for p in out] == [True, True, False, False]
    assert ctx.run_flags["rerank"] == "partial" and "2 of 4 reranked" in ctx.degraded[0]


def test_http_error_midway_skips_only_that_role(tmp_db, fake_client, tmp_path):
    prs = scored(3)
    out, ctx, _ = run(tmp_db, fake_client, tmp_path, cand(), prs, chat_reply(66), Reply(status=500, json={}), chat_reply(68))
    assert [any(r["rule"] == "RERANK_FIT" for r in p.reasons) for p in out] == [True, False, True]
    assert ctx.cut_counts["rerank.request_failed"] == 1 and ctx.run_flags["rerank"] == "partial"


def test_stage_deadline(tmp_db, fake_client, tmp_path):
    ticks = iter(range(0, 1000, 10))
    out, ctx, t = run(tmp_db, fake_client, tmp_path, cand(), scored(10), chat_reply(),
                      monotonic=lambda: next(ticks), rerank_deadline=25)
    assert 1 <= len(chat_calls(t)) <= 3 and ctx.run_flags["rerank"] == "partial" and "deadline" in ctx.degraded[0]


def test_no_profile_text_means_no_rerank(tmp_db, fake_client, tmp_path):
    c = make_candidate(models={"ollama_host": HOST})
    out, ctx, t = run(tmp_db, fake_client, tmp_path, c, scored(3), chat_reply())
    assert not chat_calls(t) and ctx.run_flags["rerank"] == "skipped" and "profile text missing" in ctx.degraded[0]


def test_real_local_client_is_constructed_lazily_and_politely(tmp_db, fake_client):
    http = OllamaHTTP("http://127.0.0.1:1/")
    assert http._client is None and http.host == "http://127.0.0.1:1"
    c = http.client
    assert c.respect_robots is False and c.max_attempts == 1 and c.cache_enabled is False and c.min_interval == 0.0


# ---- never_claim -----------------------------------------------------------------------------------------------------------
def test_never_claim_strengths_are_stripped(tmp_db, fake_client, tmp_path):
    pr = scored(1)[0]
    strengths = ["Deep Fakeskill-Never experience", "builds fakeskill-a pipelines", "fakeskill-neverland is fine",
                 "FAKESKILL-NEVER expert", "knows fakeskill-gap well"]
    out, ctx, _ = run(tmp_db, fake_client, tmp_path, cand(), [pr], chat_reply(88, strengths, risks=["lacks fakeskill-never"]))
    reason = next(r for r in out[0].reasons if r["rule"] == "RERANK_FIT")
    # case-insensitive whole-word match; "fakeskill-neverland" is a different word; hard gaps are stripped too
    assert reason["strengths"] == ["builds fakeskill-a pipelines", "fakeskill-neverland is fine"]
    assert reason["risks"] == ["lacks fakeskill-never"]                         # risks may name it
    assert ctx.cut_counts["rerank.never_claim_stripped"] == 3


def test_strip_forbidden_claims_unit():
    kept, n = strip_forbidden_claims(["uses C++ daily", "knows C", "fine"], ["c++"])
    assert kept == ["knows C", "fine"] and n == 1
    assert strip_forbidden_claims(["x"], []) == (["x"], 0)
    assert strip_forbidden_claims([], ["x"]) == ([], 0)


def test_cached_result_is_stripped_again_on_read(tmp_db, fake_client, tmp_path):
    # the cache stores the model's raw (validated) answer; stripping always happens on the way out
    c = cand()
    run(tmp_db, fake_client, tmp_path, c, scored(1), chat_reply(50, ["fakeskill-never wizard", "ok"]))
    out, _, t = run(tmp_db, fake_client, tmp_path, c, scored(1), chat_reply())
    assert not chat_calls(t)
    assert next(r for r in out[0].reasons if r["rule"] == "RERANK_FIT")["strengths"] == ["ok"]


def test_prompt_contains_profile_but_it_never_reaches_reasons_or_flags(tmp_db, fake_client, tmp_path):
    out, ctx, t = run(tmp_db, fake_client, tmp_path, cand(), scored(1), chat_reply(50))
    user = chat_calls(t)[0].json["messages"][1]["content"]
    assert "Synthetic test profile" in user                                     # the model sees it ...
    blob = repr(out[0].reasons) + repr(ctx.degraded)
    assert "Synthetic test profile" not in blob                                  # ... the stored reasons do not carry it
