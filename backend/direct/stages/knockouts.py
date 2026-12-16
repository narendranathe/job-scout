"""Knockout stages: cheap title rules (order 10) and description rules (order 20).

Both stages are driven entirely by ``ctx.candidate`` (lane titles, reject /
junior / manager terms, seniority band, location policy, refusal / clearance /
citizenship phrases, compensation floor, hard-gap skills); no candidate fact is
a constant in this file.  They run BEFORE any score threshold.

A knockout never deletes: it sets ``verdict = KNOCKOUT``, ``score = 0.0`` and
appends a reason ``{"stage", "rule": "KO_...", "detail", "evidence"}`` so the
role is persisted with its explanation, and counts
``cut_counts["<stage>.<rule>"]``.  The title stage additionally marks roles
whose title is outside the lane as ``LOW`` (never removed); the semantic stage
may still lift such a role to PASS on score.  See ``direct/scoring/REASONS.md``.
"""

from __future__ import annotations

import logging
from typing import Optional

from direct.models import PipelineRole
from direct.scoring import geo, phrases, text as T, titles
from direct.stages.base import Stage, StageContext, register_stage

log = logging.getLogger(__name__)

# comp sanity: a "ceiling" far below the floor is almost certainly an hourly or
# monthly figure leaking into an annual field; do not knock out on it.
_COMP_UNIT_SANITY_RATIO = 0.05


def _knockout(ctx: StageContext, pr: PipelineRole, stage: str, rule: str, detail: str, evidence: str = "", **extra) -> None:
    pr.add_reason(stage, rule, detail, evidence=evidence, **extra)
    pr.verdict = "KNOCKOUT"
    pr.score = 0.0
    ctx.cut(stage, rule)


# --------------------------------------------------------------------------- #
# Stage 10: title / location / seniority
# --------------------------------------------------------------------------- #


@register_stage
class KnockoutsTitleStage(Stage):
    name = "knockouts_title"
    order = 10

    def apply(self, ctx: StageContext, roles: list[PipelineRole]) -> list[PipelineRole]:
        cand = ctx.candidate
        for pr in roles:
            if pr.knocked_out:
                continue
            lane = titles.lane_match(pr.title, cand.lane_titles)
            pr.flags["lane_title"] = bool(lane)
            self._title_rules(ctx, pr, cand, bool(lane))
            self._location_rules(ctx, pr, cand, bool(lane))
            if pr.knocked_out:
                if lane:
                    ctx.cut(self.name, "lane_title_knocked_out")  # audit counter: visible, never silent
                continue
            if not lane:
                pr.set_verdict(
                    "LOW", stage=self.name, rule="TITLE_NOT_LANE",
                    detail="title is outside the configured lane; kept as LOW, not removed",
                )
                ctx.cut(self.name, "TITLE_NOT_LANE")
        return roles

    # -- rules ---------------------------------------------------------------
    def _title_rules(self, ctx, pr: PipelineRole, cand, lane: bool) -> None:
        title = pr.title
        hit = titles.term_hit(title, cand.title_reject_terms)
        if hit:
            _knockout(ctx, pr, self.name, "KO_TITLE_REJECT_TERM", "title contains a rejected term", hit, lane_title=lane)
        hit = titles.term_hit(title, cand.seniority.junior_terms)
        if hit:
            _knockout(ctx, pr, self.name, "KO_SENIORITY_JUNIOR", "title signals a junior role", hit, lane_title=lane)
        hit = titles.term_hit(title, cand.seniority.manager_terms)
        if hit:
            _knockout(ctx, pr, self.name, "KO_SENIORITY_MANAGER", "title signals a management role", hit, lane_title=lane)
        if not pr.knocked_out:  # band check only when no explicit term already decided
            levels = titles.inferred_levels(title)
            verdict = titles.level_verdict(levels, cand.seniority.min, cand.seniority.max)
            if verdict == "below":
                _knockout(ctx, pr, self.name, "KO_SENIORITY_BELOW_MIN", "announced level is below the band",
                          ", ".join(sorted(levels)), lane_title=lane)
            elif verdict == "above":
                _knockout(ctx, pr, self.name, "KO_SENIORITY_ABOVE_MAX", "announced level is above the band",
                          ", ".join(sorted(levels)), lane_title=lane)

    def _location_rules(self, ctx, pr: PipelineRole, cand, lane: bool) -> None:
        loc = pr.location or ""
        loc_cfg = cand.locations
        remote = geo.is_remote(loc, pr.role.remote)
        segments = geo.segment_location(loc) if loc else []
        if not loc_cfg.allow_remote and remote and not any(not geo.is_remote(s) for s in segments):
            _knockout(ctx, pr, self.name, "KO_LOCATION_REMOTE_EXCLUDED", "remote-only role", loc, lane_title=lane)
            return
        if loc_cfg.reject_terms and segments:
            hits = [titles.term_hit(seg, loc_cfg.reject_terms) for seg in segments]
            # a multi-location posting survives while any location is acceptable
            if all(hits) and not (remote and loc_cfg.allow_remote):
                _knockout(ctx, pr, self.name, "KO_LOCATION_REJECT_TERM", "every listed location is rejected",
                          hits[0] or "", lane_title=lane)
                return
        if loc_cfg.allow_countries and segments and not loc_cfg.relocate:
            allowed = geo.allowed_keys(loc_cfg.allow_countries)
            verdicts = []
            for seg in segments:
                named = geo.countries_in(seg)
                extra_named = {a for a in allowed if a not in named and geo.text_mentions(seg, a)}
                named |= extra_named
                verdicts.append((named, bool(named & allowed)))
            if verdicts and all(named and not ok for named, ok in verdicts):
                shown = sorted(set().union(*(n for n, _ in verdicts)))
                _knockout(ctx, pr, self.name, "KO_LOCATION_COUNTRY", "location names only countries outside the allow-list",
                          ", ".join(shown), lane_title=lane)


