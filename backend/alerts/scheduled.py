"""Dream-job alerts from the scheduled scrape: at most one Discord message a run.

`python main.py --send-alerts` calls send_alerts() after the scrape and before
the database is saved. The one thing it remembers is meta['alerts_watermark'].
A posting first seen after it is new. It moves only when Discord accepted the
message or there was nothing to send, so a failed message is sent again on the
next run.

Settings (environment):
  DISCORD_WEBHOOK_URL         where to post; unset or empty turns alerts off
  DASHBOARD_URL               linked after "+K more"
  ALERT_OPTIONS               comma separated switches. "skip-no-sponsorship"
                              leaves out postings stored as "says sponsorship is
                              not provided". The name is neutral because a public
                              run log lists every variable that is set.
  DREAM_COMPANIES, DREAM_ROLE_KEYWORDS, DREAM_ALERT_SCORE
                              which postings match, see alerts/notifier.py

The webhook address is a secret. Logs carry a status code or an exception class
only, never exception text, which can quote the address.
"""
import logging
import math
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests

from core import ingest, private, visibility
from core.sponsorship import NOT_PROVIDED
from storage.db import get_conn, init_db, meta_get, meta_set

log = logging.getLogger(__name__)

WATERMARK_KEY = "alerts_watermark"
MAX_EMBEDS = 10
TITLE_LIMIT = 200
LOCATION_LIMIT = 100
URL_LIMIT = 2048
# A posting with the content of one that closed this recently is a re-post.
REPOST_DAYS = 30
POST_TIMEOUT_SECONDS = 10
MAX_RETRY_WAIT_SECONDS = 10.0


def send_alerts(db_path: str) -> None:
    """Send this run's alert, if there is one. Never raises."""
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        log.info("Alerts are off: DISCORD_WEBHOOK_URL is not set")
        return
    try:
        init_db(db_path)
        with closing(get_conn(db_path)) as conn:
            visibility.register(conn)
            _alert(conn, webhook)
    except Exception as e:
        log.warning("Alert step failed: %s", type(e).__name__)


def _alert(conn: sqlite3.Connection, webhook: str) -> None:
    now = datetime.now(timezone.utc)
    watermark = meta_get(conn, WATERMARK_KEY)

    if watermark is None:
        # First run, or the saved state was lost: announce, and list no jobs.
        count = len(_matches(conn, since=""))
        noun = "role matches" if count == 1 else "roles match"
        if _deliver(webhook, _payload(f"Alerts are on. {count} open {noun} now.")):
            _move_watermark(conn, now)
            log.info("Alerts are on; %d open roles match", count)
        return

    repost_cutoff = (now - timedelta(days=REPOST_DAYS)).isoformat()
    jobs = _matches(conn, since=watermark, is_news=lambda job: (
        _source_was_read(conn, job, watermark)
        and not _is_repost(conn, job, watermark, repost_cutoff)))
    if not jobs:
        _move_watermark(conn, now)
        log.info("Alerts: nothing new to send")
    elif _deliver(webhook, _message(jobs)):
        _move_watermark(conn, now)
        log.info("Alerts: sent one message for %d new roles", len(jobs))


def _move_watermark(conn: sqlite3.Connection, moment: datetime) -> None:
    meta_set(conn, WATERMARK_KEY, moment.isoformat())
    conn.commit()


# --- which postings -----------------------------------------------------------

def _matches(conn: sqlite3.Connection, *, since: str,
             is_news: Callable[[dict], bool] = lambda job: True) -> list[dict]:
    """Open dream jobs first seen after `since`, best score first, one per content."""
    from alerts.notifier import is_dream_job  # reads its settings on import

    options = {o.strip() for o in os.environ.get("ALERT_OPTIONS", "").split(",")}
    skip_not_provided = "skip-no-sponsorship" in options
    rows = conn.execute(
        "SELECT * FROM jobs WHERE is_active = 1 AND first_seen_at > ? "
        "AND user_visible(title, relevance_score) "
        "ORDER BY relevance_score DESC, first_seen_at DESC, id", (since,),
    ).fetchall()

    found, contents = [], set()
    for job in map(dict, rows):
        if private.is_private(job["company"]) or not is_dream_job(job):
            continue
        if skip_not_provided and job["sponsorship"] == NOT_PROVIDED:
            continue
        if not is_news(job):
            continue
        content = job["content_hash"] or job["id"]
        if content not in contents:
            contents.add(content)
            found.append(job)
    return found


