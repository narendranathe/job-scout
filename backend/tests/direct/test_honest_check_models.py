"""PRD #158 slice 3: ``python -m direct check-models`` (offline, with fakes) and the opt-in real-model test."""

import json

import pytest

from direct.cli import main
from direct.http import PoliteClient
from direct.scoring import modelcheck
from direct.scoring.embedder import Embedder, EmbedderUnavailable, HashEmbedder, OllamaEmbedder
from direct.scoring.ollama import OllamaHTTP
from direct.testing import FakeClock, FakeTransport, Reply, SYNTHETIC_CANDIDATE, make_candidate

HOST = "http://ollama.test:11434"


class TopicEmbedder(Embedder):
    """Texts sharing a topic word get the same direction: related pairs score 1.0, others 0.0."""

    backend = "scripted"
    model_id = "scripted:topic"
    degraded = False
    calibration = (0.0, 1.0)

    def embed(self, texts):
        out = []
        for t in texts:
            low = t.lower()
            if any(w in low for w in ("spark", "pipeline", "etl")):
                v = [1.0, 0.0, 0.0]
            elif any(w in low for w in ("machine learning", "ml engineer")):
                v = [0.0, 1.0, 0.0]
            elif any(w in low for w in ("sql", "warehouse")):
                v = [0.0, 0.0, 1.0]
            else:
                v = [0.577, 0.577, 0.577]
            out.append(v)
        return out


class InvertedEmbedder(Embedder):
    """Broken model: positions of the 12-text sanity set are mapped so related pairs are orthogonal and
    unrelated pairs identical (the warm-up call with one text gets a fixed vector)."""

    backend = "scripted"
    model_id = "scripted:inverted"
    degraded = False

    def embed(self, texts):
        if len(texts) != 12:
            return [[1.0, 0.0] for _ in texts]
        return [[1.0, 0.0] if (i % 2 == 0 or i >= 6) else [0.0, 1.0] for i in range(12)]


class Down(Embedder):
    backend = "fastembed"
    model_id = "BAAI/bge-small-en-v1.5"

    def embed(self, texts):
        raise EmbedderUnavailable("fastembed is not installed")


def ticking_clock():
    state = {"t": 0.0}

    def clock():
        state["t"] += 0.010
        return state["t"]

    return clock


def ollama(tmp_path, *replies, pattern=f"{HOST}/api/show"):
    transport = FakeTransport()
    if replies:
        transport.add("POST", pattern, *replies)
    client = PoliteClient(transport, FakeClock(), cache_dir=tmp_path / "c", cache=False, respect_robots=False,
                          min_interval=0.0, max_attempts=1)
    return OllamaHTTP(HOST, client=client), transport


def models(**kw):
    return make_candidate(models={"embedder": "fastembed", "rerank_model": "fake-rerank", "ollama_host": HOST, **kw}).models


# ------------------------------------------------------------------ embedder


def test_working_embedder_reports_dimension_latency_ordering_and_no_flags():
    res = modelcheck.check_embedder(models(), embedder=TopicEmbedder(), clock=ticking_clock())
    assert res.status == "ok" and res.dimension == 3 and res.ordering_ok is True
    assert res.related == [1.0, 1.0, 1.0] and max(res.unrelated) < 1.0
    assert res.latency_ms == pytest.approx(10.0) and res.load_ms == pytest.approx(10.0)
    assert res.degraded == [] and res.model_id == "scripted:topic"
    assert len(res.calibrated_related) == 3


def test_unusable_embedder_names_the_flag_a_sweep_would_set():
    res = modelcheck.check_embedder(models(), embedder=Down())
    assert res.status == "unusable" and res.failed
    assert res.degraded == ["semantic: embedder=hash (fastembed is not installed)"]


def test_a_model_that_inverts_the_ordering_fails_the_check():
    res = modelcheck.check_embedder(models(), embedder=InvertedEmbedder())
    assert res.status == "bad_ordering" and res.ordering_ok is False and res.failed


def test_embedder_none_is_not_configured_and_not_a_failure():
    res = modelcheck.check_embedder(make_candidate().models)  # synthetic candidate: embedder "none"
    assert res.status == "not_configured" and not res.failed
    assert res.degraded and res.degraded[0].startswith("semantic: embedder=hash")
    assert res.backend == HashEmbedder().backend and res.dimension == HashEmbedder().dim


def test_ollama_embedder_path_goes_through_the_polite_client(tmp_path):
    def embed_reply(call):
        n = len(call.json["input"])
        return Reply(json={"embeddings": [[1.0, 0.0] if i % 2 == 0 else [0.0, 1.0] for i in range(n)]})

    http, transport = ollama(tmp_path, embed_reply, pattern=f"{HOST}/api/embed")
    m = make_candidate(models={"embedder": "ollama", "embedder_name": "nomic-embed-text", "ollama_host": HOST}).models
    res = modelcheck.check_embedder(m, ollama_http=http, clock=ticking_clock())
    assert res.backend == "ollama" and res.model_id == "ollama:nomic-embed-text" and res.dimension == 2
    assert all(c.path == "/api/embed" for c in transport.data_calls())
    # even/odd vectors make every pair orthogonal: the ordering check must catch a useless model
    assert res.status == "bad_ordering"


def test_missing_ollama_is_unusable_for_an_ollama_embedder(tmp_path):
    from direct.http import TransportError

    http2, _ = ollama(tmp_path, Reply(exc=TransportError("refused")), pattern=f"{HOST}/api/embed")
    m = make_candidate(models={"embedder": "ollama", "ollama_host": HOST}).models
    res = modelcheck.check_embedder(m, ollama_http=http2)
    assert res.status == "unusable" and "ollama" in res.degraded[0]


