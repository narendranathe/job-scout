"""semantic stage (order 30): verdict policy, degradation flags, embedding cache."""

import sys

import pytest

from direct import store
from direct.models import NormalizedRole, Target, unpack_embedding
from direct.pipeline import run_sweep
from direct.scoring.embedder import Embedder, HashEmbedder
from direct.stages.knockouts import KnockoutsDescStage, KnockoutsTitleStage
from direct.stages.semantic import SemanticStage
from direct.testing import make_candidate

from .test_scoring_support import NOW, FixedCollector, make_ctx, make_pr, ollama_client, profile_path


class ScriptedEmbedder(Embedder):
    """Keyword -> fixed 2-d vector, so cosines are exactly what the test says."""

    backend = "scripted"
    model_id = "scripted:v1"
    degraded = False
    calibration = (0.0, 1.0)

    def __init__(self, model_id=None):
        if model_id:
            self.model_id = model_id
        self.calls = []

    def embed(self, texts):
        self.calls.append(list(texts))
        out = []
        for t in texts:
            low = t.lower()
            if "halfmatch" in low:
                out.append([0.6, 0.8])
            elif "match" in low:
                out.append([1.0, 0.0])
            else:
                out.append([0.0, 1.0])
        return out

    @property
    def n_texts(self):
        return sum(len(c) for c in self.calls)


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / "profile.txt"
    path.write_text("match match match", "utf-8")
    return str(path)


def pr_kw(title, kw, **extra):
    """A role whose title chunk, location and description all carry the keyword ``kw``."""
    return make_pr(title, location=kw, description=kw, **extra)


def cand(profile, **kw):
    kw.setdefault("thresholds", {"pass": 0.6, "lane_floor": 0.3})
    return make_candidate(profile_text_path=profile, **kw)


def run_stage(tmp_db, fake_client, candidate, prs, **flags):
    ctx = make_ctx(tmp_db, fake_client, candidate, **flags)
    return SemanticStage().apply(ctx, prs), ctx


def test_verdict_policy_pass_maybe_low(tmp_db, fake_client, profile):
    prs = [
        pr_kw("Senior Data Engineer", "match"),                 # cos 1.0 -> PASS
        pr_kw("Senior Data Engineer", "unrelated"),             # lane title, cos 0 -> MAYBE (not dropped)
        pr_kw("Senior Accountant", "unrelated"),                # non-lane, cos 0 -> LOW
        pr_kw("Senior Accountant", "match"),                    # non-lane but a strong score -> PASS
    ]
    out, ctx = run_stage(tmp_db, fake_client, cand(profile), prs, embedder=ScriptedEmbedder())
    assert [p.verdict for p in out] == ["PASS", "MAYBE", "LOW", "PASS"]
    assert all(0.0 <= p.score <= 1.0 for p in out)
    # fixtures carry one-word descriptions, so every role also gets the PRD #158 SEM_TITLE_ONLY marker
    assert [r["rule"] for p in out for r in p.reasons if r["rule"] != "SEM_TITLE_ONLY"] == [
        "SEM_PASS", "SEM_LANE_MAYBE", "SEM_LOW", "SEM_PASS"]
    assert ctx.cut_counts["semantic.SEM_PASS"] == 2 and ctx.cut_counts["semantic.SEM_LANE_MAYBE"] == 1
    assert ctx.cut_counts["semantic.SEM_LOW"] == 1 and not ctx.degraded


def test_lane_role_with_low_semantic_score_is_maybe_and_flags_below_floor(tmp_db, fake_client, profile):
    pr = pr_kw("Staff ML Engineer", "nothing")
    out, _ = run_stage(tmp_db, fake_client, cand(profile), [pr], embedder=ScriptedEmbedder())
    assert out[0].verdict == "MAYBE" and out[0].score == pytest.approx(0.0, abs=0.01)
    reason = out[0].reasons[0]
    assert reason["rule"] == "SEM_LANE_MAYBE" and reason["below_lane_floor"] is True and reason["lane_title"] is True


def test_maybe_between_lane_floor_and_pass_is_not_flagged_low_confidence(tmp_db, fake_client, profile):
    pr = pr_kw("Senior Data Engineer", "halfmatch")                       # cosine 0.6 against the profile
    out, _ = run_stage(tmp_db, fake_client, cand(profile, thresholds={"pass": 0.7, "lane_floor": 0.3}), [pr],
                       embedder=ScriptedEmbedder())
    assert out[0].verdict == "MAYBE" and out[0].reasons[0]["below_lane_floor"] is False
    assert out[0].score == pytest.approx(0.6, abs=1e-3)


