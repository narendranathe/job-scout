"""Lever postings collector (public ``api.lever.co/v0/postings/<slug>``).

Pages with ``limit``/``skip`` until an EMPTY page (the page size the server
honours is not assumed) or until a page brings no new posting id (a server
that ignores ``skip`` must not loop us to the cap).  ``params.max_pages``
(default 50 pages of 100) is the hard safety cap; hitting it is reported as
``cap_hit=...`` and the board is treated as incomplete (coverage ``error``) so
nothing is closed on partial data.  ``params.region == "eu"`` selects
``api.eu.lever.co``.

``createdAt`` (epoch ms) is the employer posting date.  ``salaryRange`` is the
structured comp (interval aware); the JD-text heuristic is only a fallback.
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

PAGE_SIZE = 100
DEFAULT_MAX_PAGES = 50


def _base(target: Target) -> str:
    eu = str((target.params or {}).get("region", "")).lower() == "eu"
    return "https://api.eu.lever.co" if eu else "https://api.lever.co"


def _description(job: dict) -> str:
    parts = [job.get("descriptionPlain") or html_to_text(job.get("description"))]
    for block in job.get("lists") or []:
        if isinstance(block, dict):
            parts.append(str(block.get("text") or ""))
            parts.append(html_to_text(block.get("content")))
    parts.append(job.get("additionalPlain") or html_to_text(job.get("additional")))
    return "\n".join(p.strip() for p in parts if p and p.strip())


def _remote(job: dict):
    kind = str(job.get("workplaceType") or "").lower()
    if kind == "remote":
        return True
    if kind in ("onsite", "on-site", "hybrid"):
        return False
    return None


@register_collector("lever")
class LeverCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        notes = Notes()
        slug = slug_of(target)
        if not slug:
            notes.add("error", "target.params.slug missing")
            return CollectResult([], entry(target, "error", notes=notes))
        max_pages = param_int(target, "max_pages", DEFAULT_MAX_PAGES)
        url = f"{_base(target)}/v0/postings/{slug}"
        roles: dict[str, NormalizedRole] = {}
        seen_ids: set[str] = set()
        skipped = 0
        pages = 0
        skip = 0
        last_http = None
        while True:
            if pages >= max_pages:
                notes.add("pages", pages)
                notes.add("roles", len(roles))
                notes.add("cap_hit", f"max_pages={max_pages}")
                return CollectResult(list(roles.values()), entry(
                    target, "error", http_status=last_http, count=len(roles), notes=notes))
            res = client.get(url, params={"mode": "json", "limit": PAGE_SIZE, "skip": skip})
            last_http = res.status
            if not res.ok:
                notes.add("pages", pages)
                if roles:
                    notes.add("partial", f"{len(roles)} roles before failure")
                return CollectResult(list(roles.values()), fail_entry(target, res, notes))
            data, err = parse_json(res)
            if err or not isinstance(data, list):
                notes.add("pages", pages)
                notes.add("error", err or "unexpected response shape (not a list)")
                return CollectResult(list(roles.values()), entry(
                    target, "error", http_status=res.status, count=len(roles), notes=notes))
            pages += 1
            if not data:
                break
            fresh = 0
            for job in data:
                role = self._role(target, slug, job)
                if role is None:
                    skipped += 1
                    continue
                ident = role.external_id or role.url
                if ident in seen_ids:
                    continue
                seen_ids.add(ident)
                roles[role.url] = role
                fresh += 1
            if fresh == 0:
                notes.add("pagination_stalled", f"skip={skip}")
                break
            skip += len(data)
        notes.add("pages", pages)
        notes.add("roles", len(roles))
        if skipped:
            notes.add("skipped_invalid", skipped)
        status = "ok" if roles else "empty"
        return CollectResult(list(roles.values()), entry(
            target, status, http_status=last_http, count=len(roles), notes=notes))

    @staticmethod
    def _role(target: Target, slug: str, job) -> "NormalizedRole | None":
        if not isinstance(job, dict):
            return None
        title = job.get("text")
        job_id = job.get("id")
        url = canonical_url(job.get("hostedUrl"))
        if not url:
            apply_url = canonical_url(job.get("applyUrl"))
            url = apply_url[: -len("/apply")] if apply_url.endswith("/apply") else apply_url
        if not isinstance(title, str) or not title.strip() or not job_id or not url:
            return None
        cats = job.get("categories") if isinstance(job.get("categories"), dict) else {}
        all_locations = cats.get("allLocations") if isinstance(cats.get("allLocations"), list) else []
        location = join_locations(*all_locations) if len(all_locations) > 1 else join_locations(cats.get("location"))
        description = _description(job)
        extra: dict = {}
        salary = job.get("salaryRange") if isinstance(job.get("salaryRange"), dict) else {}
        structured = comp_range(salary.get("min"), salary.get("max"), salary.get("interval")) if salary else None
        comp_min, comp_max = apply_comp(extra, structured, salary.get("currency") if salary else None, description)
        for key in ("team", "department", "commitment"):
            if cats.get(key):
                extra[key] = cats[key]
        return NormalizedRole(
            url=url,
            company=target.company,
            title=title.strip(),
            location=location,
            ats=target.ats,
            posted_at=job.get("createdAt"),
            description=description,
            comp_min=comp_min,
            comp_max=comp_max,
            external_id=f"lever:{slug}:{job_id}",
            remote=_remote(job),
            extra=extra,
        )
