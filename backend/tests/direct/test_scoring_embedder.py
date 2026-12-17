"""Embedders: one interface, deterministic hash fallback, fakes for fastembed / ollama (no network)."""

import math
import sys
import types

import pytest

from direct.scoring.embedder import (
    Embedder, EmbedderUnavailable, FastEmbedEmbedder, HashEmbedder, OllamaEmbedder, SentenceTransformersEmbedder,
    build_embedder, cosine, make_embedder,
)
from direct.scoring.ollama import OllamaHTTP
from direct.testing import Reply, make_candidate

from .test_scoring_support import make_ctx, ollama_client


def norm(v):
    return math.sqrt(sum(x * x for x in v))


# ---- one interface --------------------------------------------------------------------
@pytest.mark.parametrize("cls", [HashEmbedder, FastEmbedEmbedder, SentenceTransformersEmbedder, OllamaEmbedder])
def test_all_backends_implement_the_interface(cls):
    assert issubclass(cls, Embedder)
    assert callable(cls.embed) and callable(cls.calibrate)


def test_model_ids_are_distinct_per_backend():
    ids = {HashEmbedder().model_id, FastEmbedEmbedder().model_id, SentenceTransformersEmbedder().model_id,
           OllamaEmbedder(OllamaHTTP("http://x"), "nomic-embed-text").model_id}
    assert len(ids) == 4
    assert FastEmbedEmbedder().model_id == "BAAI/bge-small-en-v1.5"
    assert OllamaEmbedder(OllamaHTTP("http://x")).model_id == "ollama:nomic-embed-text"


# ---- hash embedder -----------------------------------------------------------------------
def test_hash_embedder_is_deterministic_and_unit_length():
    a, b = HashEmbedder(), HashEmbedder()
    texts = ["Build data pipelines", "Negotiate vendor contracts", ""]
    va, vb = a.embed(texts), b.embed(texts)
    assert va == vb                                                      # same process, two instances
    assert all(len(v) == 256 for v in va)
    assert norm(va[0]) == pytest.approx(1.0) and norm(va[1]) == pytest.approx(1.0)
    assert norm(va[2]) == 0.0                                            # empty text -> zero vector, no crash


def test_hash_embedder_golden_values_are_stable_across_processes():
    # Python's hash() is randomised per process; blake2b feature hashing is not.
    v = HashEmbedder().embed(["data pipelines for analysts"])[0]     # "for" is a stopword
    assert [(i, 1 if x > 0 else -1) for i, x in enumerate(v) if x] == [(12, 1), (18, -1), (46, -1), (53, 1), (234, -1)]
    assert all(abs(abs(x) - 5 ** -0.5) < 1e-9 for x in v if x)


def test_hash_embedder_ranks_related_text_higher():
    e = HashEmbedder()
    q, rel, unrel = e.embed(["batch data pipelines and warehouse tables",
                             "build data pipelines for warehouse tables",
                             "negotiate vendor contracts and supplier budgets"])
    assert cosine(q, rel) > cosine(q, unrel) + 0.2


def test_hash_embedder_is_flagged_degraded_and_calibration_clamps():
    e = HashEmbedder()
    assert e.degraded is True
    lo, hi = e.calibration
    assert e.calibrate(lo - 1) == 0.0 and e.calibrate(hi + 1) == 1.0
    assert e.calibrate((lo + hi) / 2) == pytest.approx(0.5)
    assert e.calibrate(hi) == 1.0


def test_calibration_degenerate_range_falls_back_to_clamped_cosine():
    class Flat(HashEmbedder):
        calibration = (0.5, 0.5)

    assert Flat().calibrate(0.7) == 0.7 and Flat().calibrate(2.0) == 1.0


# ---- fastembed (fake module) -----------------------------------------------------------------
class FakeTextEmbedding:
    instances = []

    def __init__(self, model_name):
        self.model_name = model_name
        FakeTextEmbedding.instances.append(self)

    def embed(self, texts, batch_size=32):
        for t in texts:
            yield [float(len(t)), 1.0, 0.0]


def test_fastembed_path_with_a_fake_runtime(monkeypatch):
    FakeTextEmbedding.instances.clear()
    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=FakeTextEmbedding))
    e = FastEmbedEmbedder("fake/model")
    vecs = e.embed(["abc", "abcdef"])
    assert len(vecs) == 2 and all(norm(v) == pytest.approx(1.0) for v in vecs)
    e.embed(["x"])
    assert len(FakeTextEmbedding.instances) == 1 and FakeTextEmbedding.instances[0].model_name == "fake/model"
    assert e.degraded is False


def test_fastembed_runtime_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "fastembed", None)           # import raises ImportError
    with pytest.raises(EmbedderUnavailable, match="not installed"):
        FastEmbedEmbedder().embed(["x"])


def test_fastembed_model_load_failure_is_unavailable_not_a_crash(monkeypatch):
    class Boom:
        def __init__(self, model_name):
            raise OSError("cannot download")

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=Boom))
    with pytest.raises(EmbedderUnavailable, match="could not load"):
        FastEmbedEmbedder().embed(["x"])


def test_sentence_transformers_fake_and_missing(monkeypatch):
    class FakeST:
        def __init__(self, name):
            self.name = name

        def encode(self, texts, batch_size=32, normalize_embeddings=True):
            return [[3.0, 4.0] for _ in texts]

    monkeypatch.setitem(sys.modules, "sentence_transformers", types.SimpleNamespace(SentenceTransformer=FakeST))
    vecs = SentenceTransformersEmbedder("m").embed(["a"])
    assert vecs == [[0.6, 0.8]]
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(EmbedderUnavailable):
        SentenceTransformersEmbedder("m").embed(["a"])