def test_threshold_boundary_is_inclusive(tmp_db, fake_client, profile):
    for edge, expected in ((0.6, "PASS"), (0.6001, "MAYBE")):
        p = pr_kw("Senior Data Engineer", "halfmatch")
        out, _ = run_stage(tmp_db, fake_client, cand(profile, thresholds={"pass": edge, "lane_floor": 0.1}), [p],
                           embedder=ScriptedEmbedder())
        assert out[0].verdict == expected, edge


def test_knockout_stays_knockout_and_is_not_embedded(tmp_db, fake_client, profile):
    ko = pr_kw("Senior Data Engineer", "match")
    ko.set_verdict("KNOCKOUT", 0.0, stage="knockouts_title", rule="KO_X", detail="d")
    ok = pr_kw("Senior Data Engineer", "match")
    emb = ScriptedEmbedder()
    out, _ = run_stage(tmp_db, fake_client, cand(profile), [ko, ok], embedder=emb)
    assert out[0].verdict == "KNOCKOUT" and out[0].score == 0.0 and len(out[0].reasons) == 1
    assert out[0].embedding is None and out[1].embedding is not None


def test_embedding_is_stored_unit_length_with_model_id(tmp_db, fake_client, profile):
    pr = pr_kw("Senior Data Engineer", "match")
    out, _ = run_stage(tmp_db, fake_client, cand(profile), [pr], embedder=ScriptedEmbedder("scripted:v9"))
    assert out[0].embedding_model == "scripted:v9"
    vec = unpack_embedding(out[0].embedding)
    assert len(vec) == 2 and sum(x * x for x in vec) == pytest.approx(1.0, abs=1e-5)


# ---- degradation -----------------------------------------------------------------------------------
def test_embedder_none_uses_hash_and_sets_the_degraded_flag(tmp_db, fake_client):
    c = make_candidate(profile_text_path=profile_path())
    pr = make_pr("Senior Data Engineer", description="Build data pipelines for warehouse tables and orchestration.")
    out, ctx = run_stage(tmp_db, fake_client, c, [pr])
    assert out[0].embedding_model == HashEmbedder().model_id
    assert any(d.startswith("semantic: embedder=hash") for d in ctx.degraded)
    assert ctx.run_flags["semantic_embedder"] == "hash"


def test_missing_fastembed_runtime_falls_back_to_hash_with_a_flag(tmp_db, fake_client, monkeypatch):
    monkeypatch.setitem(sys.modules, "fastembed", None)
    c = make_candidate(profile_text_path=profile_path(), models={"embedder": "fastembed"})
    pr = make_pr("Senior Data Engineer", description="Build data pipelines for warehouse tables.")
    out, ctx = run_stage(tmp_db, fake_client, c, [pr])
    assert out[0].verdict in ("PASS", "MAYBE") and out[0].embedding_model.startswith("hash:")
    assert ctx.degraded == ["semantic: embedder=hash (fastembed is not installed)"]


def test_ollama_down_falls_back_to_hash(tmp_db, fake_client, tmp_path):
    from direct.testing import error_reply

    client, transport = ollama_client(tmp_path, embed=error_reply())
    c = make_candidate(profile_text_path=profile_path(),
                       models={"embedder": "ollama", "ollama_host": "http://ollama.test:11434"})
    prs = [make_pr("Senior Data Engineer", description=f"Build data pipelines {i}") for i in range(5)]
    out, ctx = run_stage(tmp_db, fake_client, c, prs, ollama_client=client)
    assert all(p.embedding_model.startswith("hash:") for p in out)
    assert len(transport.data_calls()) == 1                                   # one failed probe, not one per role
    assert any("embedder=hash" in d and "unreachable" in d for d in ctx.degraded)


