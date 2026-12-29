"""
Lever ATS scraper.
Endpoint: GET https://api.lever.co/v0/postings/{slug}?mode=json
Returns a JSON array of all public job postings. No authentication required.
"""

import logging
from datetime import datetime, timezone
from typing import Generator

from .utils import (
    FetchResult, ScrapeError, html_to_text, http_request, is_remote,
    parse_salary, response_json,
)

log = logging.getLogger(__name__)

BASE_URL = "https://api.lever.co/v0/postings/{slug}"
TIMEOUT = 30


def fetch(company: dict) -> FetchResult:
    """Fetch a whole Lever board. Raises ScrapeError when the fetch fails."""
    slug = company["slug"]
    name = company["name"]

    resp = http_request("GET", BASE_URL.format(slug=slug), params={"mode": "json"},
                        timeout=TIMEOUT, company=name, ats="lever")
    raw_jobs = response_json(resp, company=name, ats="lever")
    if not isinstance(raw_jobs, list):
        raise ScrapeError(f"Lever [{name}] unexpected response type: {type(raw_jobs).__name__}",
                          company=name, ats="lever", status=resp.status_code)

    log.info("Lever [%s] -> %d jobs", name, len(raw_jobs))

    jobs: list[dict] = []
    for job in raw_jobs:
        try:
            cats = job.get("categories") or {}
            location = cats.get("location") or ""
            department = cats.get("department") or ""
            team = cats.get("team") or ""

            raw_desc = job.get("descriptionPlain") or ""
            if not raw_desc:
                parts = []
                for lst in job.get("lists") or []:
                    parts.append(f"<p>{lst.get('text') or ''}</p>{lst.get('content') or ''}")
                raw_desc = "".join(parts)
            full_text = html_to_text(raw_desc, cap=None)

            title = (job.get("text") or "").strip()
            sal_min, sal_max = _parse_salary(job, "min"), _parse_salary(job, "max")
            if not sal_min and not sal_max:
                sal_min, sal_max = parse_salary(full_text) if full_text else (0, 0)

            jobs.append({
                "external_id": f"lv-{slug}-{job.get('id') or ''}",
                "title": title,
                "company": name,
                "location": location,
                "department": department or team,
                "description": full_text[:8000],
                "url": job.get("hostedUrl") or job.get("applyUrl") or "",
                "ats": "lever",
                "is_remote": is_remote(location, title, full_text),
                "posted_at": _epoch_to_iso(job.get("createdAt")),
                "ats_published_at": _epoch_to_iso(job.get("createdAt")) or None,
                "salary_min": sal_min,
                "salary_max": sal_max,
            })
        except Exception as e:
            log.warning("Lever [%s] job parse error: %s", name, e)
            continue
    # A posting that did not parse is still listed, so it must not be closed.
    return FetchResult(jobs, complete=len(jobs) == len(raw_jobs),
                       total_reported=len(raw_jobs))


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs


def _epoch_to_iso(ms) -> str:
    if not ms:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _parse_salary(job: dict, bound: str) -> int:
    """Try to extract salary from Lever's salaryRange field."""
    try:
        salary = job.get("salaryRange") or {}
        if salary and bound in salary:
            return int(salary[bound])
    except (TypeError, ValueError):
        pass
    return 0
