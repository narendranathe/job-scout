"""
Eightfold career sites (a tenant on eightfold.ai or an employer's own host).

Endpoint: GET https://{host}/api/pcsx/search?domain={domain}&query=&start={n}
Ten postings a page, with the number the site lists as ``count``. No login, and
robots.txt of the configured hosts allows /api/pcsx. This is the only address
asked: a refusal is recorded as a failed fetch and no other API is tried.

Company dict must include:
  ats:     "eightfold"
  host:    "apply.careers.microsoft.com"
  domain:  "microsoft.com"
Optional:
  max_postings: 5000     # stop after this many postings; the read is then partial

The whole list is read, at most one request a second. It has no description and
no pay, so the title stands in, as for Workday. Posting pages are not requested.
"""

import logging
import time
from typing import Generator

from direct.collectors.portal_eightfold import parse_page, parse_position
from direct.models import Target

from .utils import (
    FetchResult, ScrapeError, fetch_with_retry, http_request, response_json,
)

log = logging.getLogger(__name__)

TIMEOUT = 20
# Shortest time between the starts of two requests.
MIN_INTERVAL = 1.0
DEFAULT_MAX_POSTINGS = 5000

_last_request = float("-inf")


def _wait_turn() -> None:
    global _last_request
    wait = _last_request + MIN_INTERVAL - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request = time.monotonic()


def _read_page(host: str, domain: str, name: str, start: int) -> tuple[list, int]:
    """(positions, count) of the page at `start`. Raises ScrapeError."""
    _wait_turn()
    # Newest first, so postings added during a read land on pages already read.
    params = {"domain": domain, "query": "", "start": start, "sort_by": "timestamp"}
    # A redirect is not followed: robots.txt was read for this address only.
    resp = http_request("GET", f"https://{host}/api/pcsx/search", params=params,
                        headers={"Accept": "application/json"}, allow_redirects=False,
                        timeout=TIMEOUT, company=name, ats="eightfold")
    data = response_json(resp, company=name, ats="eightfold")
    positions, count = parse_page(data, "pcsx")
    if positions is None or count is None:
        raise ScrapeError(f"Eightfold [{name}] unexpected response shape",
                          company=name, ats="eightfold", status=resp.status_code)
    return positions, count


def _passing(err: ScrapeError) -> bool:
    """A failure that says nothing about whether the site wants to be read."""
    return err.status is None or err.status == 429 or err.status >= 500


def fetch(company: dict) -> FetchResult:
    """Read every posting the site lists, page by page.

    A failed first page raises ScrapeError, and the usual retry applies. A later
    page is retried on its own, so that one bad answer does not ask for hundreds
    of pages again: if it keeps failing the read stops there as partial. A
    refusal or a challenge page raises at any page. complete is True only when
    every posting the site reports was read and parsed.
    """
    host = company.get("host", "")
    domain = company.get("domain", "")
    name = company.get("name", domain)
    max_postings = company.get("max_postings", DEFAULT_MAX_POSTINGS)
    target = Target(company=name, ats="eightfold")

    jobs: dict[str, dict] = {}
    positions, count = _read_page(host, domain, name, 0)
    total = count
    start = 0

    while positions:
        for pos in positions[:max_postings - start]:
            job = _job(parse_position(pos, target, host, domain, "pcsx"), name)
            if job:
                jobs[job["external_id"]] = job
        start += len(positions)
        # The latest count: postings added during the read push the rest down.
        if start >= min(count, max_postings):
            break
        try:
            positions, count = fetch_with_retry(
                lambda: _read_page(host, domain, name, start), name)
        except ScrapeError as err:
            if not _passing(err):
                raise
            log.warning("Eightfold [%s] stopped at posting %d: %s", name, start, err)
            break

    # Complete needs both: the latest count was reached (not stopped by a failed
    # or empty page, or by the cap), and as many distinct postings were parsed as
    # were first reported. Rows are not enough: when pages shift between requests
    # one posting repeats and another is skipped. A site of this size listing
    # nothing is a failed search, not an empty board.
    complete = total > 0 and start >= count and len(jobs) >= total
    log.info("Eightfold [%s] read %d of %d postings (complete=%s)",
             name, len(jobs), total, complete)
    return FetchResult(list(jobs.values()), complete=complete, total_reported=total)


def _job(role, name: str) -> dict | None:
    if role is None:
        return None
    remote = role.remote
    if remote is None:
        remote = "remote" in role.location.lower()
    return {
        "external_id": role.external_id,
        "title": role.title,
        "company": name,
        "location": role.location,
        "department": role.extra.get("department", ""),
        "description": role.title,
        "url": role.url,
        "ats": "eightfold",
        "is_remote": remote,
        "posted_at": (role.posted_at or "")[:19],
        "ats_published_at": None,
        "salary_min": 0,
        "salary_max": 0,
    }


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs
