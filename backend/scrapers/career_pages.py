"""Career sites read from their public pages, for firms with no job-board API.

D.E. Shaw puts every posting in one page. Optiver publishes a sitemap and a
page per posting. State Street does the same; its reader is here but no company
uses it. What may be read, and why, is recorded in direct/docs/portals.md.

Every request goes through one guard, which keeps these rules:
  * robots.txt is read first, on every run, and a disallowed address is not
    requested; when robots.txt cannot be read, nothing else is requested
  * a host is asked at most once a second
  * only the source's own host over https, and never a path on its never list,
    redirects included
  * 401, 403, 429 and challenge pages end the run; nothing is tried another way

A posting page already stored is not fetched again: the sweep is told the
posting is still listed. A read that was capped or had a failure is partial,
so it closes nothing.
"""

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

from direct.collectors.portal_sitemap import jobposting_from_html, parse_sitemap
from direct.http import PoliteClient, RequestsTransport, TransportError

from .utils import FetchResult, ScrapeError, html_to_text, parse_retry_after, parse_salary

log = logging.getLogger(__name__)

ATS = "careers_page"
# The sweep passes fetch() the ids of the postings it has stored for the company.
SKIPS_STORED_PAGES = True

MAX_NEW_PAGES = 50        # posting pages read in one run; any left makes it partial
MAX_GONE_PAGES = 5        # more dead links than this suggests the site changed
MAX_FAILURES_IN_A_ROW = 3
MIN_INTERVAL = 1.0        # seconds between two requests to one host
MAX_SITEMAPS = 5          # files a sitemap index may name
TIMEOUT = 20.0

_transport = RequestsTransport  # tests put a made-up site here
_last_request: dict[str, float] = {}
_pace = threading.Lock()


def _wait_for_turn(host: str) -> None:
    """Sleep until a second has passed since the last request to `host`."""
    with _pace:
        now = time.monotonic()
        turn = max(now, _last_request.get(host, now - MIN_INTERVAL) + MIN_INTERVAL)
        _last_request[host] = turn
    if turn > now:
        time.sleep(turn - now)


@dataclass(frozen=True)
class _Source:
    host: str
    start: str                        # path of the one page, or of the sitemap
    never: tuple[str, ...] = ()       # path prefixes, in lower case
    posting: re.Pattern | None = None  # posting paths in the sitemap
    read_page: Callable | None = None  # builds a job from one posting page


class _Guard:
    """The only way out: each request, redirects included, is checked first."""

    def __init__(self, company: str, source: _Source):
        self.company = company
        self.source = source
        self.transport = _transport()

    def request(self, method, url, headers, body, timeout):
        parts = urlsplit(url)
        if (method != "GET" or parts.scheme != "https"
                or parts.netloc.lower() != self.source.host
                or parts.path.lower().startswith(self.source.never)):
            raise _error(self.company, f"{url} may not be requested", 403)
        _wait_for_turn(self.source.host)
        robots = parts.path == "/robots.txt"
        try:
            response = self.transport.request(method, url, headers, body, timeout)
        except TransportError as err:
            if not robots:
                raise
            raise _error(self.company, f"robots.txt could not be read: {err}", None) from err
        # "No such file" means no rules. Any other failure leaves them unknown.
        if robots and not (response.status in (200, 404, 410) or 300 <= response.status < 400):
            waits = {k.lower(): v for k, v in response.headers.items()}.get("retry-after")
            raise _error(self.company, f"robots.txt answered HTTP {response.status}",
                         response.status, parse_retry_after(waits))
        return response


def _error(company: str, message: str, status: int | None,
           retry_after: float | None = None) -> ScrapeError:
    """A failed read. The sweep retries only a status of None, 429 or 5xx."""
    return ScrapeError(f"{ATS} [{company}] {message}", company=company, ats=ATS,
                       status=status, retry_after=retry_after)


class _Site:
    """One run's view of a source: its own client, so robots.txt is read afresh."""

    def __init__(self, company: str, source: _Source):
        self.company = company
        self.source = source
        # One attempt per request (the sweep has the retries) and no cache.
        # The guard does the pacing; the client still honours a Crawl-delay.
        self.client = PoliteClient(_Guard(company, source), cache=False, min_interval=0.0,
                                   max_attempts=1, timeout=TIMEOUT)

    def url(self, path: str) -> str:
        return f"https://{self.source.host}{path}"

    def get(self, url: str):
        return self.client.get(url)

    def read(self, url: str) -> str:
        """The text of a page the whole run depends on; raises when it fails."""
        res = self.get(url)
        if res.ok:
            return res.text
        if res.rate_limited:
            status = 429
        elif res.blocked or res.robots_disallowed:
            status = 403  # a refusal, a challenge or a rule: never asked again
        else:
            status = res.status or None
        raise _error(self.company, f"{res.error or res.status} for {url}", status,
                     res.retry_after)


_REMOTE = re.compile(r"\bremote\b", re.I)


def _job(company: dict, external_id: str, title: str, url: str, location: str,
         department: str, description: str, posted_at: str = "") -> dict:
    salary_min, salary_max = parse_salary(description)
    return {
        "external_id": external_id, "title": title, "company": company["name"],
        "location": location, "department": department, "description": description,
        "url": url, "ats": ATS,
        # The whole word, in the place or title only: the shared keyword check
        # reads "virtualization" or "coach remotely" as a remote job.
        "is_remote": bool(_REMOTE.search(f"{location} {title}")),
        "posted_at": posted_at, "ats_published_at": None,
        "salary_min": salary_min, "salary_max": salary_max,
    }


# --- D.E. Shaw: one page carries every posting ------------------------------

_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_DESCRIPTION_FIELDS = ("websiteDescription", "responsibilitiesHtml", "peopleWeAreLookingForStr")


def _read_one_page(site: _Site, company: dict) -> FetchResult:
    page = site.read(site.url(site.source.start))
    try:
        props = json.loads(_NEXT_DATA.search(page).group(1))["props"]["pageProps"]
        # internalJobs is left out: those are not offered to outside applicants.
        entries = [*props["regularJobs"], *props["internships"]]
        if props.get("jobsFetchingError"):
            raise ValueError("the page says its jobs did not load")
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        raise _error(site.company, f"the page has no job list: {err!r}", 200) from err

    jobs, broken = [], 0
    for entry in entries:
        try:
            data = entry["data"]
            if not data["activeOnJobsListing"]:
                continue
            title, slug = data["displayName"].strip(), data["jobUrl"].strip()
            if not title or not slug:
                raise ValueError("no title or address")
            text = data.get("jobDescription") or {}
            jobs.append(_job(
                company, f"page-{company['slug']}-{int(entry['id'])}", title,
                # The page links each posting by this name in lower case.
                site.url(f"/careers/{slug.lower()}"),
                "; ".join(office["name"] for office in entry.get("office") or []),
                (data.get("department") or {}).get("name") or "",
                html_to_text("".join(f"<div>{text.get(f) or ''}</div>"
                                     for f in _DESCRIPTION_FIELDS), cap=None),
            ))
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            broken += 1
            log.warning("%s [%s] job parse error: %r", ATS, site.company, err)
    if not jobs:
        # A page that lists nothing is far likelier changed than truly empty.
        raise _error(site.company, "the page lists no open postings", 200)
    return FetchResult(jobs, complete=not broken, total_reported=len(jobs) + broken,
                       backlog=False)


# --- Sitemap sources: one page per posting ----------------------------------

def _sitemap(site: _Site, url: str) -> tuple[str, list]:
    try:
        return parse_sitemap(site.read(url))
    except ValueError as err:
        raise _error(site.company, f"{url} is not a sitemap: {err}", 200) from err


def _listed_postings(site: _Site, company: dict) -> dict[str, str]:
    """{external id: address} of every posting the sitemap lists."""
    kind, entries = _sitemap(site, site.url(site.source.start))
    if kind == "sitemapindex":
        if len(entries) > MAX_SITEMAPS:
            raise _error(site.company, f"the index names {len(entries)} sitemaps", 200)
        children = [_sitemap(site, loc) for loc, _ in entries]
        if any(child != "urlset" for child, _ in children):
            raise _error(site.company, "a sitemap index names another index", 200)
        entries = [entry for _, child in children for entry in child]
    found: dict[str, str] = {}
    for loc, _lastmod in entries:  # lastmod is when the site was rebuilt
        parts = urlsplit(loc)
        match = site.source.posting.fullmatch(parts.path)
        if match and parts.scheme == "https" and parts.netloc.lower() == site.source.host:
            found.setdefault(f"page-{company['slug']}-{'--'.join(match.groups())}", loc)
    if not found:
        raise _error(site.company, "the sitemap lists no postings", 200)
    return found


def _same_page(asked: str, answered: str) -> bool:
    return urlsplit(asked).path.rstrip("/").lower() == urlsplit(answered).path.rstrip("/").lower()


