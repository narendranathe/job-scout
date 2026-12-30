"""
Greenhouse ATS scraper.
API docs: https://developers.greenhouse.io/job-board.html

Endpoint: GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
Returns every public job posting of the board. No authentication required.
"""

import logging
from typing import Generator

from .utils import (
    FetchResult, ScrapeError, html_to_text, http_request, is_remote,
    parse_salary, response_json,
)

log = logging.getLogger(__name__)

BASE_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
TIMEOUT = 30
EU_BOARD_PREFIX = "https://job-boards.eu.greenhouse.io/"


def _posting_url(job: dict, slug: str, job_id) -> str:
    """Link to one posting. A board on the EU host has no page under
    boards.greenhouse.io to rely on, so the address the API gives is used."""
    given = job.get("absolute_url")
    if isinstance(given, str) and given.startswith(EU_BOARD_PREFIX):
        return given
    return f"https://boards.greenhouse.io/{slug}/jobs/{job_id}"


def fetch(company: dict) -> FetchResult:
    """Fetch a whole Greenhouse board. Raises ScrapeError when the fetch fails."""
    slug = company["slug"]
    name = company["name"]

    resp = http_request("GET", BASE_URL.format(slug=slug), params={"content": "true"},
                        timeout=TIMEOUT, company=name, ats="greenhouse")
    data = response_json(resp, company=name, ats="greenhouse")
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ScrapeError(f"Greenhouse [{name}] unexpected response shape",
                          company=name, ats="greenhouse", status=resp.status_code)

    raw_jobs = data["jobs"]
    log.info("Greenhouse [%s] -> %d jobs", name, len(raw_jobs))

    jobs: list[dict] = []
    for job in raw_jobs:
        try:
            loc_obj = job.get("location") or {}
            if isinstance(loc_obj, dict):
                location = loc_obj.get("name") or ""
            elif isinstance(loc_obj, str):
                location = loc_obj
            else:
                location = ""

            departments = job.get("departments") or []
            department = (departments[0].get("name") or "") if departments else ""

            full_text = html_to_text(job.get("content"), cap=None)
            title = (job.get("title") or "").strip()
            job_id = job.get("id") or ""
            sal_min, sal_max = parse_salary(full_text) if full_text else (0, 0)

            jobs.append({
                "external_id": f"gh-{slug}-{job_id}",
                "title": title,
                "company": name,
                "location": location,
                "department": department,
                "description": full_text[:8000],
                "url": _posting_url(job, slug, job_id),
                "ats": "greenhouse",
                "is_remote": is_remote(location, title, full_text),
                "posted_at": (job.get("updated_at") or job.get("first_published") or "")[:19],
                "ats_published_at": job.get("first_published") or None,
                "salary_min": sal_min,
                "salary_max": sal_max,
            })
        except Exception as e:
            log.warning("Greenhouse [%s] job parse error: %s", name, e)
            continue
    # A posting that did not parse is still listed, so it must not be closed.
    return FetchResult(jobs, complete=len(jobs) == len(raw_jobs),
                       total_reported=len(raw_jobs))


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs
