"""
Eightfold ATS scraper (the pcsx search API of an Eightfold careers site).
Endpoint: GET https://{host}/api/pcsx/search?domain={domain}&query=&start={n}
Returns {"data": {"positions": [...], "count": N}}, 10 positions per page.
The sites' robots.txt allows /api/pcsx. No authentication required.
Descriptions come from GET /api/pcsx/position_details (see details.py).

Company dict must include:
  ats:    "eightfold"
  slug:   "morganstanley"                  # used in the stored job ids
  host:   "morganstanley.eightfold.ai"
  domain: "morganstanley.com"
Optional:
  max_postings: 3000                       # stop reading after this many postings
  max_details:  40                         # descriptions requested per run

A refusal (401, 403, 429) is a failed fetch; no other API is tried. A 429
after the first page ends the requests and keeps what was read, as a partial
read.
"""

import logging
import time
from typing import Generator

from direct.collectors.portal_eightfold import normalize_position, page_rows
from direct.models import Target

from .details import add_descriptions
from .utils import (FetchResult, ScrapeError, http_request, is_remote, out_of_time,
                    response_json)

log = logging.getLogger(__name__)

TIMEOUT = 20
# The orchestrator passes stored descriptions to scrapers that set this.
READS_DESCRIPTIONS = True
PAGE_PAUSE_SECONDS = 1.0
DEFAULT_MAX_POSTINGS = 3000


def fetch(company: dict) -> FetchResult:
    """Read an Eightfold board page by page.

    Raises ScrapeError when a request fails or a page cannot be read, except
    for a 429 after the first page. complete is True only when every posting the board reports was read and
    parsed.
    """
    name = company["name"]
    slug = company["slug"]
    host = company["host"]
    domain = company["domain"]
    max_postings = company.get("max_postings", DEFAULT_MAX_POSTINGS)
    target = Target(name, "eightfold")
    url = f"https://{host}/api/pcsx/search"

    jobs: list[dict] = []
    seen_ids: set[str] = set()
    read = 0
    reported = 0
    start = 0
    refused = False
    cut = False  # the read stopped before the end of the board

    while True:
        # Newest first, so postings added during the read move rows down
        # (read twice) and not up (skipped).
        try:
            resp = http_request("GET", url,
                                params={"domain": domain, "query": "", "start": start,
                                        "sort_by": "timestamp"},
                                headers={"Accept": "application/json"},
                                timeout=TIMEOUT, company=name, ats="eightfold")
        except ScrapeError as err:
            if err.status != 429 or not jobs:
                raise
            log.warning("Eightfold [%s] stopped at posting %d: %s", name, start, err)
            refused = cut = True
            break
        data = response_json(resp, company=name, ats="eightfold")
        positions, total = page_rows(data, "pcsx")
        if positions is None or total is None:
            raise ScrapeError(f"Eightfold [{name}] unexpected response shape",
                              company=name, ats="eightfold", status=resp.status_code)
        if start == 0:
            reported = max(total, len(positions))
        if not positions:
            cut = start < total
            break

        for pos in positions[:max(max_postings - read, 0)]:
            read += 1
            job = _parse_position(pos, target, slug, host, domain)
            if job and job["external_id"] not in seen_ids:
                seen_ids.add(job["external_id"])
                jobs.append(job)

        start += len(positions)
        # The latest total: the board may have grown since the first page.
        if start >= total:
            cut = read < start
            break
        if read >= max_postings or out_of_time(company):
            cut = True
            break
        time.sleep(PAGE_PAUSE_SECONDS)

    def read_description(job: dict) -> str:
        resp = http_request("GET", f"https://{host}/api/pcsx/position_details",
                            params={"position_id": job["external_id"].removeprefix(f"eightfold-{slug}-"),
                                    "domain": domain, "hl": "en"},
                            headers={"Accept": "application/json"},
                            timeout=TIMEOUT, company=name, ats="eightfold")
        data = response_json(resp, company=name, ats="eightfold")
        body = data.get("data") if isinstance(data, dict) else None
        return body.get("jobDescription") if isinstance(body, dict) else None

    unread = add_descriptions(jobs, company, read_description, refused=refused)

    # Count distinct parsed postings, not rows: when pages shift between
    # requests one posting repeats and another is skipped.
    # A board that grew during the read can pass that count and still be cut.
    complete = not cut and len(jobs) >= reported
    log.info("Eightfold [%s] read %d of %d postings (%d unique, complete=%s)",
             name, read, reported, len(jobs), complete)
    return FetchResult(jobs, complete=complete, total_reported=reported, unread=unread)


def _parse_position(pos, target: Target, slug: str, host: str, domain: str) -> dict | None:
    try:
        role = normalize_position(pos, target, host, domain, "pcsx")
        if role is None:
            return None
        remote = role.remote
        if remote is None:
            remote = is_remote(role.location, role.title, "")
        posted = (role.posted_at or "").replace("Z", "+00:00")
        return {
            "external_id": f"eightfold-{slug}-{pos['id']}",
            "title": role.title,
            "company": target.company,
            "location": role.location,
            "department": role.extra.get("department", ""),
            # The search payload has no description or comp; the title stands in
            # until the description is read.
            "description": role.title,
            "url": role.url,
            "ats": "eightfold",
            "is_remote": remote,
            "posted_at": posted,
            "ats_published_at": posted or None,
            "salary_min": 0,
            "salary_max": 0,
        }
    except Exception as e:
        log.warning("Eightfold [%s] position parse error: %s", target.company, e)
        return None


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs
