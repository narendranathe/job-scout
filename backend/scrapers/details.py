"""
Descriptions for boards whose list carries only the title.

A company entry may include:
  max_details:  40     # descriptions requested per run; without it, none
  descriptions: {external_id: text} already stored (set by the orchestrator);
                these are reused and not requested again
  unread_ids:   ids whose description an earlier run could not read, oldest
                attempt first (set by the orchestrator); they go last

Only postings whose title passes the title gate get a request, since no other
posting is shown. A failed request leaves the title as the description; it
does not make the board read partial.
"""

import logging
import time
from typing import Callable

from core.relevance import RelevanceEngine

from .utils import ScrapeError, html_to_text, out_of_time

log = logging.getLogger(__name__)

PAUSE_SECONDS = 1.0
_REFUSED = (401, 403, 429)
_MAX_FAILURES_IN_A_ROW = 3
_engine = RelevanceEngine()


def add_descriptions(jobs: list[dict], company: dict, read: Callable[[dict], str],
                     refused: bool = False) -> list[str]:
    """Set the description of `jobs` in place; `read` requests one posting's.

    `refused` says the host has already refused a request in this run, so none
    is sent. Returns the ids that are still unread after a failed attempt.
    """
    stored = company.get("descriptions") or {}
    missing = []
    for job in jobs:
        if job["external_id"] in stored:
            job["description"] = stored[job["external_id"]]
        elif _engine.is_relevant_title(job["title"]):
            missing.append(job)

    ids = {job["external_id"] for job in missing}
    retry = [i for i in company.get("unread_ids") or () if i in ids]
    position = {external_id: n for n, external_id in enumerate(retry, 1)}
    missing.sort(key=lambda job: position.get(job["external_id"], 0))

    attempted: set[str] = set()
    failed: list[str] = []
    failures = 0
    for job in missing[:0 if refused else company.get("max_details", 0)]:
        if out_of_time(company):
            break
        time.sleep(PAUSE_SECONDS)
        attempted.add(job["external_id"])
        try:
            text = read(job)
        except ScrapeError as err:
            log.warning("[%s] description not read: %s", company["name"], err)
            failed.append(job["external_id"])
            failures += 1
            if err.status in _REFUSED or failures >= _MAX_FAILURES_IN_A_ROW:
                break
            continue
        # Markup with no text, or the title again, would not count as stored and
        # so would be asked for first on every run.
        if (not isinstance(text, str)
                or html_to_text(text) in ("", html_to_text(job["title"]))):
            failed.append(job["external_id"])
            failures += 1
            if failures >= _MAX_FAILURES_IN_A_ROW:
                break
            continue
        failures = 0
        job["description"] = text
    return [i for i in retry if i not in attempted] + failed
