"""Semantic scoring (stage order 30).

For every role that survived the knockouts: embed the role (title + weighted
requirement/responsibility passages), compare it with the candidate profile text
(``Candidate.profile_text_path``) and turn the similarity into a 0-1 score that
is compared with ``thresholds`` on the same scale.

Verdict policy
* ``KNOCKOUT`` stays ``KNOCKOUT`` (this stage never touches it).
* ``score >= thresholds.pass``                      -> ``PASS``
* a lane title but ``score < thresholds.pass``      -> ``MAYBE`` (a JD-language
  difference never silently drops a lane role; ``below_lane_floor`` is recorded
  when the score is also under ``thresholds.lane_floor``)
* otherwise                                         -> ``LOW`` (persisted)

Degradation (all visible in coverage ``flags.degraded`` and ``ctx.run_flags``)
* embedder runtime/model missing  -> ``HashEmbedder`` and
  ``semantic: embedder=hash (...)``; vectors are stored under the hash model id
  so a later real model re-embeds.
* no profile text                 -> ``lane-only`` mode: lane titles MAYBE, the
  rest LOW, no scores, ``semantic: lane-only mode (...)``.

Embeddings are cached in ``roles.embedding`` keyed by (``embedding_model``,
content hash): an unchanged role is not re-embedded; a model change is.
"""

from __future__ import annotations

import logging
from pathlib import Path
import math
from typing import Optional, Sequence

from direct.models import PipelineRole, compute_content_hash, pack_embedding
from direct.scoring import provenance, text as T, titles
from direct.scoring.embedder import Embedder, EmbedderUnavailable, HashEmbedder, build_embedder, l2_normalize
from direct.scoring.vecstore import make_vector_store, reusable_embedding
from direct.stages.base import Stage, StageContext, register_stage

log = logging.getLogger(__name__)

#: how many profile passages a role is compared with (mean of the best k)
TOP_K_PROFILE_CHUNKS = 3
EMBED_BATCH = 64


def read_profile_text(path: Optional[str]) -> Optional[str]:
    """The profile text, or None when unset / unreadable / empty.  Never logged."""
    if not path:
        return None
    try:
        text = Path(path).expanduser().read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text if text.strip() else None


def _pool(chunks: Sequence[T.Chunk], vectors: dict) -> Optional[list[float]]:
    acc: Optional[list[float]] = None
    for ch in chunks:
        vec = vectors.get(ch.text)
        if vec is None:
            continue
        if acc is None:
            acc = [0.0] * len(vec)
        for i, v in enumerate(vec):
            acc[i] += ch.weight * v
    return l2_normalize(acc) if acc is not None else None


def _usable(vec: Sequence[float]) -> bool:
    """True when ``vec`` is finite and not all-zero (cosine is meaningful)."""
    return all(math.isfinite(v) for v in vec) and any(vec)


class _Fallback(Exception):
    """Internal: restart scoring with the hash embedder."""


