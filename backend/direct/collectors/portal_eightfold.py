"""Eightfold career sites (``<tenant>.eightfold.ai`` or a branded host).

Decision record: ``backend/direct/docs/portals.md`` (2026-12-16).  Eightfold
tenants publish ``robots.txt`` with explicit ``Allow: /api/apply`` and
``Allow: /api/pcsx`` lines, and the public careers page itself calls these
unauthenticated JSON endpoints.  Which one answers is per tenant, so the target
says which to use and the collector NEVER falls back to the other one after a
refusal (a 403 is recorded as ``blocked``; see CONTRACT section 3):

``api = "apply_v2"`` (default)
    ``GET /api/apply/v2/jobs?domain=<d>&query=<q>&start=<n>&num=<k>`` ->
    ``{"positions": [...], "count": N}``; detail ``GET /api/apply/v2/jobs/<id>?domain=<d>``.
``api = "pcsx"``
    ``GET /api/pcsx/search?domain=<d>&query=<q>&start=<n>`` ->
    ``{"data": {"positions": [...], "count": N}}`` (10 per page);
    detail ``GET /api/pcsx/position_details?position_id=<id>&domain=<d>&hl=en``.

Target params: ``host`` and ``domain`` (required), ``api``, ``queries``
(default: the lane title searches), ``max_pages`` (per query, default 10),
``page_size`` (apply_v2 only, default 10), ``detail_limit`` (new descriptions
fetched per run, default 30), ``sort_by`` (optional, sent verbatim).

Completeness: a search that has more pages than ``max_pages`` or a page that
fails half way makes the result PARTIAL: coverage is ``error`` (``cap_hit=...``)
or the failure status, never ``ok``, so nothing is closed on a partial window.
Roles found before the failure are still returned.

``parse_page`` and ``parse_position`` are also what ``scrapers/eightfold.py``
reads the same sites with.
"""

from __future__ import annotations

import logging
from typing import Optional

from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.collectors.portal_common import (
    LANE_QUERIES, DetailCache, Notes, entry, fail_notes, failure_status, parse_comp_text, parse_json,
    param_int, param_str, param_list, valid_host,
)
from direct.models import NormalizedRole, Target, iso_utc

log = logging.getLogger(__name__)

APIS = ("apply_v2", "pcsx")
_HALT = ("rate_limited", "blocked", "robots_disallowed")


def _location(pos: dict) -> str:
    locs = pos.get("locations")
    if isinstance(locs, list):
        names = [str(x).strip() for x in locs if isinstance(x, str) and x.strip()]
        if names:
            return "; ".join(names)
    loc = pos.get("location")
    return loc.strip() if isinstance(loc, str) else ""


def _remote(pos: dict, location: str) -> Optional[bool]:
    option = str(pos.get("workLocationOption") or pos.get("work_location_option") or "").lower()
    if option == "remote" or location.lower().startswith("remote"):
        return True
    if option in ("onsite", "hybrid"):
        return False
    return None


def parse_page(data, api: str) -> tuple[Optional[list], Optional[int]]:
    """``(positions, total)`` or ``(None, None)`` when the payload has the wrong shape."""
    body = data.get("data") if api == "pcsx" and isinstance(data, dict) else data
    if not isinstance(body, dict):
        return None, None
    positions = body.get("positions")
    if not isinstance(positions, list):
        return None, None
    total = body.get("count")
    return positions, total if isinstance(total, int) and not isinstance(total, bool) else None


@register_collector("eightfold")
class EightfoldCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        host = param_str(target, "host")
        domain = param_str(target, "domain")
        api = param_str(target, "api", "apply_v2")
        if not valid_host(host) or not domain or api not in APIS:
            return CollectResult([], entry(target, "error", notes=_notes("invalid_params")))
        queries = param_list(target, "queries", LANE_QUERIES)
        max_pages = param_int(target, "max_pages", 10, minimum=1, maximum=200)
        page_size = param_int(target, "page_size", 10, minimum=1, maximum=50)
        detail_limit = param_int(target, "detail_limit", 30, minimum=0, maximum=500)
        sort_by = param_str(target, "sort_by")
        base = f"https://{host}"

        notes = Notes()
        roles: dict[str, NormalizedRole] = {}
        raw: dict[str, dict] = {}
        invalid = pages = 0
        incomplete: Optional[str] = None  # failure status, or "error" for cap_hit
        last_http: Optional[int] = None

        for query in queries:
            start = 0
            page_idx = 0
            while True:
                if page_idx >= max_pages:
                    notes.add("cap_hit", f"max_pages={max_pages} query={query!r} start={start}")
                    incomplete = incomplete or "error"
                    break
                params = {"domain": domain, "query": query, "start": start}
                if api == "apply_v2":
                    params["num"] = page_size
                if sort_by:
                    params["sort_by"] = sort_by
                url = f"{base}/api/apply/v2/jobs" if api == "apply_v2" else f"{base}/api/pcsx/search"
                res = client.get(url, params=params)
                pages += 1
                page_idx += 1
                last_http = res.status or last_http
                if not res.ok:
                    incomplete = failure_status(res)
                    fail_notes(res, notes)
                    break
                data, why = parse_json(res)
                positions, total = parse_page(data, api) if why is None else (None, None)
                if positions is None:
                    incomplete = "error"
                    notes.add("malformed", why or "unexpected payload shape")
                    break
                for pos in positions:
                    role = parse_position(pos, target, host, domain, api)
                    if role is None:
                        invalid += 1
                        continue
                    if role.url not in roles:
                        roles[role.url] = role
                        raw[role.url] = pos
                if not positions:
                    break
                start += len(positions)
                if total is not None and start >= total:
                    break
            if incomplete in _HALT or incomplete == "timeout":
                break  # never keep hammering a host that refused or timed out

        notes.add("pages", pages)
        notes.add("queries", len(queries))
        if invalid:
            notes.add("skipped_invalid", invalid)

        if roles:
            self._fill_details(client, target, roles, raw, host, domain, api, detail_limit, notes)
        if incomplete:
            notes.add("roles", len(roles))
            return CollectResult(list(roles.values()), entry(target, incomplete, http_status=last_http,
                                                             count=len(roles), notes=notes))
        notes.add("roles", len(roles))
        status = "ok" if roles else "empty"
        return CollectResult(list(roles.values()), entry(target, status, http_status=last_http,
                                                         count=len(roles), notes=notes))

    # ------------------------------------------------------------------ #

    def _fill_details(self, client, target, roles, raw, host, domain, api, limit, notes) -> None:
        cache = DetailCache(client)
        ordered = sorted(roles.values(), key=lambda r: r.posted_at or "", reverse=True)
        fetched = cached = failed = skipped = 0
        halted: Optional[str] = None
        for role in ordered:
            pos = raw[role.url]
            pid = pos.get("id")
            marker = pos.get("t_update") or pos.get("postedTs") or pos.get("creationTs") or ""
            key = DetailCache.key(role.url, marker, api)
            hit = cache.get(key)
            if hit is not None:
                _apply_detail(role, hit.get("description", ""))
                cached += 1
                continue
            if halted or fetched >= limit:
                skipped += 1
                continue
            if api == "apply_v2":
                res = client.get(f"https://{host}/api/apply/v2/jobs/{pid}", params={"domain": domain})
            else:
                res = client.get(f"https://{host}/api/pcsx/position_details",
                                 params={"position_id": pid, "domain": domain, "hl": "en"})
            fetched += 1
            if not res.ok:
                status = failure_status(res)
                if status in _HALT:
                    halted = status
                failed += 1
                continue
            data, why = parse_json(res)
            body = data.get("data") if api == "pcsx" and isinstance(data, dict) else data
            desc = None
            if why is None and isinstance(body, dict):
                desc = body.get("jobDescription") if api == "pcsx" else body.get("job_description")
            if not isinstance(desc, str):
                failed += 1
                continue
            cache.put(key, {"description": desc})
            _apply_detail(role, desc)
        if cached:
            notes.add("detail_cached", cached)
        if fetched:
            notes.add("detail_fetched", fetched)
        if failed:
            notes.add("detail_failed", failed)
        if skipped:
            notes.add("detail_skipped_cap", skipped)
        if halted:
            notes.add("detail_halted", halted)


def _notes(*items: str) -> Notes:
    n = Notes()
    for item in items:
        n.add(item)
    return n


def _apply_detail(role: NormalizedRole, description: str) -> None:
    if not description:
        return
    role.description = description
    comp = parse_comp_text(description)
    if comp and role.comp_min is None:
        role.comp_min, role.comp_max = comp
        role.extra["comp_source"] = "text"
        role.extra.setdefault("comp_currency", "USD")
    role.refresh_hash()


def parse_position(pos, target: Target, host: str, domain: str, api: str) -> Optional[NormalizedRole]:
    """One listed posting as a role; None without an id and a title."""
    if not isinstance(pos, dict):
        return None
    pid = pos.get("id")
    title = pos.get("name")
    if isinstance(title, str):
        title = title.strip()
    if pid in (None, "") or isinstance(pid, bool) or not title:
        return None
    location = _location(pos)
    if api == "pcsx":
        posted = iso_utc(pos.get("postedTs"))
        req = pos.get("displayJobId") or pos.get("atsJobId")
        dept = pos.get("department")
    else:
        posted = iso_utc(pos.get("t_create"))
        req = pos.get("display_job_id") or pos.get("ats_job_id")
        dept = pos.get("department")
    extra = {"portal": "eightfold", "api": api, "domain": domain, "host": host}
    if req:
        extra["req_id"] = str(req)
    if dept:
        extra["department"] = str(dept)
    if pos.get("t_update"):
        extra["updated_at"] = iso_utc(pos.get("t_update"))
    return NormalizedRole(
        url=f"https://{host}/careers/job/{pid}",
        company=target.company,
        title=str(title),
        location=location,
        ats=target.ats,
        posted_at=posted,
        remote=_remote(pos, location),
        external_id=f"eightfold:{host}:{pid}",
        extra=extra,
    )
