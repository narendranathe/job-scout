"""Embedders: one interface, three backends (R4: open models only).

* :class:`OllamaEmbedder`   nomic-embed-text (any Ollama embedding model) over
  the local Ollama HTTP API.
* :class:`FastEmbedEmbedder` bge-small-en-v1.5 via fastembed / ONNX (lazy import).
* :class:`SentenceTransformersEmbedder` the same model via sentence-transformers.
* :class:`HashEmbedder`     deterministic pure-Python feature hashing; the
  always-available fallback.  It is NOT a semantic model, so using it sets the
  run flag ``degraded: semantic: embedder=hash (...)``.

Every embedder returns L2-normalised ``list[float]`` vectors and exposes:

``model_id``     exact string stored in ``roles.embedding_model`` (a different
                 id forces re-embedding),
``calibration``  ``(lo, hi)`` cosine range mapped linearly to the 0-1 score
                 (open embedding models have a high baseline cosine for
                 unrelated text, so raw cosine is not directly a fit score).

:func:`build_embedder` picks the backend from ``Candidate.models`` and falls
back to the hash embedder (with a degrade note) when the runtime is missing.
"""

from __future__ import annotations

import hashlib
import importlib
import logging
import math
import re
from abc import ABC, abstractmethod
from typing import Any, Optional, Sequence

from direct.scoring.ollama import OllamaError, OllamaHTTP, get_ollama

log = logging.getLogger(__name__)

DEFAULT_OLLAMA_EMBED_MODEL = "nomic-embed-text"
HASH_DIM = 256


class EmbedderUnavailable(RuntimeError):
    """The embedding runtime or model is missing / unreachable."""


def l2_normalize(vec: Sequence[float]) -> list[float]:
    values = [float(v) for v in vec]
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values] if norm > 0 else values


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Dot product of two unit vectors (cosine similarity); 0.0 on a size mismatch."""
    if len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


class Embedder(ABC):
    backend: str = ""
    model_id: str = ""
    #: True when this is a stand-in for a real semantic model
    degraded: bool = False
    calibration: tuple = (0.35, 0.85)

    @abstractmethod
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Unit vectors for ``texts`` (same order).  Raises EmbedderUnavailable."""

    def calibrate(self, cos: float) -> float:
        """Map a cosine similarity to a 0-1 fit score via ``calibration``."""
        lo, hi = self.calibration
        if hi <= lo:
            return max(0.0, min(1.0, cos))
        return max(0.0, min(1.0, (cos - lo) / (hi - lo)))


# --------------------------------------------------------------------------- #
# Hash embedder
# --------------------------------------------------------------------------- #

_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#.\-]*[a-z0-9+#]|[a-z0-9]")
#: a run of letters/digits containing at least one non-ASCII character (Japanese,
#: Cyrillic, accented Latin ...): split into character n-grams, since such text
#: has no ASCII tokens and CJK scripts have no word separators
_WORD_UNI = re.compile(r"[^\W_]+", re.UNICODE)
_NGRAM = 3
_STOP = frozenset(
    "a an and are as at be by for from has have in is it of on or that the this to we with you your our will "
    "can their they them who what which about into more than also any all such not but if its etc".split()
)


class HashEmbedder(Embedder):
    """Signed feature hashing of unigrams + bigrams (sublinear tf), unit norm.

    Non-ASCII words (e.g. a Japanese posting) contribute character trigrams, so
    only an empty / symbol-only text yields the zero vector.
    Deterministic across processes and platforms (blake2b, no ``hash()``).
    Cosine of two texts approximates their lexical overlap, so the default
    calibration range is lower than for real embedding models.
    """

    backend = "hash"
    degraded = True
    calibration = (0.02, 0.40)

    def __init__(self, dim: int = HASH_DIM) -> None:
        self.dim = int(dim)
        self.model_id = f"hash:v2:d{self.dim}"

    def _features(self, text: str) -> dict:
        tokens = [t for t in _TOKEN.findall((text or "").lower()) if t not in _STOP]
        feats: dict[str, int] = {}
        for tok in tokens:
            feats[tok] = feats.get(tok, 0) + 1
        for a, b in zip(tokens, tokens[1:]):
            key = f"{a} {b}"
            feats[key] = feats.get(key, 0) + 1
        # non-ASCII words would otherwise vanish (a zero vector): character n-grams
        for word in _WORD_UNI.findall((text or "").lower()):
            if word.isascii():
                continue
            grams = [word[i:i + _NGRAM] for i in range(max(1, len(word) - _NGRAM + 1))]
            for gram in grams:
                key = f"\u2063{gram}"  # separator keeps n-grams apart from ASCII tokens
                feats[key] = feats.get(key, 0) + 1
        return feats

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vec = [0.0] * self.dim
            for feat, count in self._features(text).items():
                digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
                h = int.from_bytes(digest, "little")
                idx = h % self.dim
                sign = 1.0 if (h >> 40) & 1 else -1.0
                vec[idx] += sign * (1.0 + math.log(count))
            out.append(l2_normalize(vec))
        return out


# --------------------------------------------------------------------------- #
# fastembed / sentence-transformers (lazy)
# --------------------------------------------------------------------------- #


class FastEmbedEmbedder(Embedder):
    backend = "fastembed"

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5", batch_size: int = 32) -> None:
        self.model_name = model_name
        self.model_id = model_name
        self.batch_size = batch_size
        self._model: Any = None

    def _load(self):
        if self._model is None:
            try:
                module = importlib.import_module("fastembed")
                self._model = module.TextEmbedding(model_name=self.model_name)
            except ImportError as exc:
                raise EmbedderUnavailable("fastembed is not installed") from exc
            except Exception as exc:  # model download blocked, ONNX runtime problem, ...
                raise EmbedderUnavailable(f"fastembed could not load the model ({type(exc).__name__})") from exc
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        model = self._load()
        try:
            return [l2_normalize([float(x) for x in vec]) for vec in model.embed(list(texts), batch_size=self.batch_size)]
        except Exception as exc:  # noqa: BLE001
            raise EmbedderUnavailable(f"fastembed failed ({type(exc).__name__})") from exc


class SentenceTransformersEmbedder(Embedder):
    backend = "sentence-transformers"

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5", batch_size: int = 32) -> None:
        self.model_name = model_name
        self.model_id = f"sentence-transformers:{model_name}"
        self.batch_size = batch_size
        self._model: Any = None

    def _load(self):
        if self._model is None:
            try:
                module = importlib.import_module("sentence_transformers")
                self._model = module.SentenceTransformer(self.model_name)
            except ImportError as exc:
                raise EmbedderUnavailable("sentence-transformers is not installed") from exc
            except Exception as exc:  # noqa: BLE001
                raise EmbedderUnavailable(f"sentence-transformers could not load the model ({type(exc).__name__})") from exc
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        model = self._load()
        try:
            vecs = model.encode(list(texts), batch_size=self.batch_size, normalize_embeddings=True)
            return [l2_normalize([float(x) for x in v]) for v in vecs]
        except Exception as exc:  # noqa: BLE001
            raise EmbedderUnavailable(f"sentence-transformers failed ({type(exc).__name__})") from exc


# --------------------------------------------------------------------------- #
# Ollama
# --------------------------------------------------------------------------- #


class OllamaEmbedder(Embedder):
    backend = "ollama"
    calibration = (0.30, 0.80)

    def __init__(self, http: OllamaHTTP, model: str = DEFAULT_OLLAMA_EMBED_MODEL, batch_size: int = 16) -> None:
        self.http = http
        self.model = model
        self.model_id = f"ollama:{model}"
        self.batch_size = batch_size

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        texts = list(texts)
        out: list[list[float]] = []
        try:
            for i in range(0, len(texts), self.batch_size):
                batch = texts[i:i + self.batch_size]
                data = self.http.post_json("/api/embed", {"model": self.model, "input": batch})
                vecs = data.get("embeddings")
                if not isinstance(vecs, list) or len(vecs) != len(batch):
                    raise EmbedderUnavailable("ollama returned an unexpected embedding payload")
                out.extend(l2_normalize(v) for v in vecs)
        except OllamaError as exc:  # includes OllamaDown
            raise EmbedderUnavailable(str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise EmbedderUnavailable("ollama returned malformed embeddings") from exc
        return out


# --------------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------------- #


def _ollama_model_name(name: str) -> str:
    """``models.embedder_name`` is a HuggingFace id by default; for Ollama use
    the nomic default unless the config names an Ollama-style tag."""
    if not name or "/" in name or "bge" in name.lower():
        return DEFAULT_OLLAMA_EMBED_MODEL
    return name


def make_embedder(models: Any, ctx: Any = None) -> Embedder:
    """The embedder ``Candidate.models`` asks for (no availability probing)."""
    kind = getattr(models, "embedder", "none")
    name = getattr(models, "embedder_name", "") or "BAAI/bge-small-en-v1.5"
    if kind == "fastembed":
        return FastEmbedEmbedder(name)
    if kind == "sentence-transformers":
        return SentenceTransformersEmbedder(name)
    if kind == "ollama":
        host = models.ollama_host
        http = get_ollama(ctx, host) if ctx is not None else OllamaHTTP(host)
        return OllamaEmbedder(http, _ollama_model_name(name))
    return HashEmbedder()


def build_embedder(ctx: Any) -> tuple[Embedder, Optional[str]]:
    """Embedder for this run and, when it is a fallback, the reason why.

    ``ctx.run_flags["embedder"]`` injects an instance (tests / services).
    """
    injected = ctx.run_flags.get("embedder")
    if injected is not None:
        return injected, None
    models = ctx.candidate.models
    chosen = make_embedder(models, ctx)
    if chosen.backend == "hash":
        reason = "models.embedder is 'none'" if getattr(models, "embedder", "none") == "none" else "hash selected"
        return chosen, reason
    return chosen, None
