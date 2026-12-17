"""Career sites that publish a public sitemap and schema.org ``JobPosting`` JSON-LD.

Decision record: ``backend/direct/docs/portals.md`` (2026-12-16).  Sites publish
``sitemap.xml`` and per-posting ``application/ld+json`` precisely so that
crawlers (Google for Jobs and friends) can index them; this collector reads the
same two public things and nothing else:

1. ``GET <sitemap_url>`` (``<urlset>`` or a ``<sitemapindex>`` of them),
2. ``GET <posting page>`` and parse its JSON-LD (no scripts executed, no search
   endpoint, no pagination API, no cookies).

It is the compliant route for portals whose vendor search endpoint is
disallowed by robots.txt (for example Radancy/TalentBrew ``/search-jobs/``) or
that have no JSON API at all (iCIMS / SuccessFactors / Phenom style sites).
Whether a given employer may be read is decided per target in
``targets/portals.json`` (robots + terms evidence); the collector itself
refuses nothing a human has enabled but obeys robots.txt through the client.

Target params: ``sitemap_url`` (required), ``url_include`` (regexes a posting
URL path must match; default ``/jobs?/``), ``slug_keywords`` (lane words the
URL slug must contain to be tracked; default lane words), ``max_urls`` (default
3000; over => partial, coverage ``error`` ``cap_hit``), ``max_sitemaps``
(index children, default 5), ``detail_limit`` (postings fetched per run,
newest ``lastmod`` first; default 40).

Every tracked URL becomes a role.  A posting whose page was not fetched this run
(cap) is emitted with a title derived from its URL slug
(``extra["title_from_slug"]``), no description and no ``posted_at``; it is
filled in by later runs because fetched details are cached on disk
(``DetailCache``), so only new or re-dated postings cost a request.  URLs
dropped by the slug filter are counted in coverage ``detail`` (``slug_filtered=N``),
never silently.
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from direct.collectors.base import CollectContext, Collector, CollectResult, register_collector
from direct.collectors.portal_common import (
    LANE_SLUG_KEYWORDS, DetailCache, Notes, annualize, entry, fail_notes, failure_status, param_int,
    param_list, param_str, parse_comp_text, valid_host,
)
from direct.models import NormalizedRole, Target, iso_utc

log = logging.getLogger(__name__)

_HALT = ("rate_limited", "blocked", "robots_disallowed")
_LD_RE = re.compile(r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.I | re.S)
_ID_SEGMENT = re.compile(r"^(?:r-)?\d+$", re.I)


def parse_sitemap(text: str) -> tuple[str, list[tuple[str, Optional[str]]]]:
    """``("urlset"|"sitemapindex", [(loc, lastmod), ...])``; raises ValueError when malformed."""
    import xml.etree.ElementTree as ET

    text = (text or "").lstrip("\ufeff \t\r\n")
    if not text.startswith("<"):
        raise ValueError("not XML")
    head = text[:4096].upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in head:
        raise ValueError("DTD/entity declarations are not accepted")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"XML parse error: {exc.__class__.__name__}") from None
    kind = root.tag.rsplit("}", 1)[-1].lower()
    if kind not in ("urlset", "sitemapindex"):
        raise ValueError("unexpected root element")
    out: list[tuple[str, Optional[str]]] = []
    for node in root:
        loc = lastmod = None
        for child in node:
            name = child.tag.rsplit("}", 1)[-1].lower()
            if name == "loc" and child.text:
                loc = child.text.strip()
            elif name == "lastmod" and child.text:
                lastmod = child.text.strip()
        if loc:
            out.append((loc, lastmod))
    return kind, out


def _canonical(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, "", ""))


def _slug_matches(path: str, keywords: list[str]) -> bool:
    low = path.lower()
    for kw in keywords:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw.lower())}(?![a-z0-9])", low):
            return True
    return False


def _title_from_slug(path: str) -> str:
    for seg in reversed([s for s in path.split("/") if s]):
        if re.search(r"[A-Za-z]", seg) and not _ID_SEGMENT.match(seg):
            return re.sub(r"\s+", " ", re.sub(r"[-_]+", " ", seg)).strip().title()
    return ""


def jobposting_from_html(page: str) -> Optional[dict]:
    """First schema.org JobPosting object found in the page's JSON-LD blocks."""
    for m in _LD_RE.finditer(page or ""):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            item = stack.pop(0)
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                types = item.get("@type")
                types = types if isinstance(types, list) else [types]
                if "JobPosting" in types:
                    return item
                graph = item.get("@graph")
                if isinstance(graph, list):
                    stack.extend(graph)
    return None


def _location_text(posting: dict) -> str:
    locs = posting.get("jobLocation")
    locs = locs if isinstance(locs, list) else [locs]
    names: list[str] = []
    for loc in locs:
        if not isinstance(loc, dict):
            continue
        addr = loc.get("address")
        addrs = addr if isinstance(addr, list) else [addr]
        parts: list[str] = []
        for a in addrs:
            if isinstance(a, dict):
                for key in ("addressLocality", "addressRegion", "addressCountry"):
                    v = a.get(key)
                    if isinstance(v, dict):
                        v = v.get("name")
                    if isinstance(v, str) and v.strip() and v.strip() not in parts:
                        parts.append(v.strip())
            elif isinstance(a, str) and a.strip():
                parts.append(a.strip())
        text = ", ".join(parts) or (loc.get("name") if isinstance(loc.get("name"), str) else "")
        if text and text not in names:
            names.append(text)
    return "; ".join(names)


def _comp(posting: dict) -> Optional[tuple[int, int, str]]:
    base = posting.get("baseSalary")
    if not isinstance(base, dict):
        return None
    value = base.get("value")
    if not isinstance(value, dict):
        return None
    unit = value.get("unitText")
    lo = annualize(value.get("minValue", value.get("value")), unit)
    hi = annualize(value.get("maxValue", value.get("value")), unit)
    currency = base.get("currency") if isinstance(base.get("currency"), str) else ""
    if lo is None or hi is None or not currency.strip():
        return None
    return min(lo, hi), max(lo, hi), currency.strip().upper()


def _external_id(host: str, path: str) -> str:
    """Stable, posting-unique id derived from the canonical URL path.

    The last path segment alone is only a slug and is shared by distinct
    postings (``/jobs/r-1/senior-data-engineer`` vs ``/jobs/r-2/senior-data-engineer``),
    so the whole path (which carries the requisition segment) is used.  The
    JSON-LD identifier is not used because unfetched roles must be unique too.
    """
    return f"sitemap_jsonld:{host}:{path.strip('/').lower()}"


def _identifier(posting: dict) -> Optional[str]:
    ident = posting.get("identifier")
    if isinstance(ident, dict):
        ident = ident.get("value")
    return str(ident).strip() if isinstance(ident, (str, int)) and str(ident).strip() else None


def _apply_posting(role: NormalizedRole, posting: dict) -> None:
    title = posting.get("title")
    if isinstance(title, str) and title.strip():
        role.title = html.unescape(title).strip()
        role.extra.pop("title_from_slug", None)
    desc = posting.get("description")
    if isinstance(desc, str) and desc.strip():
        role.description = desc
    posted = iso_utc(posting.get("datePosted"))
    if posted:
        role.posted_at = posted
    loc = _location_text(posting)
    if loc:
        role.location = loc
    if str(posting.get("jobLocationType") or "").upper() == "TELECOMMUTE":
        role.remote = True
    comp = _comp(posting)
    if comp:
        role.comp_min, role.comp_max = comp[0], comp[1]
        role.extra["comp_currency"] = comp[2]
        role.extra["comp_source"] = "structured"
    elif role.description:
        text_comp = parse_comp_text(role.description)
        if text_comp:
            role.comp_min, role.comp_max = text_comp
            role.extra["comp_source"] = "text"
            role.extra["comp_currency"] = "USD"
    org = posting.get("hiringOrganization")
    if isinstance(org, dict) and isinstance(org.get("name"), str):
        role.extra["employer_name"] = org["name"]
    ident = _identifier(posting)
    if ident:
        role.extra["req_id"] = ident
    if isinstance(posting.get("validThrough"), str):
        role.extra["valid_through"] = posting["validThrough"]
    role.refresh_hash()


@register_collector("sitemap_jsonld")
class SitemapJsonLdCollector(Collector):
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult:
        sitemap_url = param_str(target, "sitemap_url")
        parts = urlsplit(sitemap_url or "")
        if parts.scheme != "https" or not valid_host(parts.netloc):
            n = Notes()
            n.add("invalid_params")
            return CollectResult([], entry(target, "error", notes=n))
        host = parts.netloc.lower()
        includes = param_list(target, "url_include", (r"/jobs?/",))
        keywords = param_list(target, "slug_keywords", LANE_SLUG_KEYWORDS)
        max_urls = param_int(target, "max_urls", 3000, minimum=1, maximum=100000)
        max_sitemaps = param_int(target, "max_sitemaps", 5, minimum=1, maximum=50)
        detail_limit = param_int(target, "detail_limit", 40, minimum=0, maximum=500)
        try:
            include_res = [re.compile(p) for p in includes]
        except re.error:
            n = Notes()
            n.add("invalid_params", "url_include")
            return CollectResult([], entry(target, "error", notes=n))

        notes = Notes()
        entries: list[tuple[str, Optional[str]]] = []
        incomplete: Optional[str] = None
        last_http: Optional[int] = None
        queue = [sitemap_url]
        fetched_maps = 0
        while queue:
            if fetched_maps >= max_sitemaps:
                notes.add("cap_hit", f"max_sitemaps={max_sitemaps}")
                incomplete = incomplete or "error"
                break
            url = queue.pop(0)
            if urlsplit(url).netloc.lower() != host:
                notes.add("skipped_foreign_sitemap")
                continue
            res = client.get(url)
            fetched_maps += 1
            last_http = res.status or last_http
            if not res.ok:
                incomplete = failure_status(res)
                fail_notes(res, notes)
                break
            try:
                kind, rows = parse_sitemap(res.text)
            except ValueError as exc:
                incomplete = "error"
                notes.add("malformed", str(exc))
                break
            if kind == "sitemapindex":
                queue.extend(loc for loc, _ in rows)
            else:
                entries.extend(rows)
        notes.add("sitemaps", fetched_maps)

        tracked: dict[str, Optional[str]] = {}
        slug_filtered = 0
        for loc, lastmod in entries:
            path = urlsplit(loc).path
            if urlsplit(loc).netloc.lower() != host or not any(r.search(path) for r in include_res):
                continue
            if not _slug_matches(path, keywords):
                slug_filtered += 1
                continue
            tracked.setdefault(_canonical(loc), lastmod)
        if slug_filtered:
            notes.add("slug_filtered", slug_filtered)
        if len(tracked) > max_urls:
            notes.add("cap_hit", f"max_urls={max_urls} matched={len(tracked)}")
            incomplete = incomplete or "error"
            tracked = dict(list(tracked.items())[:max_urls])

        roles = self._roles(client, target, host, tracked, detail_limit, notes)
        notes.add("roles", len(roles))
        if incomplete:
            return CollectResult(roles, entry(target, incomplete, http_status=last_http, count=len(roles), notes=notes))
        if not roles:
            notes.add("no_matching_postings")
        return CollectResult(roles, entry(target, "ok" if roles else "empty", http_status=last_http,
                                          count=len(roles), notes=notes))

    # ------------------------------------------------------------------ #

    def _roles(self, client, target, host, tracked: dict, detail_limit: int, notes: Notes) -> list[NormalizedRole]:
        cache = DetailCache(client, "portal_sitemap_detail")
        ordered = sorted(tracked.items(), key=lambda kv: kv[1] or "", reverse=True)
        roles: list[NormalizedRole] = []
        fetched = cached = failed = skipped = unparsable = 0
        halted: Optional[str] = None
        for url, lastmod in ordered:
            path = urlsplit(url).path
            title = _title_from_slug(path)
            if not title:
                continue
            role = NormalizedRole(
                url=url, company=target.company, title=title, ats=target.ats,
                external_id=_external_id(host, path),
                extra={"portal": "sitemap_jsonld", "title_from_slug": True, "sitemap_lastmod": lastmod},
            )
            roles.append(role)
            key = DetailCache.key(url, (lastmod or "")[:10])
            posting = cache.get(key)
            if posting is not None:
                cached += 1
                if posting.get("_no_jsonld"):  # remembered until the sitemap lastmod day changes
                    unparsable += 1
                    continue
            elif halted or fetched >= detail_limit:
                skipped += 1
                continue
            else:
                res = client.get(url)
                fetched += 1
                if not res.ok:
                    status = failure_status(res)
                    if status in _HALT:
                        halted = status
                    failed += 1
                    continue
                posting = jobposting_from_html(res.text)
                if posting is None:
                    unparsable += 1
                    cache.put(key, {"_no_jsonld": True})
                    continue
                cache.put(key, posting)
            _apply_posting(role, posting)
        if cached:
            notes.add("detail_cached", cached)
        if fetched:
            notes.add("detail_fetched", fetched)
        if failed:
            notes.add("detail_failed", failed)
        if unparsable:
            notes.add("detail_no_jsonld", unparsable)
        if skipped:
            notes.add("detail_skipped_cap", skipped)
        if halted:
            notes.add("detail_halted", halted)
        return roles
