"""LLM rerank of the top roles (stage order 40).

The top ``TOP_N`` (30) PASS + MAYBE roles by semantic score are sent, one at a
time, to a local Ollama chat model (``Candidate.models.rerank_model``, e.g. a
Qwen2.5 or Llama3.1 tag) with JSON-constrained output::

    {"fit": 0-100, "strengths": [..], "risks": [..], "knockouts_missed": [..]}

The result is attached to the role as a ``RERANK_FIT`` reason (``fit`` is the
number to sort by within the top group; ``score`` stays the semantic score so
thresholds keep meaning one thing).

Safety / degradation
* cached in the ``kv`` table by (model, prompt hash, content hash): re-running a
  sweep does not call the model again for unchanged roles;
* Ollama missing / down / too slow -> the semantic order is kept and the run is
  flagged ``rerank=skipped`` (``partial`` when some roles were done);
* unparseable output is retried once, then that role is skipped and counted
  (``rerank.unparseable``);
* any "strength" asserting a skill from ``skills.never_claim`` (or
  ``skills.hard_gaps``) is stripped before the result is stored;
* ``knockouts_missed`` never knocks a role out by itself: a PASS is demoted to
  MAYBE with a reason so a human looks at it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any, Optional

from direct import store
from direct.models import PipelineRole
from direct.scoring.ollama import OllamaDown, OllamaError, get_ollama
from direct.scoring.phrases import _skill_regex
from direct.stages.base import Stage, StageContext, register_stage
from direct.stages.semantic import read_profile_text

log = logging.getLogger(__name__)

TOP_N = 30
#: seconds allowed for one chat request
DEFAULT_REQUEST_TIMEOUT = 120.0
#: seconds allowed for the whole stage
DEFAULT_STAGE_DEADLINE = 1800.0
PROFILE_CHARS = 6000
DESCRIPTION_CHARS = 6000
MAX_ITEMS = 6
MAX_ITEM_CHARS = 240

SCHEMA = {
    "type": "object",
    "properties": {
        "fit": {"type": "integer", "minimum": 0, "maximum": 100},
        "strengths": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "knockouts_missed": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["fit", "strengths", "risks", "knockouts_missed"],
}

_SYSTEM = (
    "You assess how well one job posting fits one candidate. Use ONLY the candidate profile and the "
    "skill lists given below; never invent experience. Answer with a single JSON object with the keys "
    '"fit" (integer 0-100), "strengths" (short strings, each grounded in the profile), "risks" '
    '(short strings) and "knockouts_missed" (hard blockers in the posting that look disqualifying: work '
    "authorisation, clearance, location, seniority, mandatory skills the candidate lacks; empty list if none). "
    "Never list a skill as a strength unless it appears under CLAIMED SKILLS or in the profile text. "
    "Never claim any skill listed under NEVER CLAIM or HARD GAPS."
)


def _clip(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + " ..."


def build_messages(candidate: Any, profile: str, pr: PipelineRole) -> list[dict]:
    from direct.scoring.text import html_to_text

    s = candidate.skills
    system = (
        _SYSTEM
        + "\nCLAIMED SKILLS: " + ", ".join(s.claimed)
        + "\nIN PROGRESS: " + ", ".join(s.in_progress)
        + "\nNEVER CLAIM: " + ", ".join(s.never_claim)
        + "\nHARD GAPS: " + ", ".join(s.hard_gaps)
    )
    comp = ""
    if pr.role.comp_min is not None or pr.role.comp_max is not None:
        comp = f"\nDisclosed compensation: {pr.role.comp_min} - {pr.role.comp_max} {pr.role.extra.get('comp_currency', '')}"
    user = (
        "CANDIDATE PROFILE:\n" + _clip(profile, PROFILE_CHARS)
        + f"\n\nJOB: {pr.title}\nCompany: {pr.company}\nLocation: {pr.location}{comp}\n"
        + "Description:\n" + _clip(html_to_text(pr.description), DESCRIPTION_CHARS)
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def prompt_hash(messages: list[dict]) -> str:
    return hashlib.sha256(json.dumps(messages, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def cache_key(model: str, p_hash: str, content_hash: str) -> str:
    digest = hashlib.sha256(f"{model}\x1f{p_hash}\x1f{content_hash}".encode("utf-8")).hexdigest()
    return f"rerank:{digest}"


# --------------------------------------------------------------------------- #
# Parsing / validation
# --------------------------------------------------------------------------- #

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


def _str_list(value: Any) -> Optional[list]:
    if value is None:
        return []
    if not isinstance(value, list):
        return None
    out = []
    for item in value:
        if not isinstance(item, str):
            return None
        item = re.sub(r"\s+", " ", item).strip()
        if item:
            out.append(item[:MAX_ITEM_CHARS])
    return out[:MAX_ITEMS]


def parse_result(content: Any) -> Optional[dict]:
    """Validated ``{fit, strengths, risks, knockouts_missed}`` or None."""
    if not isinstance(content, str) or not content.strip():
        return None
    text = _FENCE.sub("", content.strip()).strip()
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(text[start:end + 1])
            except ValueError:
                data = None
    if not isinstance(data, dict):
        return None
    fit = data.get("fit")
    if isinstance(fit, str) and re.fullmatch(r"\d{1,3}(\.\d+)?", fit.strip()):
        fit = float(fit)
    if isinstance(fit, bool) or not isinstance(fit, (int, float)) or not 0 <= fit <= 100:
        return None
    lists = {k: _str_list(data.get(k)) for k in ("strengths", "risks", "knockouts_missed")}
    if any(v is None for v in lists.values()):
        return None
    return {"fit": int(round(fit)), **lists}


def strip_forbidden_claims(strengths: list, forbidden: list) -> tuple[list, int]:
    """Drop every strength that mentions a forbidden skill (whole-word, any case)."""
    rxs = [rx for rx in (_skill_regex(s) for s in forbidden) if rx is not None]
    kept = [s for s in strengths if not any(rx.search(s) for rx in rxs)]
    return kept, len(strengths) - len(kept)


# --------------------------------------------------------------------------- #
# Stage
# --------------------------------------------------------------------------- #


@register_stage
class RerankStage(Stage):
    name = "rerank"
    order = 40

    def apply(self, ctx: StageContext, roles: list[PipelineRole]) -> list[PipelineRole]:
        pool = [pr for pr in roles if pr.verdict in ("PASS", "MAYBE")]
        if not pool:
            return roles
        cand = ctx.candidate
        top_n = max(0, min(TOP_N, int(ctx.run_flags.get("rerank_top_n", TOP_N))))
        top = sorted(pool, key=lambda pr: (-(pr.score if pr.score is not None else -1.0), pr.url))[:top_n]
        profile = read_profile_text(cand.profile_text_path)
        if profile is None:
            self._flag(ctx, "skipped", "profile text missing; semantic order kept")
            return roles

        http = get_ollama(ctx, cand.models.ollama_host)
        model = cand.models.rerank_model
        clock = ctx.run_flags.get("monotonic", time.monotonic)
        deadline = clock() + float(ctx.run_flags.get("rerank_deadline", DEFAULT_STAGE_DEADLINE))
        request_timeout = float(ctx.run_flags.get("rerank_timeout", DEFAULT_REQUEST_TIMEOUT))
        forbidden = list(cand.skills.never_claim) + list(cand.skills.hard_gaps)

        done = failed = 0
        stop_reason = ""
        for pr in top:
            ctx.tick("rerank", done + failed, len(top))
            if clock() >= deadline:
                stop_reason = "stage deadline reached"
                break
            messages = build_messages(cand, profile, pr)
            key = cache_key(model, prompt_hash(messages), pr.role.content_hash)
            cached = self._cache_get(ctx, key)
            result, was_cached = cached, cached is not None
            if result is None:
                try:
                    result = self._ask(http, model, messages, request_timeout)
                except OllamaDown as exc:
                    stop_reason = str(exc)
                    break
                except OllamaError as exc:
                    if done == 0 and failed == 0:  # first call failed: model missing / misconfigured
                        stop_reason = str(exc)
                        break
                    failed += 1
                    ctx.cut(self.name, "request_failed")
                    continue
                if result is None:
                    failed += 1
                    ctx.cut(self.name, "unparseable")
                    continue
                self._cache_put(ctx, key, result)
            self._apply(ctx, pr, result, model, was_cached, forbidden)
            done += 1
        ctx.tick("rerank", done + failed, len(top))

        if stop_reason:
            if done:
                self._flag(ctx, "partial", f"{done} of {len(top)} reranked; {stop_reason}")
            else:
                self._flag(ctx, "skipped", f"{stop_reason}; semantic order kept")
        elif failed and not done:
            self._flag(ctx, "skipped", f"{failed} role(s) unparseable; semantic order kept")
        elif failed:
            self._flag(ctx, "partial", f"{failed} of {len(top)} role(s) unparseable; semantic order kept for them")
        else:
            ctx.run_flags["rerank"] = "ok"
        return roles

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _flag(ctx: StageContext, state: str, why: str) -> None:
        ctx.run_flags["rerank"] = state
        ctx.degrade("rerank", f"rerank={state} ({why})")

    def _ask(self, http, model: str, messages: list[dict], timeout: float) -> Optional[dict]:
        """One request plus one retry when the reply cannot be parsed."""
        for attempt in (1, 2):
            msgs = messages
            if attempt == 2:
                msgs = messages + [{"role": "user", "content": "Reply with ONLY the JSON object, no other text."}]
            data = http.post_json(
                "/api/chat",
                {"model": model, "messages": msgs, "stream": False, "format": SCHEMA,
                 "options": {"temperature": 0, "seed": 0}},
                timeout=timeout,
            )
            message = data.get("message") if isinstance(data, dict) else None
            parsed = parse_result(message.get("content") if isinstance(message, dict) else None)
            if parsed is not None:
                return parsed
        return None

    @staticmethod
    def _cache_get(ctx: StageContext, key: str) -> Optional[dict]:
        try:
            raw = store.get_kv(ctx.conn, key)
        except Exception:  # noqa: BLE001 - no kv table on a foreign connection
            return None
        if not raw:
            return None
        try:
            return parse_result(raw)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _cache_put(ctx: StageContext, key: str, result: dict) -> None:
        try:
            store.set_kv(ctx.conn, key, json.dumps(result, sort_keys=True), ctx.now)
        except Exception:  # noqa: BLE001 - caching is best effort
            log.debug("rerank cache write failed", exc_info=True)

    def _apply(self, ctx: StageContext, pr: PipelineRole, result: dict, model: str, cached: bool, forbidden: list) -> None:
        strengths, stripped = strip_forbidden_claims(result["strengths"], forbidden)
        if stripped:
            ctx.cut(self.name, "never_claim_stripped", stripped)
        pr.add_reason(
            self.name, "RERANK_FIT", f"fit={result['fit']}",
            fit=result["fit"], strengths=strengths, risks=result["risks"],
            knockouts_missed=result["knockouts_missed"], model=model, cached=cached,
            private=True,  # derived from the candidate profile: never export publicly
        )
        pr.flags["rerank_fit"] = result["fit"]
        ctx.cut(self.name, "RERANK_FIT")
        if result["knockouts_missed"] and pr.verdict == "PASS":
            pr.add_reason(self.name, "RERANK_DEMOTED",
                          "model reports possible blockers the rules missed; PASS demoted to MAYBE for review",
                          private=True)
            pr.verdict = "MAYBE"
            ctx.cut(self.name, "RERANK_DEMOTED")