def _read_sitemap(site: _Site, company: dict, stored) -> FetchResult:
    postings = _listed_postings(site, company)
    new = [(ext_id, url) for ext_id, url in postings.items() if ext_id not in stored]
    jobs, gone, failures, asked = [], 0, 0, 0
    for ext_id, url in new[:MAX_NEW_PAGES]:
        asked += 1
        job, reason, refused = None, "not a posting page", False
        try:
            res = site.get(url)
        except ScrapeError as err:  # it redirects somewhere that may not be asked
            reason = str(err)
        else:
            # A link to a posting that is gone says so, or leads elsewhere.
            if res.status in (404, 410) or (res.ok and not _same_page(url, res.url)):
                gone += 1
                failures = 0
                continue
            if res.ok:
                job = site.source.read_page(res.text, company, ext_id, url)
            else:
                reason = res.error or f"HTTP {res.status}"
            refused = res.blocked or res.rate_limited
        if job is not None:
            jobs.append(job)
            failures = 0
            continue
        failures += 1
        log.warning("%s [%s] could not read %s: %s", ATS, site.company, url, reason)
        if refused or failures >= MAX_FAILURES_IN_A_ROW:
            log.warning("%s [%s] stops reading pages for this run", ATS, site.company)
            break
    listed = {ext_id for ext_id in postings if ext_id in stored}
    log.info("%s [%s] sitemap lists %d: %d stored, %d read, %d gone, %d left",
             ATS, site.company, len(postings), len(listed), len(jobs), gone,
             len(new) - len(jobs) - gone)
    complete = len(jobs) + gone == len(new) and gone <= MAX_GONE_PAGES
    return FetchResult(jobs, complete=complete, total_reported=len(postings), listed=listed,
                       backlog=asked < len(new))


# --- Posting pages ----------------------------------------------------------

def _elements(page: str, tag: str, marker: str) -> list[str]:
    """The inside of every <tag> element whose attributes match `marker`."""
    found, start, depth = [], None, 0
    for match in re.finditer(rf"<(/?){tag}\b([^>]*)>", page, re.I):
        closing = bool(match.group(1))
        if start is None:
            if not closing and re.search(marker, match.group(2)):
                start, depth = match.end(), 1
            continue
        depth += -1 if closing else 1
        if not depth:
            found.append(page[start:match.start()])
            start = None
    return found


def _plain(parts: list[str]) -> str:
    return html_to_text("".join(f"<div>{part}</div>" for part in parts), cap=None)


def _optiver_job(page: str, company: dict, external_id: str, url: str) -> dict | None:
    title = _plain(_elements(page, "h1", r'data-epi-type="title"'))
    description = _plain(_elements(page, "section", r'class="[^"]*\brich-text-section\b'))
    if not description:
        summary = re.search(r'<meta property="og:description" content="([^"]*)"', page)
        description = html_to_text(summary.group(1), cap=None) if summary else ""
    # The side panel reads label, value, label, value. Only a posting has one
    # with a location, which tells it from any other page with a heading.
    panel = [line for line in _plain(_elements(page, "aside", "")).split("\n") if line]
    values = dict(zip(panel, panel[1:]))
    if not title or not description or not values.get("Location"):
        return None
    return _job(company, external_id, title, url, values["Location"],
                values.get("Department", ""), description)


def _places(posting: dict) -> str:
    places = posting.get("jobLocation")
    names: list[str] = []
    for place in places if isinstance(places, list) else [places]:
        address = place.get("address") if isinstance(place, dict) else None
        if not isinstance(address, dict):
            continue
        values = (address.get(k) for k in ("addressLocality", "addressRegion", "addressCountry"))
        name = ", ".join(v.strip() for v in values if isinstance(v, str) and v.strip())
        if name and name not in names:
            names.append(name)
    return "; ".join(names)


def _jsonld_job(page: str, company: dict, external_id: str, url: str) -> dict | None:
    """A job from the schema.org JobPosting block of a posting page."""
    posting = jobposting_from_html(page) or {}
    title = html_to_text(str(posting.get("title") or ""), cap=None)
    description = html_to_text(str(posting.get("description") or ""), cap=None)
    if not title or not description:
        return None
    category = posting.get("occupationalCategory")
    return _job(company, external_id, title, url, _places(posting),
                category if isinstance(category, str) else "", description,
                str(posting.get("datePosted") or "")[:19])


SOURCES = {
    "deshaw": _Source("www.deshaw.com", "/careers/choose-your-path",
                      never=("/careers/open-roles", "/recruit")),
    # Department, city and name; the events pages are not jobs.
    "optiver": _Source("www.optiver.com", "/sitemap.xml",
                       posting=re.compile(r"/join-us/jobs/(?!events/)([^/]+)/([^/]+)/([^/]+)/?"),
                       read_page=_optiver_job),
    "statestreet": _Source("careers.statestreet.com", "/global/en/sitemap_index.xml",
                           posting=re.compile(r"/global/en/job/([^/]+)/[^/]+/?"),
                           read_page=_jsonld_job),
}


def fetch(company: dict, *, stored=frozenset()) -> FetchResult:
    """Read one company's career pages. `stored` holds the ids already stored.

    Raises ScrapeError when the page or sitemap the run depends on cannot be
    read. The result's `listed` holds the stored postings still listed.
    """
    name = company["name"]
    source = SOURCES.get(company.get("slug"))
    if source is None:
        raise _error(name, "has no career page reader", 404)
    site = _Site(name, source)
    if source.posting is None:
        result = _read_one_page(site, company)
    else:
        result = _read_sitemap(site, company, stored)
    log.info("%s [%s] %d requests, complete=%s", ATS, name,
             site.client.total_requests, result.complete)
    return result