# --------------------------------------------------------------------------- #
# Stage 20: description rules
# --------------------------------------------------------------------------- #


def _ceiling(pr: PipelineRole) -> Optional[float]:
    vals = [v for v in (pr.role.comp_max, pr.role.comp_min) if v is not None]
    return float(max(vals)) if vals else None


@register_stage
class KnockoutsDescStage(Stage):
    name = "knockouts_desc"
    order = 20

    def apply(self, ctx: StageContext, roles: list[PipelineRole]) -> list[PipelineRole]:
        cand = ctx.candidate
        for pr in roles:
            if pr.knocked_out:
                continue
            self._comp(ctx, pr, cand)
            body = T.html_to_text(pr.description)
            if not body:
                continue
            wa = cand.work_authorization
            if wa.needs_sponsorship and wa.refusal_phrases:
                hit = phrases.first_real_hit(body, wa.refusal_phrases)
                if hit:
                    _knockout(ctx, pr, self.name, "KO_SPONSORSHIP_REFUSED",
                              "posting states it will not sponsor", hit.snippet)
            if wa.clearance_terms:
                hit = phrases.first_real_hit(body, wa.clearance_terms)
                if hit:
                    _knockout(ctx, pr, self.name, "KO_CLEARANCE_REQUIRED", "posting requires a clearance", hit.snippet)
            if wa.citizenship_terms:
                hit = phrases.first_real_hit(body, wa.citizenship_terms)
                if hit:
                    _knockout(ctx, pr, self.name, "KO_CITIZENSHIP_REQUIRED", "posting requires citizenship", hit.snippet)
            gaps = cand.skills.hard_gaps
            if gaps:
                required = phrases.required_skills(pr.description, gaps)
                if len(required) >= cand.skills.hard_gap_required_threshold:
                    shots = [m.snippet for m in list(required.values())[:3]]
                    _knockout(ctx, pr, self.name, "KO_HARD_GAP_REQUIRED",
                              f"{len(required)} required skill(s) the profile cannot credibly claim",
                              shots[0], required_count=len(required), snippets=shots)
        return roles

    def _comp(self, ctx: StageContext, pr: PipelineRole, cand) -> None:
        comp = cand.comp
        if not comp.knockout_when_disclosed_below_floor or comp.relaxed_floor is None:
            return
        ceiling = _ceiling(pr)
        if ceiling is None:
            return  # undisclosed comp never knocks a role out
        currency = str(pr.role.extra.get("comp_currency") or comp.currency).upper()
        if currency != str(comp.currency).upper():
            return  # cannot compare across currencies
        if comp.relaxed_floor > 0 and ceiling < comp.relaxed_floor * _COMP_UNIT_SANITY_RATIO:
            return  # implausible unit (hourly / monthly figure): do not trust it
        if ceiling < comp.relaxed_floor:
            _knockout(ctx, pr, self.name, "KO_COMP_BELOW_FLOOR",
                      "disclosed compensation ceiling is below the configured floor",
                      f"disclosed ceiling {int(ceiling)} {currency}")
