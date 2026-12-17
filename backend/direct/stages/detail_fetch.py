"""Stage 15: fill description / comp / employer posting date for Workday roles.

Workday's list endpoint returns the title and a relative "Posted 3 Days Ago"
only.  For roles that SURVIVED the cheap (title) knockouts this stage fetches
the CXS posting-detail JSON::

    GET https://<host>/wday/cxs/<slug>/<board><externalPath>

and fills ``description`` (plain text), the employer ``startDate`` as
``posted_at``, the full location list when the list only said "2 Locations",
``remote`` and, when the JD quotes a pay range, comp (marked
``extra['comp_source'] == 'text'``).

Rules
* only roles with ``ats == "workday"``, not knocked out, without a stored or
  collected description, and carrying the CXS coordinates the Workday
  collector leaves in ``role.extra`` are fetched; everything else is untouched.
* at most ``detail_fetch_cap`` requests per run (``ctx.run_flags``, then env
  ``DIRECT_DETAIL_FETCH_CAP``, default 150).  New roles go first.  Roles left
  over are reported, never silently dropped: ``cut_counts['detail_fetch.skipped_cap']``,
  ``pr.flags['detail_fetch'] = 'skipped_cap'``, ``ctx.run_flags['detail_fetch.skipped_cap']``
  and a ``degraded`` coverage flag.  The ones with a lane title are counted
  separately (``detail_fetch.skipped_cap_lane``, same name in ``ctx.run_flags``
  and in the degraded message): those are the roles the owner most wants scored.
* responses are cached on disk by content hash (``sha256(url + role content
  hash)`` under ``<client.cache_dir>/workday_detail``): a role whose cached
  detail exists costs no request (``detail_fetch.cache_hit``); a changed
  title/location changes the hash and refetches.
* 429 / bot challenge / robots on a host halts detail fetching for that host
  for the rest of the run (``detail_fetch.host_halted``); nothing is retried
  beyond the client's policy and nothing is worked around.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from direct.collectors.ats_common import apply_comp, failure_status, html_to_text, join_locations, parse_json
from direct.collectors.ats_workday import api_base, role_endpoints
from direct.models import PipelineRole, iso_utc
from direct.scoring import titles
from direct.stages.base import Stage, StageContext, register_stage

log = logging.getLogger(__name__)

DEFAULT_CAP = 150
CAP_ENV_VAR = "DIRECT_DETAIL_FETCH_CAP"
CACHE_SUBDIR = "workday_detail"
_HALT = ("rate_limited", "blocked", "robots_disallowed")


def resolve_cap(ctx: StageContext) -> int:
    for raw in ((ctx.run_flags or {}).get("detail_fetch_cap"), os.environ.get(CAP_ENV_VAR)):
        if raw in (None, ""):
            continue
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            log.warning("detail_fetch: ignoring non-integer cap")
    return DEFAULT_CAP


_UNKNOWN_TIER = 99
_NO_AGE = float("inf")


def _epoch(value) -> Optional[float]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def is_lane_title(ctx: StageContext, pr: PipelineRole) -> bool:
    """Same lane test (and flag) the title knockouts and the semantic stage use."""
    if "lane_title" not in pr.flags:
        pr.flags["lane_title"] = bool(titles.lane_match(pr.title, ctx.candidate.lane_titles))
    return bool(pr.flags["lane_title"])


def _tiers(ctx: StageContext) -> dict:
    return {getattr(t, "company", None): getattr(t, "tier", _UNKNOWN_TIER) for t in (ctx.targets or [])}


def fetch_priority(ctx: StageContext, pr: PipelineRole, tiers: Optional[dict] = None) -> tuple:
    """Sort key (lower is fetched first): lane title, company tier (0 best, unknown
    last), age (newest first: employer ``posted_at``, else the time we first saw the
    role, else unknown last), new before known, then the url so the order is stable."""
    tiers = _tiers(ctx) if tiers is None else tiers
    when = _epoch(pr.role.posted_at) or _epoch((pr.prior or {}).get("first_seen_at"))
    if when is None and pr.is_new:
        when = ctx.now.timestamp() if hasattr(ctx.now, "timestamp") else _epoch(ctx.now)
    return (0 if is_lane_title(ctx, pr) else 1, tiers.get(pr.company, _UNKNOWN_TIER),
            -when if when is not None else _NO_AGE, 0 if pr.is_new else 1, pr.url)


def _cache_dir(client) -> Optional[Path]:
    base = getattr(client, "cache_dir", None)
    return Path(base) / CACHE_SUBDIR if base else None


def _cache_path(directory: Optional[Path], pr: PipelineRole) -> Optional[Path]:
    if directory is None:
        return None
    key = hashlib.sha256(f"{pr.url}\n{pr.role.content_hash}".encode("utf-8")).hexdigest()
    return directory / f"{key}.json"


def _cache_read(path: Optional[Path]) -> Optional[dict]:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("description") else None


def _cache_write(path: Optional[Path], payload: dict) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, path)
    except OSError as exc:
        log.debug("detail cache not written: %s", exc)


def parse_detail(data) -> Optional[dict]:
    """Normalise a CXS detail document; None when it carries no posting info."""
    info = data.get("jobPostingInfo") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        return None
    description = html_to_text(info.get("jobDescription"))
    extras = [x for x in (info.get("additionalLocations") or []) if isinstance(x, str)]
    return {
        "description": description,
        "posted_at": iso_utc(info.get("startDate")),
        "location": join_locations(info.get("location"), *extras),
        "remote": str(info.get("remoteType") or "").lower().startswith("remote") or None,
    }


def apply_detail(pr: PipelineRole, detail: dict) -> None:
    role = pr.role
    role.description = detail["description"]
    if detail.get("posted_at"):
        role.posted_at = detail["posted_at"]
    if role.extra.get("multi_location") and detail.get("location"):
        role.location = detail["location"]
    if detail.get("remote"):
        role.remote = True
    if role.comp_min is None:
        role.comp_min, role.comp_max = apply_comp(role.extra, None, None, role.description)
    role.extra["detail_fetched"] = True
    role.refresh_hash()


@register_stage
class DetailFetchStage(Stage):
    name = "detail_fetch"
    order = 15

    def apply(self, ctx: StageContext, roles: list[PipelineRole]) -> list[PipelineRole]:
        eligible = [pr for pr in roles
                    if pr.role.ats == "workday" and not pr.knocked_out and not pr.description]
        if not eligible:
            return roles
        tiers = _tiers(ctx)
        eligible.sort(key=lambda pr: fetch_priority(ctx, pr, tiers))
        cap = resolve_cap(ctx)
        cache = _cache_dir(ctx.client)
        fetched = skipped_cap = skipped_lane = 0
        halted: dict[str, str] = {}
        halted_skips = 0
        for pr in eligible:
            coords = role_endpoints(pr.role)
            if coords is None:
                ctx.cut(self.name, "no_endpoint")
                continue
            path = _cache_path(cache, pr)
            cached = _cache_read(path)
            if cached is not None:
                apply_detail(pr, cached)
                ctx.cut(self.name, "cache_hit")
                continue
            host = coords["wd_host"]
            if host in halted:
                halted_skips += 1
                pr.flags["detail_fetch"] = f"host_halted:{halted[host]}"
                continue
            if fetched >= cap:
                skipped_cap += 1
                skipped_lane += is_lane_title(ctx, pr)
                pr.flags["detail_fetch"] = "skipped_cap"
                continue
            fetched += 1
            url = api_base(host, coords["wd_slug"], coords["wd_board"]) + coords["wd_path"]
            res = ctx.client.get(url)
            if not res.ok:
                status = failure_status(res)
                if status in _HALT:
                    halted[host] = status
                    pr.flags["detail_fetch"] = f"host_halted:{status}"
                    ctx.cut(self.name, "host_halted")
                else:
                    ctx.cut(self.name, "not_found" if status == "not_found" else "error")
                continue
            data, err = parse_json(res)
            detail = None if err else parse_detail(data)
            if detail is None or not detail["description"]:
                ctx.cut(self.name, "error")
                continue
            _cache_write(path, detail)
            apply_detail(pr, detail)
            ctx.cut(self.name, "fetched")
        if skipped_cap:
            ctx.cut(self.name, "skipped_cap", skipped_cap)
            ctx.run_flags["detail_fetch.skipped_cap"] = skipped_cap
            ctx.cut(self.name, "skipped_cap_lane", skipped_lane)
            ctx.run_flags["detail_fetch.skipped_cap_lane"] = skipped_lane
            lane_note = f" ({skipped_lane} lane-title role(s) left unfetched)" if skipped_lane else ""
            ctx.degrade(self.name, f"cap {cap} reached; {skipped_cap} workday role(s) left without a description{lane_note}")
        if halted:
            if halted_skips:
                ctx.cut(self.name, "host_halted", halted_skips)
            ctx.degrade(self.name, "halted for " + ", ".join(f"{h} ({s})" for h, s in sorted(halted.items())))
        return roles
