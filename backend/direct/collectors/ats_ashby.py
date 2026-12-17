"""Ashby job-board collector (public ``api.ashbyhq.com/posting-api/job-board``).

One GET (``includeCompensation=true``) returns the whole board, so the safety
cap is on roles (``params.max_roles``, default 5000; exceeding it is
``cap_hit=...`` and coverage ``error``).  ``publishedAt`` is the employer
posting date.  Compensation comes from the structured ``compensation``
object (``summaryComponents`` first, then ``compensationTiers``), salary
components only; the JD-text heuristic is a marked fallback.  Postings with
``isListed == false`` are skipped and counted (``skipped_unlisted``).
"""

from __future__ import annotations

import logging

from direct.collectors.ats_common import (
    Notes, apply_comp, canonical_url, comp_range, entry, fail_entry, html_to_text, join_locations,
    param_int, parse_json, slug_of,
)
from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.models import NormalizedRole, Target

log = logging.getLogger(__name__)

API = "https://api.ashbyhq.com/posting-api/job-board/{slug}"
DEFAULT_MAX_ROLES = 5000


def _components(comp: dict):
    for c in comp.get("summaryComponents") or []:
        yield c
    for tier in comp.get("compensationTiers") or []:
        if isinstance(tier, dict):
            for c in tier.get("components") or []:
                yield c


def _structured_comp(job: dict):
    comp = job.get("compensation")
    if not isinstance(comp, dict):
        return None, None
    for c in _components(comp):
        if not isinstance(c, dict) or str(c.get("compensationType") or "").lower() != "salary":
            continue
        rng = comp_range(c.get("minValue"), c.get("maxValue"), str(c.get("interval") or ""))
        if rng:
            return rng, c.get("currencyCode")
    return None, None


@register_collector("ashby")
class AshbyCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        notes = Notes()
        slug = slug_of(target)
        if not slug:
            notes.add("error", "target.params.slug missing")
            return CollectResult([], entry(target, "error", notes=notes))
        res = client.get(API.format(slug=slug), params={"includeCompensation": "true"})
        if not res.ok:
            return CollectResult([], fail_entry(target, res, notes))
        data, err = parse_json(res)
        if err:
            notes.add("error", err)
            return CollectResult([], entry(target, "error", http_status=res.status, notes=notes))
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            notes.add("error", "unexpected response shape (no jobs list)")
            return CollectResult([], entry(target, "error", http_status=res.status, notes=notes))

        cap = param_int(target, "max_roles", DEFAULT_MAX_ROLES)
        roles: list[NormalizedRole] = []
        skipped = unlisted = 0
        for job in jobs[:cap]:
            if isinstance(job, dict) and job.get("isListed") is False:
                unlisted += 1
                continue
            role = self._role(target, slug, job)
            if role is None:
                skipped += 1
            else:
                roles.append(role)
        notes.add("pages", 1)
        notes.add("roles", len(roles))
        if skipped:
            notes.add("skipped_invalid", skipped)
        if unlisted:
            notes.add("skipped_unlisted", unlisted)
        if len(jobs) > cap:
            notes.add("cap_hit", f"max_roles={cap} board_total={len(jobs)}")
            return CollectResult(roles, entry(target, "error", http_status=res.status, count=len(roles), notes=notes))
        return CollectResult(roles, entry(target, "ok" if roles else "empty",
                                          http_status=res.status, count=len(roles), notes=notes))

    @staticmethod
    def _role(target: Target, slug: str, job) -> "NormalizedRole | None":
        if not isinstance(job, dict):
            return None
        title, job_id = job.get("title"), job.get("id")
        url = canonical_url(job.get("jobUrl")) or (f"https://jobs.ashbyhq.com/{slug}/{job_id}" if job_id else "")
        if not isinstance(title, str) or not title.strip() or not job_id or not url:
            return None
        secondary = [s.get("location") for s in (job.get("secondaryLocations") or []) if isinstance(s, dict)]
        location = join_locations(job.get("location"), *secondary)
        description = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml"))
        extra: dict = {}
        structured, currency = _structured_comp(job)
        comp_min, comp_max = apply_comp(extra, structured, currency, description or "")
        for key in ("department", "team", "employmentType", "workplaceType"):
            if job.get(key):
                extra[key] = job[key]
        workplace = str(job.get("workplaceType") or "").lower()
        remote = True if (job.get("isRemote") is True or workplace == "remote") else (
            False if job.get("isRemote") is False else None)
        return NormalizedRole(
            url=url,
            company=target.company,
            title=title.strip(),
            location=location,
            ats=target.ats,
            posted_at=job.get("publishedAt"),
            description=description or "",
            comp_min=comp_min,
            comp_max=comp_max,
            external_id=f"ashby:{slug}:{job_id}",
            remote=remote,
            extra=extra,
        )
