"""
Career sites read from their public sitemap, then one page per posting.

Company dict must include:
  ats:          "sitemap"
  slug:         "optiver"                  # used in the stored job ids
  sitemap:      "https://host/sitemap.xml" # a urlset or an index of urlsets
  posting_path: regex for a posting's path; group 1 is its id
  page:         how a posting page is read: "optiver" (server-rendered HTML)
                or "jsonld" (schema.org JobPosting, else the page's phApp.ddo data)
Optional:
  max_new:      150                        # posting pages fetched per run
  known_ids:    ids of the stored active postings (set by the orchestrator);
                their pages are not fetched again
  unread_ids:   ids whose page an earlier run could not read, oldest attempt
                first (set by the orchestrator); they are read after the rest

robots.txt is read on every run and obeyed, at most one request is sent per
second, and redirects are not followed. A refusal (401, 403, 429) ends the
requests to the site for this run.
"""

import html
import json
import logging
import re
import time
from typing import Generator
from urllib.parse import urlsplit

from direct.collectors.portal_sitemap import _location_text, jobposting_from_html, parse_sitemap
from direct.http import RobotsRules

from .utils import (FetchResult, ScrapeError, http_request, is_remote, out_of_time,
                    parse_posted_date)

log = logging.getLogger(__name__)

# The orchestrator passes known_ids to scrapers that set this.
READS_KNOWN = True

TIMEOUT = 20
REQUEST_PAUSE_SECONDS = 1.0
MAX_CRAWL_DELAY = 30.0
DEFAULT_MAX_NEW = 150
MAX_SITEMAPS = 10
# This many unreadable pages in a row end the requests for this run.
MAX_FAILURES_IN_A_ROW = 3
_REFUSED = (401, 403, 429)
_GONE = (404, 410)


class _Site:
    """Requests to one host: robots.txt first, then paced and checked."""

    def __init__(self, sitemap_url: str, name: str):
        parts = urlsplit(sitemap_url)
        self.host = parts.netloc
        self.name = name
        self.pause = 0.0
        self.rules = None
        try:
            text = self._request(f"{parts.scheme}://{parts.netloc}/robots.txt")
        except ScrapeError as err:
            if err.status not in _GONE:
                raise
        else:
            self.rules = RobotsRules.parse(text)
        delay = (self.rules.crawl_delay if self.rules else None) or 0.0
        if delay > MAX_CRAWL_DELAY:
            raise self.error(f"robots.txt asks for {delay:g}s between requests")
        self.pause = max(REQUEST_PAUSE_SECONDS, delay)

    def error(self, message: str, status: int | None = None) -> ScrapeError:
        return ScrapeError(f"sitemap [{self.name}] {message}",
                           company=self.name, ats="sitemap", status=status)

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        return parts.netloc == self.host and (self.rules is None or self.rules.allows(path))

    def get(self, url: str) -> str:
        if not self.allows(url):
            raise self.error(f"robots.txt does not allow {url}", status=403)
        return self._request(url)

    def _request(self, url: str) -> str:
        if self.pause:
            time.sleep(self.pause)
        else:
            self.pause = REQUEST_PAUSE_SECONDS
        resp = http_request("GET", url, timeout=TIMEOUT, allow_redirects=False,
                            company=self.name, ats="sitemap")
        if resp.status_code != 200:
            raise self.error(f"HTTP {resp.status_code} for {url}", status=resp.status_code)
        resp.encoding = "utf-8"
        return resp.text


def fetch(company: dict) -> FetchResult:
    """Read the sitemap, then the pages of the postings not yet stored.

    Raises ScrapeError when robots.txt or a sitemap cannot be read, or when
    the sitemaps list no posting. The result's `listed` holds the stored ids
    that are still in the sitemap. complete is False when a new posting page
    was left unread.
    """
    name = company["name"]
    site = _Site(company["sitemap"], name)
    postings, all_maps = _listed_postings(site, company)
    known = company.get("known_ids") or set()
    # A page that failed before goes behind the others, so that it cannot keep
    # them from being read.
    retry = [i for i in company.get("unread_ids") or ()
             if i in postings and i not in known]
    new = sorted((p for p in postings.items() if p[0] not in known and p[0] not in retry),
                 key=lambda p: p[1][1], reverse=True)
    new += [(i, postings[i]) for i in retry]
    max_new = company.get("max_new", DEFAULT_MAX_NEW)
    parse = _PARSERS[company["page"]]

    jobs: list[dict] = []
    complete = all_maps and len(new) <= max_new
    failures = 0
    attempted: set[str] = set()
    failed: list[str] = []
    for external_id, (url, _) in new[:max_new]:
        if out_of_time(company):
            complete = False
            break
        attempted.add(external_id)
        if not site.allows(url):
            failed.append(external_id)
            complete = False
            log.warning("sitemap [%s] robots.txt does not allow %s", name, url)
            continue
        try:
            job = parse(site.get(url))
        except ScrapeError as err:
            if err.status in _GONE:
                failures = 0
                continue
            log.warning("sitemap [%s] page not read: %s", name, err)
            failed.append(external_id)
            complete = False
            failures += 1
            if err.status in _REFUSED or failures >= MAX_FAILURES_IN_A_ROW:
                break
            continue
        if job is None:
            log.warning("sitemap [%s] no posting found on %s", name, url)
            failed.append(external_id)
            complete = False
            failures += 1
            if failures >= MAX_FAILURES_IN_A_ROW:
                break
            continue
        failures = 0
        jobs.append(_finish(job, external_id, url, name))

    listed = set(postings) & known
    log.info("sitemap [%s] %d listed, %d stored, %d pages read, complete=%s",
             name, len(postings), len(listed), len(jobs), complete)
    unread = [i for i in retry if i not in attempted] + failed
    return FetchResult(jobs, complete=complete, total_reported=len(postings), listed=listed,
                       unread=unread)


