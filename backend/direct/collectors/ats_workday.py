"""Workday CXS jobs collector (``POST https://<host>/wday/cxs/<slug>/<board>/jobs``).

Search
    One search per lane title (``candidate.lane_titles``; precedence: the
    constructor's ``lane_titles``, ``ctx.flags['lane_titles']``,
    ``target.params['search_terms']``, then ``direct.config.load_candidate()``),
    paged 20 at a time.  Workday returns ``total`` only on the first page, so
    paging ends on an empty/short page or when ``offset >= total``.  Results
    are de-duplicated by ``externalPath`` across terms.

Safety caps (reported in coverage detail as ``cap_hit=...``)
    ``params.max_pages`` (default 15) pages per term and
    ``params.max_requests`` (default 90) page requests per target and run.
    Workday search is relevance-ranked "top N per lane term" by design, so a
    cap hit does NOT downgrade the status (a 1000-hit employer would
    otherwise raise a permanent alarm); the note keeps it visible.

Tenant resilience
    If the configured instance answers 404/422 or redirects to another host,
    up to ``MAX_PROBES`` (4) other ``wd<N>`` instances are probed in
    ``INSTANCE_ORDER`` (instances that already answered 404/422 within the
    last week are skipped, so later runs reach the rest).  A hit is cached on
    disk (``<client.cache_dir>/workday_tenants.json``) and reported as
    coverage ``tenant_migrated`` with ``from=wdX to=wdY`` in detail and
    ``tenant_used`` set, on EVERY run until the target config is corrected.
    The status is not ``ok`` so ``reconcile_closed`` never closes anything
    while a tenant is migrated.  Role URLs contain the host, so a migration
    changes URLs; ``external_id`` (``workday:<slug>:<req id>``) is the stable
    identity across instances.

Politeness
    HTTP 429 (also answered together with a challenge page) -> coverage
    ``rate_limited`` and the target is dropped for this run; nothing is
    retried beyond the client's policy and nothing is worked around.

``posted_at`` stays ``None`` here: the list only says "Posted 3 Days Ago".
The relative text is kept in ``extra['posted_label']`` /
``extra['posted_estimate']`` and ``stages/detail_fetch.py`` fills the exact
employer ``startDate``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Optional

from direct.collectors.ats_common import (
    Notes, entry, failure_status, fail_entry, host_of, param_int, parse_json,
)
from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.models import NormalizedRole, Target

log = logging.getLogger(__name__)

PAGE_LIMIT = 20  # CXS maximum
MAX_PROBES = 4
#: Ordered by how often each instance hosts tenants; only the first MAX_PROBES
#: not-yet-failed ones are tried per run.
INSTANCE_ORDER = ("wd1", "wd5", "wd3", "wd501", "wd504", "wd12", "wd103")
FAILED_PROBE_TTL_DAYS = 7
DEFAULT_MAX_PAGES = 15
DEFAULT_MAX_REQUESTS = 90
FALLBACK_TERMS = ("data engineer",)
TENANT_CACHE_FILE = "workday_tenants.json"

_HOST_RE = re.compile(r"^([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com$")
_POSTED_RE = re.compile(r"posted\s+(\d+)(\+)?\s+days?\s+ago", re.I)
_REQ_RE = re.compile(r"_([A-Za-z]{0,3}-?\d[\w-]*)$")


# --------------------------------------------------------------------------- #
# Pure helpers (also used by stages/detail_fetch.py)
# --------------------------------------------------------------------------- #


def api_base(host: str, slug: str, board: str) -> str:
    return f"https://{host}/wday/cxs/{slug}/{board}"


def instance_of(host: str) -> Optional[str]:
    m = _HOST_RE.match(host or "")
    return m.group(2) if m else None


def posted_estimate(label: str, now) -> Optional[str]:
    """``YYYY-MM-DD`` implied by Workday's relative label, or None
    ("Posted 30+ Days Ago" has no upper bound; unknown text -> None)."""
    text = (label or "").strip().lower()
    if not text:
        return None
    if "today" in text:
        days = 0
    elif "yesterday" in text:
        days = 1
    else:
        m = _POSTED_RE.search(text)
        if not m or m.group(2):
            return None
        days = int(m.group(1))
    return (now - timedelta(days=days)).strftime("%Y-%m-%d")


def requisition_id(item: dict) -> Optional[str]:
    bullets = item.get("bulletFields")
    if isinstance(bullets, list) and bullets and isinstance(bullets[0], str) and bullets[0].strip():
        return bullets[0].strip()
    m = _REQ_RE.search(str(item.get("externalPath") or ""))
    return m.group(1) if m else None


def role_endpoints(role: NormalizedRole) -> Optional[dict]:
    """The CXS coordinates stored in ``role.extra`` by this collector."""
    extra = role.extra or {}
    if all(extra.get(k) for k in ("wd_host", "wd_slug", "wd_board", "wd_path")):
        return {k: extra[k] for k in ("wd_host", "wd_slug", "wd_board", "wd_path")}
    return None


# --------------------------------------------------------------------------- #
# Tenant cache (discovered instances, failed probes)
# --------------------------------------------------------------------------- #


class TenantCache:
    """Tiny JSON file ``{ "<slug>|<board>": {"instance", "from", "failed": {inst: iso}} }``."""

    def __init__(self, client) -> None:
        cache_dir = getattr(client, "cache_dir", None)
        self.path = Path(cache_dir) / TENANT_CACHE_FILE if cache_dir else None
        self.data: dict = {}
        if self.path is not None:
            try:
                loaded = json.loads(self.path.read_text("utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except (OSError, ValueError):
                self.data = {}

    @staticmethod
    def key(slug: str, board: str) -> str:
        return f"{slug}|{board}"

    def entry(self, slug: str, board: str) -> dict:
        item = self.data.get(self.key(slug, board))
        return item if isinstance(item, dict) else {}

    def update(self, slug: str, board: str, **fields) -> None:
        item = dict(self.entry(slug, board))
        item.update(fields)
        self.data[self.key(slug, board)] = item
        self._save()

    def drop_instance(self, slug: str, board: str) -> None:
        item = dict(self.entry(slug, board))
        if item.pop("instance", None) is not None:
            item.pop("from", None)
            self.data[self.key(slug, board)] = item
            self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=self.path.name + ".")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, sort_keys=True)
            os.replace(tmp, self.path)
        except OSError as exc:  # a cache that cannot be written must never fail a sweep
            log.debug("workday tenant cache not saved: %s", exc)


# --------------------------------------------------------------------------- #
# Collector
# --------------------------------------------------------------------------- #

_STOP = ("rate_limited", "blocked")


@register_collector("workday")
class WorkdayCollector(Collector):
    def __init__(self, lane_titles=None) -> None:
        self.lane_titles = list(lane_titles) if lane_titles else None

    # -- configuration ------------------------------------------------------

    def _terms(self, target: Target, ctx: CollectContext) -> tuple[list[str], str]:
        source, raw = "fallback", list(FALLBACK_TERMS)
        flags = getattr(ctx, "flags", None) or {}
        if self.lane_titles:
            source, raw = "constructor", self.lane_titles
        elif flags.get("lane_titles"):
            source, raw = "ctx.flags", list(flags["lane_titles"])
        elif (target.params or {}).get("search_terms"):
            source, raw = "target.params", list(target.params["search_terms"])
        else:
            try:
                from direct.config import load_candidate

                titles = list(load_candidate().lane_titles)
                if titles:
                    source, raw = "candidate", titles
            except Exception as exc:  # noqa: BLE001 - message may name config keys; log only the type
                log.warning("workday: lane titles unavailable (%s); using fallback term", type(exc).__name__)
        terms: list[str] = []
        for term in raw:
            if isinstance(term, str) and term.strip() and term.strip().lower() not in [t.lower() for t in terms]:
                terms.append(term.strip())
        return terms or list(FALLBACK_TERMS), source

    @staticmethod
    def _configured_host(params: dict, slug: str) -> tuple[str, Optional[str]]:
        host = params.get("host")
        if isinstance(host, str) and host.strip():
            host = host.strip().lower()
            return host, instance_of(host)
        inst = params.get("wd_instance")
        inst = inst.strip().lower() if isinstance(inst, str) and inst.strip() else "wd5"
        return f"{slug}.{inst}.myworkdayjobs.com", inst

    # -- one CXS page -------------------------------------------------------

    @staticmethod
    def _page(client, host: str, slug: str, board: str, term: str, offset: int):
        body = {"appliedFacets": {}, "limit": PAGE_LIMIT, "offset": offset, "searchText": term}
        return client.post(api_base(host, slug, board) + "/jobs", json=body)

    @staticmethod
    def _usable(res, host: str) -> bool:
        """A real CXS answer from the host we asked (not a redirected landing page)."""
        if not res.ok or host_of(res.url) != host:
            return False
        data, err = parse_json(res)
        return err is None and isinstance(data, dict) and isinstance(data.get("jobPostings"), list)

    @staticmethod
    def _needs_discovery(res, host: str) -> bool:
        return res.status in (404, 422) or (res.ok and host_of(res.url) != host)

    # -- main ----------------------------------------------------------------

    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        notes = Notes()
        params = target.params or {}
        slug = params.get("slug")
        board = params.get("wd_board")
        if not (isinstance(slug, str) and slug.strip() and isinstance(board, str) and board.strip()):
            notes.add("error", "target.params.slug / wd_board missing")
            return CollectResult([], entry(target, "error", notes=notes))
        slug, board = slug.strip(), board.strip()
        terms, terms_source = self._terms(target, ctx)
        max_pages = param_int(target, "max_pages", DEFAULT_MAX_PAGES)
        max_requests = param_int(target, "max_requests", DEFAULT_MAX_REQUESTS)
        configured_host, configured_inst = self._configured_host(params, slug)
        cache = TenantCache(client)
        cached_inst = cache.entry(slug, board).get("instance")

        # ---- first page of the first term doubles as the tenant check -------
        first_hosts = [configured_host]
        if cached_inst and cached_inst != configured_inst:
            first_hosts.insert(0, f"{slug}.{cached_inst}.myworkdayjobs.com")
        host, first_res, last_res, redirect_hint = None, None, None, None
        for candidate in first_hosts:
            res = self._page(client, candidate, slug, board, terms[0], 0)
            if self._usable(res, candidate):
                host, first_res = candidate, res
                break
            last_res = res
            if res.ok and host_of(res.url) != candidate:
                redirect_hint = host_of(res.url)
            if self._needs_discovery(res, candidate):
                continue
            # rate limit / block / timeout / 5xx / robots: not a tenant problem
            notes.add("terms", len(terms))
            if res.ok:
                notes.add("error", "unexpected response (not CXS JSON)")
                return CollectResult([], entry(target, "error", http_status=res.status, notes=notes))
            return CollectResult([], fail_entry(target, res, notes))

        probes_used = 0
        probe_log: list[str] = []
        if host is None:
            failed = cache.entry(slug, board).get("failed") or {}
            horizon = (ctx.now - timedelta(days=FAILED_PROBE_TTL_DAYS)).strftime("%Y-%m-%d")
            skip = {configured_inst, cached_inst}
            order = [i for i in INSTANCE_ORDER if i not in skip]
            fresh = [i for i in order if str(failed.get(i, "")) < horizon]
            candidates = fresh or order  # everything failed recently: start the rotation over
            probe_hosts: list[str] = []
            if redirect_hint and _HOST_RE.match(redirect_hint) and redirect_hint not in first_hosts:
                probe_hosts.append(redirect_hint)
            probe_hosts += [f"{slug}.{i}.myworkdayjobs.com" for i in candidates]
            for candidate in probe_hosts[:MAX_PROBES]:
                probes_used += 1
                res = self._page(client, candidate, slug, board, terms[0], 0)
                inst = instance_of(candidate)
                if self._usable(res, candidate):
                    host, first_res = candidate, res
                    probe_log.append(f"{inst}:ok")
                    break
                probe_log.append(f"{inst}:{res.status or failure_status(res)}")
                if failure_status(res) in _STOP and not res.ok:
                    notes.add("probes", f"{probes_used} ({', '.join(probe_log)})")
                    return CollectResult([], fail_entry(target, res, notes))
                if res.status in (404, 422) or (res.ok and host_of(res.url) != candidate):
                    cache.update(slug, board, failed={**failed, inst: ctx.now.strftime("%Y-%m-%d")})
                    failed = {**failed, inst: ctx.now.strftime("%Y-%m-%d")}
            if host is None:
                untried = max(0, len(candidates) - len(probe_hosts[:MAX_PROBES]))
                notes.add("configured_instance", f"{configured_inst} answered {last_res.status if last_res else '?'}")
                notes.add("probes", f"{probes_used} ({', '.join(probe_log)})")
                notes.add("probe_cap", f"max={MAX_PROBES} untried={untried}")
                return CollectResult([], entry(target, "not_found",
                                               http_status=last_res.status if last_res else None, notes=notes))

        found_inst = instance_of(host)
        migrated = bool(configured_inst and found_inst and found_inst != configured_inst)
        if migrated:
            cache.update(slug, board, instance=found_inst, **{"from": configured_inst})
            notes.add("tenant_migrated", f"from={configured_inst} to={found_inst}")
            notes.add("host", host)
            if probes_used:
                notes.add("probes", f"{probes_used} ({', '.join(probe_log)})")
        elif cached_inst and cached_inst != configured_inst:
            cache.drop_instance(slug, board)  # config was fixed / cached tenant went stale

        # ---- paginate every lane term ---------------------------------------
        roles: dict[str, NormalizedRole] = {}
        totals: dict[str, int] = {}
        caps: list[str] = []
        errors: list[str] = []
        stop_status: Optional[str] = None
        stop_res = None
        data_requests = 1  # the first page was already fetched
        pending_first = first_res
        for term_index, term in enumerate(terms):
            offset = pages = 0
            total = None
            while True:
                if data_requests >= max_requests and not (term_index == 0 and pending_first is not None):
                    caps.append(f"max_requests={max_requests} at term={term!r}")
                    break
                if term_index == 0 and offset == 0 and pending_first is not None:
                    res, pending_first = pending_first, None
                else:
                    res = self._page(client, host, slug, board, term, offset)
                    data_requests += 1
                if not res.ok:
                    status = failure_status(res)
                    if status in _STOP:
                        stop_status, stop_res = status, res
                    else:
                        errors.append(f"term={term!r} offset={offset} {status}")
                    break
                data, err = parse_json(res)
                postings = data.get("jobPostings") if isinstance(data, dict) else None
                if err or not isinstance(postings, list):
                    errors.append(f"term={term!r} offset={offset} {err or 'unexpected response shape'}")
                    break
                if offset == 0 and isinstance(data.get("total"), int):
                    total = data["total"]
                    totals[term] = total
                if not postings:
                    break
                for item in postings:
                    role = self._role(target, host, slug, board, item, ctx)
                    if role is not None:
                        roles.setdefault(role.url, role)
                offset += len(postings)
                pages += 1
                if (total and offset >= total) or len(postings) < PAGE_LIMIT:
                    break
                if pages >= max_pages:
                    caps.append(f"max_pages={max_pages} term={term!r} fetched={offset} total={total}")
                    break
            if stop_status:
                break
            if caps and caps[-1].startswith("max_requests"):
                break

        notes.add("terms", f"{len(terms)} ({terms_source})")
        notes.add("requests", data_requests)
        notes.add("roles", len(roles))
        if totals:
            notes.add("hits", ",".join(f"{k}:{v}" for k, v in totals.items()))
        for cap in caps:
            notes.add("cap_hit", cap)
        for err in errors:
            notes.add("term_error", err)
        if stop_status:
            notes.add("stopped", f"{stop_status}; target dropped for this run")
            res = stop_res
            return CollectResult(list(roles.values()), entry(
                target, stop_status, http_status=res.status or None, count=len(roles), notes=notes,
                tenant_used=host if migrated else None))
        if errors:
            status = "error"
        elif migrated:
            status = "tenant_migrated"
        else:
            status = "ok" if roles else "empty"
        return CollectResult(list(roles.values()), entry(
            target, status, http_status=200, count=len(roles), notes=notes,
            tenant_used=host if migrated else None))

    @staticmethod
    def _role(target: Target, host: str, slug: str, board: str, item, ctx: CollectContext) -> Optional[NormalizedRole]:
        if not isinstance(item, dict):
            return None
        title, path = item.get("title"), item.get("externalPath")
        if not isinstance(title, str) or not title.strip() or not isinstance(path, str) or not path.startswith("/"):
            return None
        req = requisition_id(item)
        location = str(item.get("locationsText") or "").strip()
        label = str(item.get("postedOn") or "")
        extra = {
            "wd_host": host, "wd_slug": slug, "wd_board": board, "wd_path": path,
            "posted_label": label, "posted_estimate": posted_estimate(label, ctx.now),
        }
        if re.match(r"^\d+\s+locations?$", location, re.I):
            extra["multi_location"] = True
        return NormalizedRole(
            url=f"https://{host}/{board}{path}",
            company=target.company,
            title=title.strip(),
            location=location,
            ats=target.ats,
            external_id=f"workday:{slug}:{req}" if req else None,
            remote=True if "remote" in location.lower() else None,
            extra=extra,
        )
