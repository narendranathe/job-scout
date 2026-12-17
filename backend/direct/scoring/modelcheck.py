"""``check-models``: do the configured open-source model paths actually work here?

Two components are probed, each only when configured (``Candidate.models``):

* the embedder (fastembed / sentence-transformers / Ollama): load it, embed a
  fixed sanity set (3 related and 3 unrelated text pairs), report vector
  dimension, latency, the cosines, whether every related pair scores above every
  unrelated pair (``ordering_ok``) and the degraded flags the sweep would set;
* the Ollama rerank model: probe the host (``POST /api/show``) to see that the
  daemon answers and the model is pulled.  No chat request is made.

Pure logic with injectable embedder / Ollama wrapper / clock so tests run
offline with fakes (R7).  The sanity texts are generic job-title phrases; there
is no candidate data in here (R5).
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from direct.scoring.embedder import Embedder, EmbedderUnavailable, HashEmbedder, cosine, make_embedder
from direct.scoring.ollama import OllamaDown, OllamaError, OllamaHTTP

RELATED_PAIRS = (
    ("Senior data engineer building batch and streaming pipelines with Spark and Airflow",
     "Data pipeline engineer: ETL jobs, Spark, workflow orchestration"),
    ("Machine learning engineer deploying models to production",
     "ML engineer who trains, serves and monitors machine learning models"),
    ("Analytics engineer writing SQL models in a data warehouse",
     "Build SQL transformations and warehouse tables for analysts"),
)
UNRELATED_PAIRS = (
    ("Senior data engineer building batch and streaming pipelines with Spark and Airflow",
     "Pastry chef baking sourdough bread and croissants every morning"),
    ("Machine learning engineer deploying models to production",
     "Registered nurse providing patient care on the night shift"),
    ("Analytics engineer writing SQL models in a data warehouse",
     "Commercial truck driver delivering freight across the region"),
)
SANITY_TEXTS = tuple(t for pair in RELATED_PAIRS + UNRELATED_PAIRS for t in pair)

OK, UNUSABLE, BAD_ORDERING, NOT_CONFIGURED, SKIPPED = "ok", "unusable", "bad_ordering", "not_configured", "skipped"
FAILING = (UNUSABLE, BAD_ORDERING)


@dataclass
class ComponentResult:
    name: str                       # "embedder" | "rerank"
    status: str
    detail: str = ""
    backend: str = ""
    model_id: str = ""
    dimension: Optional[int] = None
    load_ms: Optional[float] = None     # first call (includes any model load / download)
    latency_ms: Optional[float] = None  # the 12-text sanity batch once warm
    related: list = field(default_factory=list)      # cosines of the related pairs
    unrelated: list = field(default_factory=list)    # cosines of the unrelated pairs
    calibrated_related: list = field(default_factory=list)    # through the embedder's current calibration
    calibrated_unrelated: list = field(default_factory=list)
    ordering_ok: Optional[bool] = None
    degraded: list = field(default_factory=list)     # coverage flags a sweep would record right now

    @property
    def failed(self) -> bool:
        return self.status in FAILING

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class ModelCheckReport:
    components: list = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return 1 if any(c.failed for c in self.components) else 0

    @property
    def degraded(self) -> list:
        return [d for c in self.components for d in c.degraded]

    def to_dict(self) -> dict:
        return {"exit_code": self.exit_code, "degraded": self.degraded,
                "components": [c.to_dict() for c in self.components]}

    def format(self) -> str:
        lines: list[str] = []
        for c in self.components:
            lines.append(f"{c.name:<9}: {c.status.upper()}" + (f" - {c.detail}" if c.detail else ""))
            if c.model_id:
                lines.append(f"           model {c.model_id} (backend {c.backend})")
            if c.dimension is not None:
                lines.append(f"           dimension {c.dimension}, first call {_ms(c.load_ms)}, "
                             f"{len(SANITY_TEXTS)}-text batch {_ms(c.latency_ms)}")
            if c.related or c.unrelated:
                lines.append("           related cosines   " + " ".join(f"{v:.3f}" for v in c.related))
                lines.append("           unrelated cosines " + " ".join(f"{v:.3f}" for v in c.unrelated))
                lines.append(f"           ordering (every related > every unrelated): {'ok' if c.ordering_ok else 'FAILED'}")
            for d in c.degraded:
                lines.append(f"           would be flagged degraded: {d}")
        lines.append("result   : " + ("all configured models usable" if self.exit_code == 0
                                      else "a configured model is unusable (exit 1)"))
        return "\n".join(lines)


def _ms(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.0f} ms"


def _pairs_cosines(vectors: list, offset: int, n: int) -> list:
    return [round(cosine(vectors[offset + 2 * i], vectors[offset + 2 * i + 1]), 4) for i in range(n)]


def sanity(embedder: Embedder, clock: Callable[[], float] = time.perf_counter) -> dict:
    """Embed the sanity set; raises :class:`EmbedderUnavailable`."""
    t0 = clock()
    embedder.embed([SANITY_TEXTS[0]])
    load_ms = (clock() - t0) * 1000.0
    t1 = clock()
    vectors = embedder.embed(list(SANITY_TEXTS))
    latency_ms = (clock() - t1) * 1000.0
    if len(vectors) != len(SANITY_TEXTS):
        raise EmbedderUnavailable("embedder returned the wrong number of vectors")
    dims = {len(v) for v in vectors}
    if len(dims) != 1 or 0 in dims or any(not math.isfinite(x) for v in vectors for x in v):
        raise EmbedderUnavailable("embedder returned vectors of inconsistent size or with non-finite values")
    n = len(RELATED_PAIRS)
    related, unrelated = _pairs_cosines(vectors, 0, n), _pairs_cosines(vectors, 2 * n, n)
    return {"dimension": dims.pop(), "load_ms": load_ms, "latency_ms": latency_ms, "related": related,
            "unrelated": unrelated, "ordering_ok": min(related) > max(unrelated)}


def check_embedder(models: Any, *, embedder: Optional[Embedder] = None, ollama_http: Optional[OllamaHTTP] = None,
                   clock: Callable[[], float] = time.perf_counter) -> ComponentResult:
    kind = getattr(models, "embedder", "none")
    if embedder is None:
        if kind == "none":
            fallback = HashEmbedder()
            res = ComponentResult("embedder", NOT_CONFIGURED, "models.embedder is 'none': the hash fallback is used",
                                  backend=fallback.backend, model_id=fallback.model_id)
            res.degraded = ["semantic: embedder=hash (models.embedder is 'none')"]
            _fill(res, fallback, clock)  # informational only, never a failure
            return res
        embedder = _make(models, ollama_http)
    res = ComponentResult("embedder", OK, backend=embedder.backend, model_id=embedder.model_id)
    try:
        facts = sanity(embedder, clock)
    except EmbedderUnavailable as exc:
        res.status, res.detail = UNUSABLE, str(exc) or "embedder unavailable"
        res.degraded = [f"semantic: embedder=hash ({res.detail})"]
        return res
    _apply_facts(res, embedder, facts)
    if not facts["ordering_ok"]:
        res.status = BAD_ORDERING
        res.detail = "a related pair scored at or below an unrelated pair: do not trust scores from this model"
    if embedder.degraded:
        res.degraded = [f"semantic: embedder={embedder.backend} (stand-in, not a semantic model)"]
    return res


def _make(models: Any, ollama_http: Optional[OllamaHTTP]) -> Embedder:
    if getattr(models, "embedder", "") == "ollama" and ollama_http is not None:
        from direct.scoring.embedder import OllamaEmbedder, _ollama_model_name

        return OllamaEmbedder(ollama_http, _ollama_model_name(getattr(models, "embedder_name", "") or ""))
    return make_embedder(models)


def _apply_facts(res: ComponentResult, embedder: Embedder, facts: dict) -> None:
    res.dimension, res.load_ms, res.latency_ms = facts["dimension"], facts["load_ms"], facts["latency_ms"]
    res.related, res.unrelated, res.ordering_ok = facts["related"], facts["unrelated"], facts["ordering_ok"]
    res.calibrated_related = [round(embedder.calibrate(v), 4) for v in facts["related"]]
    res.calibrated_unrelated = [round(embedder.calibrate(v), 4) for v in facts["unrelated"]]


def _fill(res: ComponentResult, embedder: Embedder, clock) -> None:
    try:
        _apply_facts(res, embedder, sanity(embedder, clock))
    except EmbedderUnavailable:  # pragma: no cover - the hash embedder cannot fail
        pass


def check_rerank(models: Any, *, ollama_http: Optional[OllamaHTTP] = None,
                 clock: Callable[[], float] = time.perf_counter) -> ComponentResult:
    model = (getattr(models, "rerank_model", "") or "").strip()
    if not model:
        return ComponentResult("rerank", NOT_CONFIGURED, "models.rerank_model is empty: rerank is skipped",
                               degraded=["rerank: rerank=skipped (no rerank model configured)"])
    http = ollama_http or OllamaHTTP(models.ollama_host)
    res = ComponentResult("rerank", OK, backend="ollama", model_id=model)
    t0 = clock()
    try:
        http.post_json("/api/show", {"model": model})
    except OllamaDown as exc:
        res.status, res.detail = UNUSABLE, f"{exc} at the configured host"
    except OllamaError as exc:
        missing = "404" in str(exc)
        res.status = UNUSABLE
        res.detail = f"model not pulled (ollama pull {model})" if missing else str(exc)
    else:
        res.detail = "daemon answers and the model is pulled (no rerank request was made)"
    res.load_ms = (clock() - t0) * 1000.0
    if res.status != OK:
        res.degraded = [f"rerank: rerank=skipped ({res.detail})"]
    return res


def run_check(models: Any, *, embedder: Optional[Embedder] = None, ollama_http: Optional[OllamaHTTP] = None,
              skip_embedder: bool = False, skip_rerank: bool = False,
              clock: Callable[[], float] = time.perf_counter) -> ModelCheckReport:
    report = ModelCheckReport()
    if skip_embedder:
        report.components.append(ComponentResult("embedder", SKIPPED, "--skip-embedder"))
    else:
        report.components.append(check_embedder(models, embedder=embedder, ollama_http=ollama_http, clock=clock))
    if skip_rerank:
        report.components.append(ComponentResult("rerank", SKIPPED, "--skip-rerank"))
    else:
        report.components.append(check_rerank(models, ollama_http=ollama_http, clock=clock))
    return report