def _listed_postings(site: _Site, company: dict) -> tuple[dict, bool]:
    """({external_id: (url, lastmod)}, every sitemap was read)."""
    pattern = re.compile(company["posting_path"])
    queue = [company["sitemap"]]
    postings: dict[str, tuple[str, str]] = {}
    read = 0
    while queue and read < MAX_SITEMAPS:
        url = queue.pop(0)
        try:
            kind, rows = parse_sitemap(site.get(url))
        except ValueError as err:
            raise site.error(f"unreadable sitemap {url}: {err}", status=200) from err
        read += 1
        if kind == "sitemapindex":
            queue.extend(loc for loc, _ in rows)
            continue
        for loc, lastmod in rows:
            parts = urlsplit(loc)
            match = pattern.match(parts.path)
            if parts.netloc == site.host and match:
                postings[f"sitemap-{company['slug']}-{match.group(1)}"] = (loc, lastmod or "")
    if not postings:
        raise site.error("the sitemap lists no posting", status=200)
    return postings, not queue


def _finish(job: dict, external_id: str, url: str, name: str) -> dict:
    posted = job.pop("posted", None)
    return {
        "external_id": external_id,
        "company": name,
        "url": url,
        "ats": "sitemap",
        "is_remote": job.pop("remote", False) or is_remote(job["location"], job["title"], ""),
        "posted_at": posted or "",
        "ats_published_at": posted,
        "salary_min": 0,
        "salary_max": 0,
        **job,
    }


# --- Posting pages ----------------------------------------------------------
_RICH_TEXT = re.compile(r"<!-- React Component - Components\.RichText - Start -->(.*?)"
                        r"<!-- React Component - Components\.RichText - End -->", re.S)


def _text_of(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def _optiver_page(page: str) -> dict | None:
    title = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    description = "".join(_RICH_TEXT.findall(page))
    if not title or not _text_of(title.group(1)) or not _text_of(description):
        return None

    def card(label: str) -> str:
        value = re.search(rf">{label}</p>\s*<p[^>]*>([^<]*)</p>", page)
        return _text_of(value.group(1)) if value else ""

    return {"title": _text_of(title.group(1)), "location": card("Location"),
            "department": card("Department"), "description": description}


def _jsonld_page(page: str) -> dict | None:
    posting = jobposting_from_html(page)
    if not posting:
        return _phenom_data(page)
    title, description = posting.get("title"), posting.get("description")
    if not isinstance(title, str) or not isinstance(description, str) or not title.strip():
        return None
    category = posting.get("occupationalCategory")
    return {
        "title": html.unescape(title).strip(),
        "location": _location_text(posting),
        "department": category if isinstance(category, str) else "",
        "description": description,
        "posted": parse_posted_date(str(posting.get("datePosted") or "")),
        "remote": str(posting.get("jobLocationType") or "").upper() == "TELECOMMUTE",
    }


_PHENOM_DATA = re.compile(r"phApp\.ddo\s*=\s*")


def _phenom_data(page: str) -> dict | None:
    """The job in a Phenom page's phApp.ddo object; some pages carry no JSON-LD."""
    start = _PHENOM_DATA.search(page)
    if not start:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(page, start.end())
        job = data["jobDetail"]["data"]["job"]
        title, description = job["title"], job["description"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(title, str) or not isinstance(description, str):
        return None
    if not title.strip() or not _text_of(description):
        return None

    def joined(row: dict, *keys: str) -> str:
        return ", ".join(row[k] for k in keys if isinstance(row.get(k), str) and row[k])

    rows = job.get("multi_location")
    places = [joined(r, "cityState", "country")
              for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
    category = job.get("category")
    return {
        "title": html.unescape(title).strip(),
        "location": "; ".join(p for p in places if p) or joined(job, "cityStateCountry"),
        "department": category if isinstance(category, str) else "",
        "description": description,
        "posted": parse_posted_date(str(job.get("postedDate") or "")),
    }


_PARSERS = {"optiver": _optiver_page, "jsonld": _jsonld_page}


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs
