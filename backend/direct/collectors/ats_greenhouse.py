"""Greenhouse job-board collector (public ``boards-api.greenhouse.io``).

One GET returns the whole board (the API has no pagination);
``content=true`` brings the full JD and ``pay_transparency=true`` the
structured ``pay_input_ranges`` (verified live 2026-12-16).  Because the
listing is a single document, the safety cap is on the number of ROLES
(``params.max_roles``, default 5000): when it is hit the board is treated as
incomplete (coverage ``error``, detail ``cap_hit=...``) so nothing is closed.

``posted_at`` is Greenhouse's ``first_published`` (the employer publication
date); ``updated_at`` is the last edit, NOT a posting date, and goes to
``extra['updated_at']``.
"""

from __future__ import annotations

import logging

from direct.collectors.ats_common import (
    Notes, apply_comp, canonical_url, comp_range, entry, fail_entry, html_to_text, join_locations,
    looks_remote, param_int, parse_json, slug_of,
)
from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.models import NormalizedRole, Target

log = logging.getLogger(__name__)

API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
DEFAULT_MAX_ROLES = 5000


def _structured_comp(job: dict):
    ranges = job.get("pay_input_ranges")
    if not isinstance(ranges, list):
        return None, None, []
    parsed = []
    for item in ranges:
        if not isinstance(item, dict):
            continue
        lo, hi = item.get("min_cents"), item.get("max_cents")
        if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)):
            continue
        rng = comp_range(lo / 100.0, hi / 100.0)
        if rng:
            parsed.append({"min": rng[0], "max": rng[1], "currency": item.get("currency_type")})
    if not parsed:
        return None, None, []
    first = parsed[0]  # the primary range; every range is kept in extra
    return (first["min"], first["max"]), first["currency"], parsed


@register_collector("greenhouse")
class GreenhouseCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        notes = Notes()
        slug = slug_of(target)
        if not slug:
            notes.add("error", "target.params.slug missing")
            return CollectResult([], entry(target, "error", notes=notes))
        res = client.get(API.format(slug=slug), params={"content": "true", "pay_transparency": "true"})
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
        capped = len(jobs) > cap
        roles: list[NormalizedRole] = []
        skipped = 0
        for job in jobs[:cap]:
            role = self._role(target, slug, job)
            if role is None:
                skipped += 1
            else:
                roles.append(role)
        notes.add("pages", 1)
        notes.add("roles", len(roles))
        if skipped:
            notes.add("skipped_invalid", skipped)
        if capped:
            notes.add("cap_hit", f"max_roles={cap} board_total={len(jobs)}")
            return CollectResult(roles, entry(target, "error", http_status=res.status, count=len(roles), notes=notes))
        status = "ok" if roles else "empty"
        return CollectResult(roles, entry(target, status, http_status=res.status, count=len(roles), notes=notes))

    @staticmethod
    def _role(target: Target, slug: str, job) -> "NormalizedRole | None":
        if not isinstance(job, dict):
            return None
        title = job.get("title")
        job_id = job.get("id")
        if not isinstance(title, str) or not title.strip() or job_id in (None, ""):
            return None
        url = canonical_url(job.get("absolute_url")) or f"https://boards.greenhouse.io/{slug}/jobs/{job_id}"
        loc_obj = job.get("location")
        location = loc_obj.get("name") if isinstance(loc_obj, dict) else loc_obj
        offices = [o.get("name") for o in (job.get("offices") or []) if isinstance(o, dict)]
        location = join_locations(location) or join_locations(*offices)
        description = html_to_text(job.get("content"))
        extra: dict = {}
        structured, currency, all_ranges = _structured_comp(job)
        if len(all_ranges) > 1:
            extra["comp_ranges"] = all_ranges
        comp_min, comp_max = apply_comp(extra, structured, currency, description)
        departments = [d.get("name") for d in (job.get("departments") or []) if isinstance(d, dict) and d.get("name")]
        if departments:
            extra["department"] = departments[0]
        if job.get("updated_at"):
            extra["updated_at"] = job["updated_at"]
        if job.get("requisition_id"):
            extra["requisition_id"] = job["requisition_id"]
        return NormalizedRole(
            url=url,
            company=target.company,
            title=title.strip(),
            location=location,
            ats=target.ats,
            posted_at=job.get("first_published"),
            description=description,
            comp_min=comp_min,
            comp_max=comp_max,
            external_id=f"greenhouse:{slug}:{job_id}",
            remote=looks_remote(location),
            extra=extra,
        )
