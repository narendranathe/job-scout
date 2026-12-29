"""
Ashby ATS scraper.
Endpoint: GET https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true
Returns JSON with a 'jobs' array. No authentication required.
"""

import logging
from typing import Generator

from .utils import (
    FetchResult, ScrapeError, html_to_text, http_request, is_remote,
    parse_salary, response_json,
)

log = logging.getLogger(__name__)

BASE_URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}"
TIMEOUT = 30


def fetch(company: dict) -> FetchResult:
    """Fetch a whole Ashby board. Raises ScrapeError when the fetch fails."""
    slug = company["slug"]
    name = company["name"]

    resp = http_request("GET", BASE_URL.format(slug=slug),
                        params={"includeCompensation": "true"},
                        timeout=TIMEOUT, company=name, ats="ashby")
    data = response_json(resp, company=name, ats="ashby")
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ScrapeError(f"Ashby [{name}] unexpected response shape",
                          company=name, ats="ashby", status=resp.status_code)

    raw_jobs = data["jobs"]
    log.info("Ashby [%s] -> %d jobs", name, len(raw_jobs))

    jobs: list[dict] = []
    for job in raw_jobs:
        try:
            location = job.get("location") or ""
            if isinstance(location, dict):
                location = location.get("name") or ""

            department = job.get("department") or ""
            if isinstance(department, dict):
                department = department.get("name") or ""

            full_text = html_to_text(
                job.get("descriptionPlain") or job.get("descriptionHtml")
                or job.get("description"), cap=None)
            title = (job.get("title") or "").strip()
            remote = bool(job.get("isRemote")) or is_remote(location, title, full_text)

            apply_url = job.get("jobUrl") or f"https://jobs.ashbyhq.com/{slug}/{job.get('id') or ''}"

            sal_min, sal_max = _extract_salary(job, "min"), _extract_salary(job, "max")
            if not sal_min and not sal_max:
                sal_min, sal_max = parse_salary(full_text) if full_text else (0, 0)

            jobs.append({
                "external_id": f"ab-{slug}-{job.get('id') or ''}",
                "title": title,
                "company": name,
                "location": location,
                "department": department,
                "description": full_text[:8000],
                "url": apply_url,
                "ats": "ashby",
                "is_remote": remote,
                "posted_at": (job.get("publishedAt") or job.get("updatedAt") or "")[:19],
                "ats_published_at": job.get("publishedAt") or None,
                "salary_min": sal_min,
                "salary_max": sal_max,
            })
        except Exception as e:
            log.warning("Ashby [%s] job parse error: %s", name, e)
            continue
    # A posting that did not parse is still listed, so it must not be closed.
    return FetchResult(jobs, complete=len(jobs) == len(raw_jobs),
                       total_reported=len(raw_jobs))


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs


def _extract_salary(job: dict, bound: str) -> int:
    comp = job.get("compensation") or {}
    if not comp:
        return 0
    try:
        ranges = comp.get("ranges") or []
        if ranges:
            val = ranges[0].get(f"{bound}Value") or ranges[0].get(bound) or 0
            return int(val) if val else 0
        for part in comp.get("summaryComponents") or []:
            if (part.get("compensationType") or "").lower() == "salary":
                val = part.get(f"{bound}Value") or 0
                return int(val) if val else 0
    except (TypeError, ValueError, IndexError, AttributeError):
        pass
    return 0