def _source_was_read(conn: sqlite3.Connection, job: dict, watermark: str) -> bool:
    """False on the first read of a company's board, when everything looks new.

    Career pages are read a few at a time, so for them the first read lasts until
    every listed posting has been asked for (core.ingest.record_caught_up).
    """
    if job["ats"] == "careers_page":
        caught_up = meta_get(conn, ingest.caught_up_key(job["company"]))
        return caught_up is not None and job["first_seen_at"] > caught_up
    return conn.execute(
        "SELECT 1 FROM jobs WHERE company = ? AND ats = ? AND first_seen_at <= ? LIMIT 1",
        (job["company"], job["ats"], watermark),
    ).fetchone() is not None


def _is_repost(conn: sqlite3.Connection, job: dict, watermark: str, cutoff: str) -> bool:
    """True when the same content was seen before and is open or closed lately."""
    return conn.execute(
        "SELECT 1 FROM jobs WHERE content_hash = ? AND first_seen_at <= ? "
        "AND (is_active = 1 OR COALESCE(closed_at, last_seen_at) > ?) LIMIT 1",
        (job["content_hash"], watermark, cutoff),
    ).fetchone() is not None


# --- the message ----------------------------------------------------------------

def _payload(content: str, embeds: list[dict] | None = None) -> dict:
    # An empty parse list: text such as "@everyone" in a title pings nobody.
    payload = {"content": content, "allowed_mentions": {"parse": []}}
    if embeds:
        payload["embeds"] = embeds
    return payload


def _message(jobs: list[dict]) -> dict:
    count = len(jobs)
    content = f"{count} new matching role{'' if count == 1 else 's'}"
    more = count - MAX_EMBEDS
    if more > 0:
        content += f"\n+{more} more"
        dashboard = os.environ.get("DASHBOARD_URL", "").strip()
        if dashboard:
            content += f": <{dashboard}>"
    return _payload(content, [_embed(job) for job in jobs[:MAX_EMBEDS]])


def _embed(job: dict) -> dict:
    location = (job["location"] or "").strip()[:LOCATION_LIMIT]
    fields = [
        ("Company", job["company"]),
        ("Location", location or "Not specified"),
        ("Match", f"{round(job['relevance_score'] * 100)}%"),
    ]
    salary = _salary(job["salary_min"], job["salary_max"])
    if salary:
        fields.append(("Salary", salary))
    embed = {
        "title": job["title"].strip()[:TITLE_LIMIT],
        "fields": [{"name": name, "value": value, "inline": True} for name, value in fields],
    }
    url = _link(job["url"] or "")
    if url:
        embed["url"] = url
    return embed


def _link(url: str) -> str:
    """The posting's address if Discord will take it, else "".

    Discord refuses the whole message for one link it cannot read, and the same
    message would then be tried, and refused, on every later run.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    url = requests.utils.requote_uri(url)
    return url if len(url) <= URL_LIMIT else ""


def _salary(low: int | None, high: int | None) -> str:
    figures = [f"${value // 1000}K" for value in (low, high) if value and value >= 1000]
    return "-".join(dict.fromkeys(figures))


# --- delivery -------------------------------------------------------------------

def _deliver(webhook: str, payload: dict) -> bool:
    """Post to the webhook, waiting once on a rate limit. True when accepted."""
    for attempt in (1, 2):
        try:
            response = _post(webhook, payload)
        except Exception as e:
            log.warning("Alert not sent: %s", type(e).__name__)
            return False
        status = response.status_code
        if status in (200, 204):
            return True
        if status != 429 or attempt == 2:
            break
        wait = _retry_after(response)
        log.warning("Alert rate limited (429); trying once more in %.1f s", wait)
        time.sleep(wait)

    if status == 404:
        log.warning("Alert not sent (404): the Discord webhook is gone. Create a new one "
                    "and save it in the DISCORD_WEBHOOK_URL secret.")
    else:
        log.warning("Alert not sent (status %s)", status)
    return False


def _post(webhook: str, payload: dict):
    # The HTTP library writes request paths to its debug log, and the path of a
    # webhook is the secret, so nothing is logged while the request runs.
    disabled = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        return requests.post(webhook, json=payload, timeout=POST_TIMEOUT_SECONDS,
                             allow_redirects=False)
    finally:
        logging.disable(disabled)


def _retry_after(response) -> float:
    """Seconds Discord asks for, kept between 0 and MAX_RETRY_WAIT_SECONDS."""
    try:
        wait = float(response.json()["retry_after"])
    except Exception:
        try:
            wait = float(response.headers["Retry-After"])
        except Exception:
            wait = 1.0
    if not math.isfinite(wait):
        return MAX_RETRY_WAIT_SECONDS
    return min(max(wait, 0.0), MAX_RETRY_WAIT_SECONDS)