# ------------------------------------------------------------------ rerank


def test_rerank_model_present(tmp_path):
    http, transport = ollama(tmp_path, Reply(json={"details": {}}))
    res = modelcheck.check_rerank(models(), ollama_http=http, clock=ticking_clock())
    assert res.status == "ok" and res.degraded == [] and res.model_id == "fake-rerank"
    (call,) = transport.data_calls()
    assert call.path == "/api/show" and call.json == {"model": "fake-rerank"}


def test_rerank_model_not_pulled_and_daemon_down(tmp_path):
    http, _ = ollama(tmp_path, Reply(status=404, json={"error": "model not found"}))
    res = modelcheck.check_rerank(models(), ollama_http=http)
    assert res.status == "unusable" and "ollama pull fake-rerank" in res.detail
    assert res.degraded == [f"rerank: rerank=skipped ({res.detail})"]
    from direct.http import TransportError

    http2, _ = ollama(tmp_path, Reply(exc=TransportError("refused")))
    down = modelcheck.check_rerank(models(), ollama_http=http2)
    assert down.status == "unusable" and "unreachable" in down.detail


def test_empty_rerank_model_is_not_configured(tmp_path):
    res = modelcheck.check_rerank(models(rerank_model=""))
    assert res.status == "not_configured" and not res.failed


# ------------------------------------------------------------------ report + exit codes


def test_report_exit_code_and_text(tmp_path):
    http, _ = ollama(tmp_path, Reply(json={}))
    good = modelcheck.run_check(models(), embedder=TopicEmbedder(), ollama_http=http)
    assert good.exit_code == 0 and "all configured models usable" in good.format()
    bad = modelcheck.run_check(models(), embedder=Down(), skip_rerank=True)
    assert bad.exit_code == 1 and bad.components[1].status == "skipped"
    text = bad.format()
    assert "UNUSABLE" in text and "would be flagged degraded: semantic: embedder=hash" in text
    json.dumps(bad.to_dict())


def write_candidate(tmp_path, **model_overrides):
    data = json.loads(json.dumps(SYNTHETIC_CANDIDATE))
    data["models"].update(model_overrides)
    path = tmp_path / "cand.json"
    path.write_text(json.dumps(data), "utf-8")
    return str(path)


def test_cli_exit_zero_when_nothing_is_configured(tmp_path, capsys):
    path = write_candidate(tmp_path, embedder="none", rerank_model="")
    assert main(["check-models", "--candidate", path]) == 0
    out = capsys.readouterr().out
    assert "NOT_CONFIGURED" in out and "all configured models usable" in out


def test_cli_exit_one_when_a_configured_model_is_unusable(tmp_path, monkeypatch, capsys):
    import direct.scoring.embedder as emb

    real_import = emb.importlib.import_module

    def blocked(name, *a, **k):
        if name == "fastembed":
            raise ImportError("blocked for the test")
        return real_import(name, *a, **k)

    monkeypatch.setattr(emb.importlib, "import_module", blocked)
    path = write_candidate(tmp_path, embedder="fastembed", embedder_name="BAAI/bge-small-en-v1.5")
    assert main(["check-models", "--candidate", path, "--skip-rerank", "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["exit_code"] == 1 and data["components"][0]["status"] == "unusable"
    assert data["degraded"] == ["semantic: embedder=hash (fastembed is not installed)"]


def test_cli_exit_zero_with_a_working_fake_and_two_for_a_bad_candidate(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(modelcheck, "make_embedder", lambda m, ctx=None: TopicEmbedder())
    path = write_candidate(tmp_path, embedder="fastembed")
    assert main(["check-models", "--candidate", path, "--skip-rerank"]) == 0
    assert "ordering (every related > every unrelated): ok" in capsys.readouterr().out
    assert main(["check-models", "--candidate", str(tmp_path / "missing.json")]) == 2


def test_offline_flag_sets_hf_hub_offline(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    path = write_candidate(tmp_path, embedder="none", rerank_model="")
    assert main(["check-models", "--candidate", path, "--offline"]) == 0
    import os

    assert os.environ["HF_HUB_OFFLINE"] == "1"
    monkeypatch.delenv("HF_HUB_OFFLINE")


# ------------------------------------------------------------------ opt-in real model (never in CI)


@pytest.mark.real_models
def test_real_fastembed_bge_small_orders_the_sanity_set(request, monkeypatch):
    """Runs only with ``pytest -m real_models`` on a machine with fastembed and the model files."""
    if "real_models" not in (request.config.getoption("markexpr") or ""):
        pytest.skip("real-model test: select it with -m real_models")
    pytest.importorskip("fastembed")
    monkeypatch.undo()  # lift the autouse offline guards: this opt-in test may download the model
    res = modelcheck.check_embedder(make_candidate(models={"embedder": "fastembed", "embedder_name": "BAAI/bge-small-en-v1.5"}).models)
    assert res.status == "ok", res.detail
    assert res.dimension == 384 and res.ordering_ok is True


def test_docs_describe_the_offline_path():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[3] / "docs" / "direct-sourcing.md").read_text("utf-8")
    section = text[text.index("## Honest scoring (PRD #158)"):]
    for needle in ("FASTEMBED_CACHE_PATH", "check-models --offline", "HF_HUB_OFFLINE", "-m real_models"):
        assert needle in section
