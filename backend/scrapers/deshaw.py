"""
D.E. Shaw careers: the job data embedded in one public page.
Endpoint: GET https://www.deshaw.com/careers/choose-your-path
The page's __NEXT_DATA__ JSON holds regularJobs and internships. Only the
active ones are kept. One request per read: the site's robots.txt disallows
/careers/open-roles and /recruit/, so redirects are not followed.

Company dict must include:
  ats:  "deshaw"
  slug: "deshaw"
"""

import json
import logging
import re
from typing import Generator

from .utils import FetchResult, ScrapeError, http_request, is_remote

log = logging.getLogger(__name__)

URL = "https://www.deshaw.com/careers/choose-your-path"
TIMEOUT = 20
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def fetch(company: dict) -> FetchResult:
    """Read every active job and internship from the careers page.

    Raises ScrapeError when the request fails or the page does not hold both
    job lists. complete is False when an entry could not be read.
    """
    name = company["name"]
    resp = http_request("GET", URL, headers={"Accept": "text/html"}, timeout=TIMEOUT,
                        allow_redirects=False, company=name, ats="deshaw")
    resp.encoding = "utf-8"
    rows = _rows(resp, name)

    jobs: list[dict] = []
    unread = 0
    for row in rows:
        try:
            data = row["data"]
            if data["activeOnJobsListing"] is False:
                continue
            jobs.append(_parse_job(data, name))
        except Exception as e:
            unread += 1
            log.warning("D.E. Shaw [%s] job parse error: %r", name, e)

    if not jobs:
        raise ScrapeError(f"D.E. Shaw [{name}] no active job could be read",
                          company=name, ats="deshaw", status=resp.status_code)
    log.info("D.E. Shaw [%s] read %d active postings (%d unreadable)", name, len(jobs), unread)
    return FetchResult(jobs, complete=not unread, total_reported=len(jobs) + unread)


def _rows(resp, name: str) -> list:
    match = _NEXT_DATA.search(resp.text) if resp.status_code == 200 else None
    try:
        props = json.loads(match.group(1))["props"]["pageProps"]
        regular, interns = props["regularJobs"], props["internships"]
        ok = (isinstance(regular, list) and isinstance(interns, list)
              and not props.get("jobsFetchingError"))
    except (AttributeError, KeyError, TypeError, ValueError):
        ok = False
    if not ok:
        raise ScrapeError(f"D.E. Shaw [{name}] unexpected page (HTTP {resp.status_code})",
                          company=name, ats="deshaw", status=resp.status_code)
    return regular + interns


def _parse_job(data: dict, name: str) -> dict:
    title = data["displayName"].strip()
    slug = data["jobUrl"].strip().lower()
    if not title or not slug:
        raise ValueError("job without a title or address")
    text = data.get("jobDescription") or {}
    description = "".join(
        f"<div>{text[key]}</div>"
        for key in ("websiteDescription", "responsibilitiesHtml", "peopleWeAreLookingForStr")
        if text.get(key)
    )
    meta = data.get("jobMetadata") or {}
    location = "; ".join(loc["name"] for loc in meta.get("jobLocations") or [] if loc.get("name"))
    return {
        "external_id": f"deshaw-{int(data['id'])}",
        "title": title,
        "company": name,
        "location": location,
        "department": (data.get("department") or {}).get("name") or "",
        "description": description,
        "url": f"https://www.deshaw.com/careers/{slug}",
        "ats": "deshaw",
        "is_remote": is_remote(location, title, ""),
        # The page carries no posting date.
        "posted_at": "",
        "ats_published_at": None,
        "salary_min": 0,
        "salary_max": 0,
    }


def scrape(company: dict) -> Generator[dict, None, None]:
    """Compatibility wrapper: yields the jobs of fetch()."""
    yield from fetch(company).jobs