def test_no_profile_text_runs_lane_only_mode(tmp_db, fake_client):
    c = make_candidate()                                                       # profile_text_path is None
    prs = [make_pr("Senior Data Engineer", description="x"), make_pr("Senior Accountant", description="x"),
           make_pr("Senior Data Engineer", description="y")]
    prs[2].set_verdict("KNOCKOUT", 0.0, stage="knockouts_desc", rule="KO_X", detail="d")
    out, ctx = run_stage(tmp_db, fake_client, c, prs)
    assert [p.verdict for p in out] == ["MAYBE", "LOW", "KNOCKOUT"]
    assert all(p.score in (None, 0.0) for p in out) and out[0].embedding is None
    assert ctx.run_flags["semantic_mode"] == "lane_only"
    assert ctx.degraded == ["semantic: lane-only mode (profile text missing or unreadable)"]
    assert out[0].reasons[0]["rule"] == "SEM_LANE_ONLY"


def test_unreadable_or_empty_profile_is_lane_only_too(tmp_db, fake_client, tmp_path):
    empty = tmp_path / "empty.txt"
    empty.write_text("   \n", "utf-8")
    for path in (str(empty), str(tmp_path / "missing.txt")):
        out, ctx = run_stage(tmp_db, fake_client, make_candidate(profile_text_path=path),
                             [make_pr("Senior Data Engineer", description="x")])
        assert out[0].verdict == "MAYBE" and ctx.run_flags["semantic_mode"] == "lane_only"


def test_profile_text_never_appears_in_flags_or_reasons(tmp_db, fake_client, tmp_path):
    secret = tmp_path / "p.txt"
    secret.write_text("zzz-private-marker match", "utf-8")
    pr = pr_kw("Senior Data Engineer", "match")
    out, ctx = run_stage(tmp_db, fake_client, make_candidate(profile_text_path=str(secret)), [pr], embedder=ScriptedEmbedder())
    blob = repr(out[0].reasons) + repr(ctx.degraded) + repr({k: v for k, v in ctx.run_flags.items() if k != "embedder"})
    assert "zzz-private-marker" not in blob


# ---- cache by content hash / model ----------------------------------------------------------------------
def sweep(tmp_db, fake_client, candidate, roles, **flags):
    return run_sweep(tmp_db, [Target("ExampleCo", "examplehub")], {"examplehub": [FixedCollector(roles)]},
                     [KnockoutsTitleStage(), KnockoutsDescStage(), SemanticStage()], fake_client, candidate, NOW,
                     run_flags=flags)


def one_role(desc="match", url="https://jobs.example.test/cache/1"):
    loc = "match" if "match" in desc else "elsewhere"
    return NormalizedRole(url=url, company="ExampleCo", title="Senior Data Engineer", location=loc,
                          ats="examplehub", description=desc)


def test_embeddings_persist_and_are_reused_while_content_is_unchanged(tmp_db, fake_client, profile):
    c = cand(profile)
    emb = ScriptedEmbedder()
    res = sweep(tmp_db, fake_client, c, [one_role()], embedder=emb)
    first_calls = emb.n_texts
    row = store.get_role(tmp_db, "https://jobs.example.test/cache/1", include_embedding=True)
    assert row["embedding_model"] == "scripted:v1" and row["verdict"] == "PASS" and row["score"] == res.roles[0].score
    stored = row["embedding"]

    emb2 = ScriptedEmbedder()
    sweep(tmp_db, fake_client, c, [one_role()], embedder=emb2)
    # second run embeds only the profile chunk(s), not the role: strictly fewer texts
    assert emb2.n_texts < first_calls and emb2.n_texts == 1
    assert store.get_role(tmp_db, "https://jobs.example.test/cache/1", include_embedding=True)["embedding"] == stored


def test_changed_content_is_re_embedded(tmp_db, fake_client, profile):
    c = cand(profile)
    sweep(tmp_db, fake_client, c, [one_role("match")], embedder=ScriptedEmbedder())
    emb = ScriptedEmbedder()
    sweep(tmp_db, fake_client, c, [one_role("something else entirely")], embedder=emb)
    assert emb.n_texts > 1
    row = store.get_role(tmp_db, "https://jobs.example.test/cache/1")
    assert row["verdict"] == "MAYBE"                                           # new text, new score


def test_model_change_forces_re_embedding(tmp_db, fake_client, profile):
    c = cand(profile)
    sweep(tmp_db, fake_client, c, [one_role()], embedder=ScriptedEmbedder("scripted:v1"))
    emb = ScriptedEmbedder("scripted:v2")
    sweep(tmp_db, fake_client, c, [one_role()], embedder=emb)
    assert emb.n_texts > 1
    assert store.get_role(tmp_db, "https://jobs.example.test/cache/1", include_embedding=True)["embedding_model"] == "scripted:v2"