@register_stage
class SemanticStage(Stage):
    name = "semantic"
    order = 30

    # ------------------------------------------------------------------ apply
    def apply(self, ctx: StageContext, roles: list[PipelineRole]) -> list[PipelineRole]:
        live = [pr for pr in roles if not pr.knocked_out]
        if not live:
            return roles
        profile = read_profile_text(ctx.candidate.profile_text_path)
        if profile is None:
            ctx.run_flags["semantic_mode"] = "lane_only"
            ctx.degrade("semantic", "lane-only mode (profile text missing or unreadable)")
            self._lane_only(ctx, live)
            self._mark_title_only(ctx, live, "none")
            return roles
        ctx.run_flags["semantic_mode"] = "embedding"

        embedder, why = build_embedder(ctx)
        try:
            self._score(ctx, live, embedder, profile)
        except EmbedderUnavailable as exc:
            why = str(exc) or "embedder unavailable"
            embedder = HashEmbedder()
            self._score(ctx, live, embedder, profile)
        if embedder.degraded:
            ctx.run_flags["semantic_embedder"] = embedder.backend
            ctx.degrade("semantic", f"embedder={embedder.backend} ({why or 'fallback'})")
        else:
            ctx.run_flags["semantic_embedder"] = embedder.backend
        self._mark_title_only(ctx, live, embedder.model_id)
        return roles

    # ------------------------------------------------------------ provenance
    def _mark_title_only(self, ctx: StageContext, live: list[PipelineRole], embedder_id: str) -> None:
        """A role scored with an empty / very short description says so.

        The marker is a reason (``SEM_TITLE_ONLY``) so it is persisted, shown in the
        digest and carried by every exporter that carries reason codes.  It never
        changes the verdict or the score.
        """
        for pr in live:
            if pr.knocked_out or provenance.has_title_only_reason(pr.reasons):
                continue
            chars = provenance.plain_length(pr.description)
            if chars >= provenance.MIN_DESCRIPTION_CHARS:
                continue
            pr.add_reason(self.name, provenance.RULE_TITLE_ONLY,
                          "scored from the title alone: the description is empty or very short",
                          embedder=embedder_id, description_chars=chars)
            ctx.cut(self.name, provenance.RULE_TITLE_ONLY)

    # ------------------------------------------------------------- lane-only
    def _lane_only(self, ctx: StageContext, live: list[PipelineRole]) -> None:
        for pr in live:
            lane = self._is_lane(ctx, pr)
            if lane:
                pr.set_verdict("MAYBE", stage=self.name, rule="SEM_LANE_ONLY",
                               detail="lane title; no profile text so no semantic score")
                ctx.cut(self.name, "SEM_LANE_ONLY")
            elif pr.verdict == "UNSCORED":
                pr.set_verdict("LOW", stage=self.name, rule="SEM_LOW", detail="non-lane title and no profile text")
                ctx.cut(self.name, "SEM_LOW")

    @staticmethod
    def _is_lane(ctx: StageContext, pr: PipelineRole) -> bool:
        if "lane_title" in pr.flags:
            return bool(pr.flags["lane_title"])
        lane = bool(titles.lane_match(pr.title, ctx.candidate.lane_titles))
        pr.flags["lane_title"] = lane
        return lane

    # ----------------------------------------------------------------- score
    def _score(self, ctx: StageContext, live: list[PipelineRole], embedder: Embedder, profile: str) -> None:
        """Embed + score ``live`` with ``embedder``.  Mutates roles only after
        every embedding succeeded, so a fallback restart starts clean."""
        memo: dict[str, list[float]] = {}  # chunk text -> vector (this run, this model)

        profile_chunks = T.chunk_plain(profile)
        self._embed_texts(embedder, profile_chunks, memo)
        profile_vecs = [memo[t] for t in profile_chunks if t in memo]
        if not profile_vecs:
            raise EmbedderUnavailable("embedder returned no profile vectors")
        dim = len(profile_vecs[0])
        index, note = make_vector_store(dim)
        index.add_many((f"p{i}", v) for i, v in enumerate(profile_vecs))
        ctx.run_flags["vector_backend"] = index.backend
        if note:
            log.info("vector store: %s", note)

        plans = []  # (pr, fresh_hash, chunks, reused_vec)
        need: list[str] = []
        for pr in live:
            fresh = compute_content_hash(pr.title, pr.location, pr.description)
            reused = self._stored_vector(ctx, pr, embedder.model_id, fresh, dim)
            chunks = [] if reused is not None else T.chunk_role(pr.title, pr.location, pr.description)
            need.extend(c.text for c in chunks)
            plans.append((pr, chunks, reused))
        self._embed_texts(embedder, need, memo, lambda done, total: ctx.tick("semantic", done, total))

        results = []
        for pr, chunks, reused in plans:
            vec = reused if reused is not None else _pool(chunks, memo)
            if vec is None or len(vec) != dim:
                raise EmbedderUnavailable("embedder returned inconsistent vectors")
            results.append((pr, vec, reused is None))
        try:
            for pr, vec, fresh_vec in results:
                cos = self._similarity(ctx, index, vec)
                score = round(embedder.calibrate(cos), 4)
                self._verdict(ctx, pr, score, cos, embedder)
                if fresh_vec and all(math.isfinite(v) for v in vec):
                    pr.embedding = pack_embedding(vec)
                    pr.embedding_model = embedder.model_id
        finally:
            index.close()

    @staticmethod
    def _similarity(ctx: StageContext, index, vec: Sequence[float]) -> float:
        """Mean cosine to the best profile passages; 0.0 for an unusable
        (zero / NaN) role vector or a failing index, so one bad role never
        aborts the stage for the roles after it."""
        if not _usable(vec):
            ctx.run_flags["semantic_unscorable_roles"] = ctx.run_flags.get("semantic_unscorable_roles", 0) + 1
            return 0.0
        try:
            hits = index.search(vec, TOP_K_PROFILE_CHUNKS)
        except Exception as exc:  # noqa: BLE001 - backend-specific errors must not take the stage down
            log.warning("vector search failed (%s); scoring this role 0.0", type(exc).__name__)
            ctx.run_flags["semantic_search_errors"] = ctx.run_flags.get("semantic_search_errors", 0) + 1
            return 0.0
        scores = [s for _, s in hits if math.isfinite(s)]
        return sum(scores) / len(scores) if scores else 0.0

    @staticmethod
    def _embed_texts(embedder: Embedder, texts: Sequence[str], memo: dict, progress=None) -> None:
        todo = list(dict.fromkeys(t for t in texts if t and t not in memo))
        if progress and todo:
            progress(0, len(todo))
        for i in range(0, len(todo), EMBED_BATCH):
            batch = todo[i:i + EMBED_BATCH]
            vecs = embedder.embed(batch)
            if len(vecs) != len(batch):
                raise EmbedderUnavailable("embedder returned the wrong number of vectors")
            memo.update(zip(batch, vecs))
            if progress:
                progress(min(i + EMBED_BATCH, len(todo)), len(todo))

    @staticmethod
    def _stored_vector(ctx: StageContext, pr: PipelineRole, model_id: str, fresh_hash: str, dim: int):
        """Vector stored for an unchanged role (same model, same content hash)."""
        if pr.prior is None:
            return None
        try:
            row = ctx.conn.execute(
                "SELECT embedding, embedding_model FROM roles WHERE url = ?", (pr.url,)
            ).fetchone()
        except Exception:  # noqa: BLE001 - a connection without the column set: just re-embed
            return None
        if row is None:
            return None
        # the collection upsert already rewrote roles.content_hash; the hash the
        # stored vector was computed for is the PRIOR row's hash
        probe = {
            "embedding": row[0],
            "embedding_model": row[1],
            "content_hash": pr.prior.get("content_hash"),
        }
        return reusable_embedding(probe, model_id, fresh_hash, dim)

    # --------------------------------------------------------------- verdict
    def _verdict(self, ctx: StageContext, pr: PipelineRole, score: float, cos: float, embedder: Embedder) -> None:
        th = ctx.candidate.thresholds
        lane = self._is_lane(ctx, pr)
        extra = {"score": score, "cosine": round(cos, 4), "embedder": embedder.model_id, "lane_title": lane}
        if score >= th.pass_:
            pr.add_reason(self.name, "SEM_PASS", f"semantic score {score:.3f}", **extra)
            pr.verdict = "PASS"
            ctx.cut(self.name, "SEM_PASS")
        elif lane:
            pr.add_reason(self.name, "SEM_LANE_MAYBE",
                          f"lane title with semantic score {score:.3f} below pass; kept as MAYBE",
                          below_lane_floor=score < th.lane_floor, **extra)
            pr.verdict = "MAYBE"
            ctx.cut(self.name, "SEM_LANE_MAYBE")
        else:
            pr.add_reason(self.name, "SEM_LOW", f"semantic score {score:.3f} below pass; non-lane title", **extra)
            pr.verdict = "LOW"
            ctx.cut(self.name, "SEM_LOW")
        pr.score = score
