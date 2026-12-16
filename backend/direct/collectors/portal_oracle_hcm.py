"""Oracle HCM "Candidate Experience" career sites (``<tenant>.fa.<dc>.oraclecloud.com``).

Decision record: ``backend/direct/docs/portals.md`` (2026-12-16).  The public
Candidate Experience page loads its listings from an unauthenticated REST
resource::

    GET https://<host>/hcmRestApi/resources/latest/recruitingCEJobRequisitions
        ?onlyData=true&expand=requisitionList.secondaryLocations
        &finder=findReqs;siteNumber=<site>,limit=<n>,offset=<o>,keyword="<q>",sortBy=POSTING_DATES_DESC

The shape (``items[0].requisitionList[]`` + ``items[0].TotalJobsCount``) was
verified live on 2026-12-16.  Whether a tenant may be read is an EMPLOYER
decision (robots.txt and the employer's terms), so the collector is generic and
ships with no enabled tenant; enable one in ``targets/local.json`` after
reviewing it.  The list payload only carries ``ShortDescriptionStr`` (a
summary), so ``description`` is that summary and ``extra["description_is_summary"]``
is set; the full-detail resource was not verified and is not used.

Target params: ``host`` and ``site`` (the CX site number, required), ``lang``
(default ``en``), ``queries`` (default: lane title searches), ``limit``
(page size, default 25), ``max_pages`` (per query, default 10).  Cap or
mid-way failure => partial => never ``ok`` (see ``portal_eightfold``).
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.collectors.portal_common import (
    LANE_QUERIES, Notes, entry, fail_notes, failure_status, param_int, param_list, param_str,
    parse_comp_text, parse_json, valid_host,
)
from direct.models import NormalizedRole, Target, iso_utc

log = logging.getLogger(__name__)

_SITE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HALT = ("rate_limited", "blocked", "robots_disallowed", "timeout")


def _finder(site: str, limit: int, offset: int, keyword: str) -> str:
    kw = keyword.replace('"', " ").replace(",", " ").replace(";", " ").strip()
    return f'findReqs;siteNumber={site},limit={limit},offset={offset},keyword="{kw}",sortBy=POSTING_DATES_DESC'


@register_collector("oracle_hcm")
class OracleHcmCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        host = param_str(target, "host")
        site = param_str(target, "site")
        lang = param_str(target, "lang", "en") or "en"
        if not valid_host(host) or not site or not _SITE_RE.match(site) or not re.match(r"^[A-Za-z_-]{2,8}$", lang):
            n = Notes()
            n.add("invalid_params")
            return CollectResult([], entry(target, "error", notes=n))
        queries = param_list(target, "queries", LANE_QUERIES)
        limit = param_int(target, "limit", 25, minimum=1, maximum=50)
        max_pages = param_int(target, "max_pages", 10, minimum=1, maximum=100)
        url = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"

        notes = Notes()
        roles: dict[str, NormalizedRole] = {}
        pages = invalid = 0
        incomplete: Optional[str] = None
        last_http: Optional[int] = None

        for query in queries:
            offset = 0
            page_idx = 0
            while True:
                if page_idx >= max_pages:
                    notes.add("cap_hit", f"max_pages={max_pages} query={query!r} offset={offset}")
                    incomplete = incomplete or "error"
                    break
                res = client.get(url, params={
                    "onlyData": "true",
                    "expand": "requisitionList.secondaryLocations",
                    "finder": _finder(site, limit, offset, query),
                })
                pages += 1
                page_idx += 1
                last_http = res.status or last_http
                if not res.ok:
                    incomplete = failure_status(res)
                    fail_notes(res, notes)
                    break
                data, why = parse_json(res)
                items = data.get("items") if why is None and isinstance(data, dict) else None
                block = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
                reqs = block.get("requisitionList") if block else None
                if why is not None or not isinstance(items, list) or (block is not None and not isinstance(reqs, list)):
                    incomplete = "error"
                    notes.add("malformed", why or "unexpected payload shape")
                    break
                reqs = reqs or []
                for req in reqs:
                    role = _normalize(req, target, host, site, lang)
                    if role is None:
                        invalid += 1
                        continue
                    roles.setdefault(role.url, role)
                total = block.get("TotalJobsCount") if block else 0
                if not reqs:
                    break
                offset += len(reqs)
                if isinstance(total, int) and not isinstance(total, bool) and offset >= total:
                    break
            if incomplete in _HALT:
                break

        notes.add("pages", pages)
        notes.add("queries", len(queries))
        notes.add("roles", len(roles))
        if invalid:
            notes.add("skipped_invalid", invalid)
        if incomplete:
            return CollectResult(list(roles.values()), entry(target, incomplete, http_status=last_http,
                                                             count=len(roles), notes=notes))
        status = "ok" if roles else "empty"
        return CollectResult(list(roles.values()), entry(target, status, http_status=last_http,
                                                         count=len(roles), notes=notes))


def _normalize(req, target: Target, host: str, site: str, lang: str) -> Optional[NormalizedRole]:
    if not isinstance(req, dict):
        return None
    rid = req.get("Id")
    title = req.get("Title")
    if isinstance(title, str):
        title = title.strip()
    if rid in (None, "") or isinstance(rid, bool) or not title:
        return None
    names = [str(req.get("PrimaryLocation") or "").strip()]
    for sec in req.get("secondaryLocations") or []:
        if isinstance(sec, dict) and isinstance(sec.get("Name"), str):
            names.append(sec["Name"].strip())
    seen: list[str] = []
    for n in names:
        if n and n not in seen:
            seen.append(n)
    location = "; ".join(seen)
    wtype = re.sub(r"[^A-Z]", "", str(req.get("WorkplaceTypeCode") or req.get("WorkplaceType") or "").upper())
    remote: Optional[bool] = True if "REMOTE" in wtype else (False if ("ONSITE" in wtype or "HYBRID" in wtype) else None)
    summary = req.get("ShortDescriptionStr")
    summary = summary if isinstance(summary, str) else ""
    role = NormalizedRole(
        url=f"https://{host}/hcmUI/CandidateExperience/{lang}/sites/{site}/job/{rid}",
        company=target.company,
        title=str(title),
        location=location,
        ats=target.ats,
        posted_at=iso_utc(req.get("PostedDate")),
        description=summary,
        remote=remote,
        external_id=f"oracle_hcm:{host}:{rid}",
        extra={"portal": "oracle_hcm", "site": site, "description_is_summary": True},
    )
    comp = parse_comp_text(summary)
    if comp:
        role.comp_min, role.comp_max = comp
        role.extra["comp_source"] = "text"
        role.extra["comp_currency"] = "USD"
    return role
