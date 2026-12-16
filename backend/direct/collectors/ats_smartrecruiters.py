"""SmartRecruiters postings collector (``api.smartrecruiters.com/v1/companies``).

Pages with ``limit=100``/``offset`` until ``offset >= totalFound`` or an empty
page; ``params.max_pages`` (default 30) is the safety cap, reported as
``cap_hit=...`` (coverage ``error``: the board is incomplete).

NOTE (verified live 2026-12-16): ``api.smartrecruiters.com/robots.txt`` is
``User-agent: *  Disallow: /`` (only LinkedInBot is allowed), so the polite
client answers ``robots_disallowed`` for every SmartRecruiters target.  The
collector is complete and tested, but the targets stay ``enabled: false`` in
``targets/ats.json``; we do not work around robots.txt (R2/R3).

The list endpoint carries no description and no compensation; those need one
request per posting (not done: robots).  ``releasedDate`` is the employer
posting date.  An unknown company slug answers 200 with ``totalFound: 0``
(indistinguishable from an empty board) -> coverage ``empty``.
"""

from __future__ import annotations

import logging

from direct.collectors.ats_common import (
    Notes, canonical_url, entry, fail_entry, join_locations, param_int, parse_json, slug_of,
)
from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.models import NormalizedRole, Target

log = logging.getLogger(__name__)

API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
PAGE_SIZE = 100
DEFAULT_MAX_PAGES = 30


@register_collector("smartrecruiters")
class SmartRecruitersCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        notes = Notes()
        slug = slug_of(target)
        if not slug:
            notes.add("error", "target.params.slug missing")
            return CollectResult([], entry(target, "error", notes=notes))
        max_pages = param_int(target, "max_pages", DEFAULT_MAX_PAGES)
        roles: dict[str, NormalizedRole] = {}
        skipped = pages = offset = 0
        total = None
        last_http = None
        while True:
            if pages >= max_pages:
                notes.add("pages", pages)
                notes.add("roles", len(roles))
                notes.add("cap_hit", f"max_pages={max_pages} total_found={total}")
                return CollectResult(list(roles.values()), entry(
                    target, "error", http_status=last_http, count=len(roles), notes=notes))
            res = client.get(API.format(slug=slug), params={"limit": PAGE_SIZE, "offset": offset})
            last_http = res.status
            if not res.ok:
                notes.add("pages", pages)
                if roles:
                    notes.add("partial", f"{len(roles)} roles before failure")
                return CollectResult(list(roles.values()), fail_entry(target, res, notes))
            data, err = parse_json(res)
            content = data.get("content") if isinstance(data, dict) else None
            if err or not isinstance(content, list):
                notes.add("pages", pages)
                notes.add("error", err or "unexpected response shape (no content list)")
                return CollectResult(list(roles.values()), entry(
                    target, "error", http_status=res.status, count=len(roles), notes=notes))
            pages += 1
            if isinstance(data.get("totalFound"), int):
                total = data["totalFound"]
            if not content:
                break
            before = len(roles)
            for item in content:
                role = self._role(target, slug, item)
                if role is None:
                    skipped += 1
                else:
                    roles[role.url] = role
            if len(roles) == before and not skipped:
                notes.add("pagination_stalled", f"offset={offset}")
                break
            offset += len(content)
            if total is not None and offset >= total:
                break
        notes.add("pages", pages)
        notes.add("roles", len(roles))
        if total is not None:
            notes.add("total_found", total)
        if skipped:
            notes.add("skipped_invalid", skipped)
        if not roles:
            notes.add("note", "no postings (an unknown company slug also answers totalFound=0)")
        return CollectResult(list(roles.values()), entry(
            target, "ok" if roles else "empty", http_status=last_http, count=len(roles), notes=notes))

    @staticmethod
    def _role(target: Target, slug: str, item) -> "NormalizedRole | None":
        if not isinstance(item, dict):
            return None
        title, posting_id = item.get("name"), item.get("id")
        if not isinstance(title, str) or not title.strip() or not posting_id:
            return None
        url = canonical_url(item.get("postingUrl")) or f"https://jobs.smartrecruiters.com/{slug}/{posting_id}"
        loc = item.get("location") if isinstance(item.get("location"), dict) else {}
        location = loc.get("fullLocation") or join_locations(loc.get("city"), loc.get("region"), (loc.get("country") or "").upper())
        extra: dict = {}
        for key in ("department", "function", "typeOfEmployment", "experienceLevel"):
            val = item.get(key)
            label = val.get("label") if isinstance(val, dict) else val
            if label:
                extra[key] = label
        if item.get("refNumber"):
            extra["requisition_id"] = item["refNumber"]
        remote = True if loc.get("remote") is True else (False if loc.get("remote") is False else None)
        return NormalizedRole(
            url=url,
            company=target.company,
            title=title.strip(),
            location=location,
            ats=target.ats,
            posted_at=item.get("releasedDate"),
            external_id=f"smartrecruiters:{slug}:{posting_id}",
            remote=remote,
            extra=extra,
        )
