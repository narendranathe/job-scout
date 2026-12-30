"""
BambooHR ATS scraper.
Endpoint: GET https://{slug}.bamboohr.com/careers/list
Returns JSON job listings from their public API.
"""

import logging
from typing import Generator

from .utils import (
    FetchResult, ScrapeError, html_to_text, http_request, is_remote,
    response_json,
)

log = logging.getLogger(__name__)
TIMEOUT = 30


def fetch(company: dict) -> FetchResult:
    """Fetch a whole BambooHR board. Raises ScrapeError when the fetch fails."""
    slug = company["slug"]
    name = company["name"]

    # BambooHR has a JSON endpoint behind their careers page
    url = f"https://{slug}.bamboohr.com/careers/list"
    resp = http_request("GET", url, headers={"Accept": "application/json"},
                        timeout=TIMEOUT, company=name, ats="bamboohr")
    data = response_json(resp, company=name, ats="bamboohr")
    raw_jobs = data.get("result") if isinstance(data, dict) else None
    if not isinstance(raw_jobs, list):
        raise ScrapeError(f"BambooHR [{name}] unexpected format",
                          company=name, ats="bamboohr", status=resp.status_code)

    log.info("BambooHR [%s] -> %d jobs", name, len(raw_jobs))

    jobs: list[dict] = []
    for job in raw_jobs:
        try:
            location_parts = []
            loc = job.get("location") or {}
            if isinstance(loc, dict):
                for key in ["city", "state", "country"]:
                    if loc.get(key):
                        location_parts.append(loc[key])
            elif isinstance(loc, str):
                location_parts.append(loc)
            location = ", ".join(location_parts)

            department = job.get("departmentLabel") or job.get("department") or ""
            title = (job.get("jobOpeningName") or job.get("name") or "").strip()
            job_id = job.get("id") or ""
            full_text = html_to_text(job.get("description"), cap=None) or title

            jobs.append({
                "external_id": f"bh-{slug}-{job_id}",
                "title": title,
                "company": name,
                "location": location,
                "department": department,
                "description": full_text[:8000],
                "url": f"https://{slug}.bamboohr.com/careers/{job_id}",
                "ats": "bamboohr",
                "is_remote": is_remote(location, title, full_text),
                "posted_at": (job.get("dateCreated") or job.get("datePosted") or "")[:19],
                "ats_published_at": None,
                "salary_min": 0,
                "salary_max": 0,
            })
        except Exception as e:
            log.warning("BambooHR [%s] parse error: %s", name, e)
            continue
    # A posting that did not parse is still listed, so it must not be closed.
    return FetchResult(jobs, complete=len(jobs) == len(raw_jobs),
                       total_reported=len(raw_jobs))


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs
