"""How a stored score was produced (PRD #158): description present or title-only,
which embedder, whether reranked.

The semantic stage persists the reason ``semantic.SEM_TITLE_ONLY`` when a role was
scored while its description was empty or shorter than
:data:`MIN_DESCRIPTION_CHARS`.  Everything that shows a score (digest, MCP tools,
exports) derives its marker from the stored reasons through :func:`scored_with`,
so the code travels with the role through any exporter that carries reason codes.

Pure functions, stdlib only, no candidate facts (R5).
"""

from __future__ import annotations

import re
from typing import Any, Optional

#: a description shorter than this (plain text, after tags and whitespace are
#: stripped) is treated as "no description": the score came from the title
MIN_DESCRIPTION_CHARS = 120
RULE_TITLE_ONLY = "SEM_TITLE_ONLY"
STAGE_SEMANTIC = "semantic"
MARKER = "title-only"
WARNING = (
    "Scored from the title alone: the stored description is empty or very short, so the score "
    "says nothing about the posting text. Do not tailor an application to details this record "
    "does not contain; open the employer posting first."
)

_TAGS = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def plain_length(text: Optional[str]) -> int:
    """Length of ``text`` as plain text (tags dropped, whitespace collapsed)."""
    if not text:
        return 0
    return len(_SPACE.sub(" ", _TAGS.sub(" ", str(text))).strip())


def is_title_only_description(text: Optional[str], minimum: int = MIN_DESCRIPTION_CHARS) -> bool:
    return plain_length(text) < minimum


def _reason_list(reasons: Any) -> list:
    return [r for r in reasons if isinstance(r, dict)] if isinstance(reasons, list) else []


def has_title_only_reason(reasons: Any) -> bool:
    return any(r.get("stage") == STAGE_SEMANTIC and r.get("rule") == RULE_TITLE_ONLY for r in _reason_list(reasons))


def scored_with(reasons: Any, description: Optional[str] = None) -> dict:
    """``{"description": "present"|"title_only", "title_only": bool, "embedder": str|None,
    "reranked": bool}`` plus a ``warning`` sentence when title-only.

    ``title_only`` is true when the semantic stage recorded ``SEM_TITLE_ONLY`` or the
    stored description is empty (``description=None`` means "not known": only the
    reason counts).  ``embedder`` is the model id recorded by the semantic reasons,
    ``"none"`` for lane-only scoring and None when no semantic reason exists.
    """
    items = _reason_list(reasons)
    empty = description is not None and not str(description).strip()
    title_only = has_title_only_reason(items) or empty
    embedder: Optional[str] = None
    for r in items:
        if r.get("stage") == STAGE_SEMANTIC and isinstance(r.get("embedder"), str):
            embedder = r["embedder"]
            break
    if embedder is None and any(r.get("stage") == STAGE_SEMANTIC and r.get("rule") == "SEM_LANE_ONLY" for r in items):
        embedder = "none"
    reranked = any(r.get("stage") == "rerank" and r.get("rule") == "RERANK_FIT" for r in items)
    out = {
        "description": "title_only" if title_only else "present",
        "title_only": title_only,
        "embedder": embedder,
        "reranked": reranked,
    }
    if title_only:
        out["warning"] = WARNING
    return out