def test_duplicate_chunks_are_embedded_once_per_run(tmp_db, fake_client, profile):
    boiler = "<p>We are an equal opportunity employer and welcome everyone.</p>"
    roles = [one_role(f"match {boiler}", f"https://jobs.example.test/dup/{i}") for i in range(4)]
    emb = ScriptedEmbedder()
    sweep(tmp_db, fake_client, cand(profile), roles, embedder=emb)
    texts = [t for call in emb.calls for t in call]
    assert len(texts) == len(set(texts))


def test_score_survives_a_sweep_that_stores_everything(tmp_db, fake_client):
    c = make_candidate(profile_text_path=profile_path(), thresholds={"pass": 0.4, "lane_floor": 0.2})
    res = sweep(tmp_db, fake_client, c, [one_role("Build data pipelines and warehouse tables with orchestration.")])
    row = store.get_role(tmp_db, "https://jobs.example.test/cache/1")
    assert row["verdict"] == res.roles[0].verdict and 0 <= row["score"] <= 1
    assert res.coverage["flags"]["degraded"] and "embedder=hash" in res.coverage["flags"]["degraded"][0]


# ---- zero / unscorable vectors must not abort the stage (regression) ------------------------------
@pytest.mark.parametrize("backend", ["sqlite-vec", "bruteforce"])
def test_non_ascii_only_role_under_hash_fallback_is_scored_not_crashing(tmp_db, fake_client, monkeypatch, backend):
    monkeypatch.setenv("DIRECT_VECTOR_BACKEND", backend)
    c = make_candidate(profile_text_path=profile_path())
    prs = [
        make_pr("データエンジニア", location="東京", description="", url="https://jobs.example.test/zero/1"),
        make_pr("Senior Data Engineer", description="Build data pipelines for warehouse tables.",
                url="https://jobs.example.test/zero/2"),
    ]
    out, ctx = run_stage(tmp_db, fake_client, c, prs)
    assert [pr.verdict for pr in out] != ["UNSCORED", "UNSCORED"]
    assert all(pr.verdict != "UNSCORED" for pr in out)
    assert all(pr.score is not None and 0 <= pr.score <= 1 for pr in out)


class ZeroEmbedder(ScriptedEmbedder):
    """Returns the zero vector for texts containing 'zero', NaN for 'nan'."""

    def embed(self, texts):
        out = []
        for t in texts:
            if "zero" in t.lower():
                out.append([0.0, 0.0])
            elif "nan" in t.lower():
                out.append([float("nan"), 0.0])
            else:
                out.append(super().embed([t])[0])
        return out


def test_zero_and_nan_role_vectors_score_zero_and_later_roles_still_scored(tmp_db, fake_client, profile):
    prs = [
        pr_kw("Senior Data Engineer", "zero"),
        pr_kw("Senior Data Engineer", "nan"),
        pr_kw("Senior Data Engineer", "match"),
    ]
    out, ctx = run_stage(tmp_db, fake_client, cand(profile), prs, embedder=ZeroEmbedder())
    # title chunk keeps a non-zero component only for the 'match' role; zero/NaN pooled vectors score 0.0
    assert out[0].score == 0.0 and out[1].score == 0.0
    assert out[2].verdict == "PASS"
    assert out[0].verdict == "MAYBE" and out[1].verdict == "MAYBE"       # lane roles are never dropped
    assert ctx.run_flags["semantic_unscorable_roles"] == 2
    assert out[1].embedding is None                                        # non-finite vector is not persisted


def test_a_failing_vector_search_is_absorbed_per_role(tmp_db, fake_client, profile, monkeypatch):
    from direct.scoring import vecstore as V

    real = V.BruteForceStore.search
    calls = {"n": 0}

    def flaky(self, query, k=5):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TypeError("boom")
        return real(self, query, k)

    monkeypatch.setenv("DIRECT_VECTOR_BACKEND", "bruteforce")
    monkeypatch.setattr(V.BruteForceStore, "search", flaky)
    prs = [pr_kw("Senior Data Engineer", "match"), pr_kw("Senior Data Engineer", "match", url="https://jobs.example.test/x2")]
    out, ctx = run_stage(tmp_db, fake_client, cand(profile), prs, embedder=ScriptedEmbedder())
    assert out[0].score == 0.0 and out[0].verdict == "MAYBE"
    assert out[1].verdict == "PASS"
    assert ctx.run_flags["semantic_search_errors"] == 1