# ---- ollama (fake transport) -----------------------------------------------------------------------
def embed_reply(n, dim=3):
    return Reply(json={"embeddings": [[1.0] + [0.0] * (dim - 1)] * n})


def test_ollama_embedder_batches_and_normalises(tmp_path):
    client, transport = ollama_client(tmp_path, embed=[embed_reply(2), embed_reply(1)])
    emb = OllamaEmbedder(OllamaHTTP("http://ollama.test:11434", client), "nomic-embed-text", batch_size=2)
    vecs = emb.embed(["a", "b", "c"])
    assert len(vecs) == 3 and vecs[0] == [1.0, 0.0, 0.0]
    calls = transport.data_calls()
    assert [c.json["input"] for c in calls] == [["a", "b"], ["c"]]
    assert calls[0].json["model"] == "nomic-embed-text"
    assert calls[0].headers["User-Agent"] == "JobScoutDirect/1.0 (personal job-search tool)"


@pytest.mark.parametrize(
    "reply",
    [Reply(status=404, json={"error": "model not found"}), Reply(json={"embeddings": []}), Reply(json={"nope": 1}),
     Reply(status=200, text="not json"), Reply(json=[1, 2])],
)
def test_ollama_embedder_bad_answers_are_unavailable(tmp_path, reply):
    client, _ = ollama_client(tmp_path, embed=reply)
    emb = OllamaEmbedder(OllamaHTTP("http://ollama.test:11434", client))
    with pytest.raises(EmbedderUnavailable):
        emb.embed(["a"])


def test_ollama_down_opens_the_breaker_after_one_request(tmp_path):
    from direct.testing import error_reply

    client, transport = ollama_client(tmp_path, embed=error_reply())
    http = OllamaHTTP("http://ollama.test:11434", client)
    emb = OllamaEmbedder(http)
    for _ in range(3):
        with pytest.raises(EmbedderUnavailable):
            emb.embed(["a"])
    assert len(transport.data_calls()) == 1 and http.down


# ---- selection -----------------------------------------------------------------------------------------
def test_make_embedder_follows_candidate_models(tmp_path):
    ctx = make_ctx(None, None, make_candidate(), ollama_client=ollama_client(tmp_path)[0])
    for kind, cls in [("fastembed", FastEmbedEmbedder), ("sentence-transformers", SentenceTransformersEmbedder),
                      ("ollama", OllamaEmbedder), ("none", HashEmbedder)]:
        cand = make_candidate(models={"embedder": kind, "ollama_host": "http://ollama.test:11434"})
        assert isinstance(make_embedder(cand.models, ctx), cls)


def test_ollama_model_name_defaults_to_nomic_for_hf_style_names(tmp_path):
    ctx = make_ctx(None, None, make_candidate(), ollama_client=ollama_client(tmp_path)[0])
    hf = make_candidate(models={"embedder": "ollama", "embedder_name": "BAAI/bge-small-en-v1.5"})
    tag = make_candidate(models={"embedder": "ollama", "embedder_name": "mxbai-embed-large"})
    assert make_embedder(hf.models, ctx).model_id == "ollama:nomic-embed-text"
    assert make_embedder(tag.models, ctx).model_id == "ollama:mxbai-embed-large"


def test_build_embedder_reports_why_it_is_the_hash_fallback():
    ctx = make_ctx(None, None, make_candidate())              # synthetic profile: models.embedder == "none"
    emb, why = build_embedder(ctx)
    assert isinstance(emb, HashEmbedder) and why
    injected = HashEmbedder(dim=8)
    ctx = make_ctx(None, None, make_candidate(), embedder=injected)
    assert build_embedder(ctx) == (injected, None)


def test_import_direct_scoring_never_needs_optional_dependencies():
    import subprocess

    code = (
        "import sys\n"
        "for m in ('fastembed','sentence_transformers','sqlite_vec','psycopg','pgvector','numpy'):\n"
        "    sys.modules[m] = None\n"
        "import direct, direct.scoring, direct.scoring.embedder, direct.scoring.vecstore, direct.scoring.ollama\n"
        "import direct.stages.knockouts, direct.stages.semantic, direct.stages.rerank\n"
        "print('ok')\n"
    )
    import os
    backend = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    out = subprocess.run([sys.executable, "-c", code], cwd=backend, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "ok", out.stderr


# ---- non-ASCII text must not collapse to the zero vector (regression) ---------------------------
def test_hash_embedder_non_ascii_text_is_not_a_zero_vector_and_is_deterministic():
    emb = HashEmbedder()
    a, b, c = emb.embed(["データエンジニア 東京", "データエンジニア 東京", "機械学習 大阪"])
    assert any(a) and a == b
    assert sum(x * x for x in a) == pytest.approx(1.0)
    assert sum(x * y for x, y in zip(a, c)) < 0.9            # different text, different vector
    mixed = emb.embed(["Senior データエンジニア"])[0]
    assert sum(x * y for x, y in zip(mixed, a)) > 0           # shares the non-ASCII n-grams


def test_hash_embedder_ascii_vectors_unchanged_and_symbol_only_is_zero():
    emb = HashEmbedder()
    assert emb.embed(["---"])[0] == [0.0] * emb.dim
    assert any(emb.embed(["python spark"])[0])
