"""
Workday ATS scraper.

Workday jobs API pattern:
  POST https://{slug}.{instance}.myworkdayjobs.com/wday/cxs/{slug}/{board}/jobs
  Body: {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}

Company dict must include:
  ats:         "workday"
  slug:        "goldmansachs"              # company identifier in Workday URL
  wd_instance: "wd1"                       # wd1, wd3, wd5 (from their careers URL)
  wd_board:    "GS"                        # board name from their careers URL
Optional:
  max_postings: 3000                       # stop reading after this many postings
  max_details:  40                         # descriptions requested per run, from
                                           # GET .../wday/cxs/{slug}/{board}{path}

The whole board is read with an empty search text. Workday reports the board
size as `total` on the first page; later pages may report 0.
"""

import logging
from typing import Generator

from .details import add_descriptions
from .utils import (
    FetchResult, ScrapeError, http_request, parse_posted_date, parse_salary,
    response_json,
)

log = logging.getLogger(__name__)

TIMEOUT = 20
# The orchestrator passes stored descriptions to scrapers that set this.
READS_DESCRIPTIONS = True
PAGE_SIZE = 20
DEFAULT_MAX_POSTINGS = 3000
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}


def _parse_posted_date(posted_str: str) -> str:
    """Workday-specific wrapper around the shared parse_posted_date helper.

    Preserves the legacy contract of returning "" (not None) for unparseable
    input so existing callers / upsert paths don't see a type change.
    """
    return parse_posted_date(posted_str) or ""


def fetch(company: dict) -> FetchResult:
    """Read a Workday board page by page.

    Raises ScrapeError when any request fails (a 404 means the company config
    is wrong). complete is True only when every posting the board reports was
    read and parsed.
    """
    slug = company.get("slug", "")
    instance = company.get("wd_instance", "wd5")
    board = company.get("wd_board", "External_Career_Site")
    name = company.get("name", slug)
    max_postings = company.get("max_postings", DEFAULT_MAX_POSTINGS)

    base_url = f"https://{slug}.{instance}.myworkdayjobs.com"
    api_url = f"{base_url}/wday/cxs/{slug}/{board}/jobs"

    jobs: list[dict] = []
    seen_ids: set[str] = set()
    read = 0
    total = 0
    offset = 0

    while True:
        payload = {"appliedFacets": {}, "limit": PAGE_SIZE, "offset": offset, "searchText": ""}
        resp = http_request("POST", api_url, json=payload, headers=dict(HEADERS),
                            timeout=TIMEOUT, company=name, ats="workday")
        data = response_json(resp, company=name, ats="workday")
        if not isinstance(data, dict) or not isinstance(data.get("jobPostings"), list):
            raise ScrapeError(f"Workday [{name}] unexpected response shape",
                              company=name, ats="workday", status=resp.status_code)

        postings = data["jobPostings"]
        if offset == 0:
            total = data.get("total") or 0
            if total < len(postings):
                total = len(postings)
        if not postings:
            break

        room = max_postings - read
        for p in postings[:max(room, 0)]:
            read += 1
            parsed = _parse_posting(p, slug, name, base_url, board)
            if parsed and parsed["external_id"] not in seen_ids:
                seen_ids.add(parsed["external_id"])
                jobs.append(parsed)

        offset += PAGE_SIZE
        if offset >= min(total, max_postings):
            break

    def read_description(job: dict) -> str:
        path = job["url"].removeprefix(f"{base_url}/{board}")
        resp = http_request("GET", f"{base_url}/wday/cxs/{slug}/{board}{path}",
                            headers=dict(HEADERS), timeout=TIMEOUT, company=name, ats="workday")
        data = response_json(resp, company=name, ats="workday")
        info = data.get("jobPostingInfo") if isinstance(data, dict) else None
        return info.get("jobDescription") if isinstance(info, dict) else None

    unread = add_descriptions(jobs, company, read_description)

    # Count distinct parsed postings, not rows: when pages shift between
    # requests one posting repeats and another is skipped.
    complete = len(jobs) >= total
    log.info("Workday [%s] read %d of %d postings (%d unique, complete=%s)",
             name, read, total, len(jobs), complete)
    return FetchResult(jobs, complete=complete, total_reported=total, unread=unread)


def _parse_posting(p: dict, slug: str, name: str, base_url: str, board: str) -> dict | None:
    try:
        job_path = p.get("externalPath") or ""
        raw_title = p.get("title") or ""

        # Stable unique ID from the path or title
        id_source = (job_path or raw_title[:50]).replace(" ", "-")
        location_text = p.get("locationsText") or ""
        is_remote = any(w in location_text.lower()
                        for w in ["remote", "work from home", "anywhere"])
        job_url = f"{base_url}/{board}{job_path}" if job_path else f"{base_url}/{board}"

        # The list payload has no description or comp; the title stands in until
        # the description is read.
        sal_min, sal_max = parse_salary(raw_title) if raw_title else (0, 0)

        return {
            "external_id": f"workday-{slug}-{id_source}",
            "title": raw_title,
            "company": name,
            "location": location_text,
            "department": "",
            "description": raw_title,
            "url": job_url,
            "ats": "workday",
            "is_remote": is_remote,
            "posted_at": _parse_posted_date(p.get("postedOn") or ""),
            "ats_published_at": None,
            "salary_min": sal_min,
            "salary_max": sal_max,
        }
    except Exception as e:
        log.warning("Workday [%s] posting parse error: %s", name, e)
        return None


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs
