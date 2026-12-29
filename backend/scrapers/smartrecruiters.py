"""
SmartRecruiters ATS scraper.
Endpoint: GET https://api.smartrecruiters.com/v1/companies/{slug}/postings
Returns JSON with a 'content' array and pagination. No authentication required.
"""

import logging
from typing import Generator

from .utils import (
    FetchResult, ScrapeError, html_to_text, http_request, is_remote,
    response_json,
)

log = logging.getLogger(__name__)

BASE_URL = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
TIMEOUT = 30
PAGE_SIZE = 100
MAX_PAGES = 20  # safety limit: 2000 postings


def fetch(company: dict) -> FetchResult:
    """Fetch a SmartRecruiters board, page by page.

    Raises ScrapeError when any page fails. Returns complete=False when fewer
    distinct postings were parsed than the API reports.
    """
    slug = company["slug"]
    name = company["name"]
    offset = 0
    total_found = 0
    jobs: list[dict] = []
    exhausted = False

    for page in range(MAX_PAGES):
        resp = http_request("GET", BASE_URL.format(slug=slug),
                            params={"offset": offset, "limit": PAGE_SIZE},
                            timeout=TIMEOUT, company=name, ats="smartrecruiters")
        data = response_json(resp, company=name, ats="smartrecruiters")
        if not isinstance(data, dict) or not isinstance(data.get("content"), list):
            raise ScrapeError(f"SmartRecruiters [{name}] unexpected response shape",
                              company=name, ats="smartrecruiters", status=resp.status_code)

        raw_jobs = data["content"]
        total_found = data.get("totalFound") or 0
        if not raw_jobs:
            exhausted = True
            break

        log.info("SmartRecruiters [%s] page %d -> %d jobs", name, page, len(raw_jobs))
        for job in raw_jobs:
            parsed = _parse_job(job, slug, name)
            if parsed:
                jobs.append(parsed)

        offset += PAGE_SIZE
        if offset >= total_found:
            exhausted = True
            break

    # Unparsed or skipped postings are still listed, so the read is partial.
    unique = len({job["external_id"] for job in jobs})
    complete = (exhausted or offset >= total_found) and unique >= total_found
    log.info("SmartRecruiters [%s] total: %d jobs (complete=%s)", name, len(jobs), complete)
    return FetchResult(jobs, complete=complete,
                       total_reported=total_found if total_found else None)


def _parse_job(job: dict, slug: str, name: str) -> dict | None:
    try:
        loc = job.get("location") or {}
        location = ", ".join(filter(None, [loc.get("city"), loc.get("region"), loc.get("country")]))

        dept_obj = job.get("department") or {}
        department = (dept_obj.get("label") or "") if isinstance(dept_obj, dict) else ""

        title = (job.get("name") or "").strip()
        # The list endpoint has no full description; use the title plus the
        # first custom field label when there is one.
        custom = job.get("customField") or []
        extra = (custom[0].get("valueLabel") or "") if custom and isinstance(custom[0], dict) else ""
        full_text = html_to_text(f"{title} {extra}", cap=None)

        job_id = job.get("id") or ""
        ref = job.get("ref") or job_id
        apply_url = job.get("ref") or f"https://jobs.smartrecruiters.com/{slug}/{job_id}"
        if not apply_url.startswith("http"):
            apply_url = f"https://jobs.smartrecruiters.com/{slug}/{ref}"

        return {
            "external_id": f"sr-{slug}-{job_id}",
            "title": title,
            "company": name,
            "location": location,
            "department": department,
            "description": full_text[:8000],
            "url": apply_url,
            "ats": "smartrecruiters",
            "is_remote": bool(loc.get("remote")) or is_remote(location, title, full_text),
            "posted_at": (job.get("releasedDate") or job.get("createdOn") or "")[:19],
            "ats_published_at": None,
            "salary_min": 0,
            "salary_max": 0,
        }
    except Exception as e:
        log.warning("SmartRecruiters [%s] parse error: %s", name, e)
        return None


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs
