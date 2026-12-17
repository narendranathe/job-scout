"""BambooHR careers collector (``<slug>.bamboohr.com/careers/list`` + detail).

``/careers/list`` is a single document (``result`` list) without a JD or a
date; ``/careers/<id>/detail`` carries ``description``, ``datePosted`` and
sometimes ``compensation``.  Boards are small, so the collector fetches up to
``params.detail_cap`` (default 40) details per run; hitting the cap is
reported (``detail_skipped_cap=N``) but the roles are still returned (the
list itself is complete).  The role safety cap is ``params.max_roles``
(default 1000; hit => ``cap_hit=...``, coverage ``error``).

A rate limit / block while fetching details stops the detail fetching for the
run (``detail_stopped=rate_limited``) without failing the list.

A retired slug does not answer 404: BambooHR redirects to its marketing site
(``www.bamboohr.com``, HTML).  That is detected (final host differs, or the
body is not JSON from a redirect) and reported as ``not_found``.
"""

from __future__ import annotations

import logging

from direct.collectors.ats_common import (
    Notes, apply_comp, entry, fail_entry, failure_status, host_of, html_to_text,
    join_locations, param_int, parse_json, slug_of,
)
from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.models import NormalizedRole, Target

log = logging.getLogger(__name__)

DEFAULT_MAX_ROLES = 1000
DEFAULT_DETAIL_CAP = 40


def _location(item: dict) -> str:
    loc = item.get("location") if isinstance(item.get("location"), dict) else {}
    ats_loc = item.get("atsLocation") if isinstance(item.get("atsLocation"), dict) else {}
    parts = [loc.get("city"), loc.get("state") or ats_loc.get("state") or ats_loc.get("province"), ats_loc.get("country")]
    return ", ".join(p for p in parts if isinstance(p, str) and p.strip())


@register_collector("bamboohr")
class BambooHRCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        notes = Notes()
        slug = slug_of(target)
        if not slug:
            notes.add("error", "target.params.slug missing")
            return CollectResult([], entry(target, "error", notes=notes))
        host = f"{slug}.bamboohr.com"
        res = client.get(f"https://{host}/careers/list", headers={"Accept": "application/json"})
        if not res.ok:
            return CollectResult([], fail_entry(target, res, notes))
        if host_of(res.url) != host:
            notes.add("redirected_to", host_of(res.url))
            notes.add("note", "slug retired or moved (BambooHR redirects unknown tenants to its marketing site)")
            return CollectResult([], entry(target, "not_found", http_status=res.status, notes=notes))
        data, err = parse_json(res)
        items = data.get("result") if isinstance(data, dict) else None
        if err or not isinstance(items, list):
            notes.add("error", err or "unexpected response shape (no result list)")
            return CollectResult([], entry(target, "error", http_status=res.status, notes=notes))

        cap = param_int(target, "max_roles", DEFAULT_MAX_ROLES)
        detail_cap = param_int(target, "detail_cap", DEFAULT_DETAIL_CAP, minimum=0)
        roles: list[NormalizedRole] = []
        skipped = fetched = skipped_cap = 0
        stopped = None
        for item in items[:cap]:
            role = self._role(target, host, item)
            if role is None:
                skipped += 1
                continue
            if stopped is None and fetched < detail_cap:
                fetched += 1
                stopped = self._fill_detail(client, host, item, role)
            elif stopped is None:
                skipped_cap += 1
            roles.append(role)
        notes.add("pages", 1)
        notes.add("roles", len(roles))
        notes.add("details_fetched", fetched)
        if skipped_cap:
            notes.add("detail_skipped_cap", skipped_cap)
        if stopped:
            notes.add("detail_stopped", stopped)
        if skipped:
            notes.add("skipped_invalid", skipped)
        if len(items) > cap:
            notes.add("cap_hit", f"max_roles={cap} board_total={len(items)}")
            return CollectResult(roles, entry(target, "error", http_status=res.status, count=len(roles), notes=notes))
        return CollectResult(roles, entry(target, "ok" if roles else "empty",
                                          http_status=res.status, count=len(roles), notes=notes))

    @staticmethod
    def _role(target: Target, host: str, item) -> "NormalizedRole | None":
        if not isinstance(item, dict):
            return None
        title = item.get("jobOpeningName") or item.get("name")
        job_id = item.get("id")
        if not isinstance(title, str) or not title.strip() or job_id in (None, ""):
            return None
        extra: dict = {}
        if item.get("departmentLabel"):
            extra["department"] = item["departmentLabel"]
        if item.get("employmentStatusLabel"):
            extra["employmentType"] = item["employmentStatusLabel"]
        remote = True if item.get("isRemote") is True else None
        return NormalizedRole(
            url=f"https://{host}/careers/{job_id}",
            company=target.company,
            title=title.strip(),
            location=_location(item),
            ats=target.ats,
            external_id=f"bamboohr:{host.split('.')[0]}:{job_id}",
            remote=remote,
            extra=extra,
        )

    @staticmethod
    def _fill_detail(client, host: str, item: dict, role: NormalizedRole):
        """Fill description/date/comp from the detail JSON.  Returns a stop
        reason (``rate_limited`` / ``blocked`` / ``robots_disallowed``) when
        further detail requests must not be made, else ``None``."""
        res = client.get(f"https://{host}/careers/{item['id']}/detail", headers={"Accept": "application/json"})
        if not res.ok:
            status = failure_status(res)
            return status if status in ("rate_limited", "blocked", "robots_disallowed") else None
        data, err = parse_json(res)
        opening = None
        if not err and isinstance(data, dict):
            result = data.get("result")
            opening = result.get("jobOpening") if isinstance(result, dict) else None
        if not isinstance(opening, dict):
            return None
        role.description = html_to_text(opening.get("description"))
        if opening.get("datePosted"):
            from direct.models import iso_utc

            role.posted_at = iso_utc(opening["datePosted"])
        comp_text = opening.get("compensation")
        comp_blob = (comp_text if isinstance(comp_text, str) else "") + "\n" + role.description
        role.comp_min, role.comp_max = apply_comp(role.extra, None, None, comp_blob)  # free text: marked "text"
        if not role.location:
            loc = opening.get("location") if isinstance(opening.get("location"), dict) else {}
            role.location = join_locations(loc.get("city"), loc.get("state"), loc.get("addressCountry"))
        role.refresh_hash()
        return None
