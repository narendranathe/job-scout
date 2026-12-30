"""
Shared utilities for all ATS scrapers.
"""

import html
import logging
import math
import os
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Callable, TypeVar

import requests

import version

log = logging.getLogger(__name__)

T = TypeVar("T")


class ScrapeError(Exception):
    """A fetch failed. Never means "the board is empty"."""

    def __init__(self, message: str, *, company: str = "", ats: str = "",
                 status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.company = company
        self.ats = ats
        self.status = status
        # Seconds the server asked us to wait (Retry-After), if it said.
        self.retry_after = retry_after


@dataclass
class FetchResult:
    jobs: list[dict] = field(default_factory=list)
    # False when the scraper knows it did not read the whole board.
    complete: bool = True
    total_reported: int | None = None
    # Ids of stored postings the board still lists but that were not read again.
    listed: set[str] = field(default_factory=set)
    # Set only by a reader that fetches posting pages one by one: True while some
    # listed postings have not been asked for yet, False once all have been.
    backlog: bool | None = None


def _build_user_agent() -> str:
    override = os.environ.get("JOBSCOUT_USER_AGENT")
    if override:
        return override
    return f"JobScout/{version.VERSION} (+https://github.com/narendranathe/job-scout)"


USER_AGENT = _build_user_agent()


def parse_retry_after(value) -> float | None:
    """Read a Retry-After header: whole seconds or an HTTP date.

    Returns the wait in seconds, or None when the value is missing, negative,
    not a number or not a date.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max((when - datetime.now(timezone.utc)).total_seconds(), 0.0)
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def http_request(method: str, url: str, *, company: str = "", ats: str = "",
                 timeout: float = 20, **kwargs) -> requests.Response:
    """Single HTTP entry point for the API scrapers.

    Sets the User-Agent and raises ScrapeError on a network error or a status
    of 400 or more. The status is kept on the error, and so is the Retry-After
    wait that a 429 or 503 may carry.
    """
    headers = dict(kwargs.pop("headers", None) or {})
    headers["User-Agent"] = USER_AGENT
    try:
        resp = requests.request(method, url, headers=headers, timeout=timeout, **kwargs)
    except requests.RequestException as e:
        raise ScrapeError(f"{ats or 'http'} [{company}] request failed: {e}",
                          company=company, ats=ats) from e
    if resp.status_code >= 400:
        retry_after = None
        if resp.status_code in (429, 503):
            retry_after = parse_retry_after((getattr(resp, "headers", None) or {}).get("Retry-After"))
        raise ScrapeError(f"{ats or 'http'} [{company}] HTTP {resp.status_code} for {url}",
                          company=company, ats=ats, status=resp.status_code,
                          retry_after=retry_after)
    return resp


def response_json(resp, *, company: str = "", ats: str = ""):
    """Decode a JSON body; a body that is not JSON is a failed fetch."""
    try:
        return resp.json()
    except ValueError as e:
        raise ScrapeError(f"{ats} [{company}] response was not JSON: {e}",
                          company=company, ats=ats, status=getattr(resp, "status_code", None)) from e

# Date-extraction patterns. Ordered by specificity so an absolute date
# in the same blob beats a relative offset (e.g. "Posted 2025-04-15 · 99 days ago").
_DATE_ISO_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_DATE_US_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_DATE_DAYS_AGO_RE = re.compile(r"(\d+)\s+days?\s+ago", re.IGNORECASE)
_DATE_HOURS_AGO_RE = re.compile(r"(\d+)\s+hours?\s+ago", re.IGNORECASE)
_DATE_TODAY_RE = re.compile(r"\b(posted\s+today|just\s+posted|today)\b", re.IGNORECASE)


def parse_posted_date(text: str) -> str | None:
    """Extract a posted date from raw ATS/portal text → ISO-8601 UTC string.

    Handles four formats commonly seen across ATS pages:
        • ISO date     "2025-04-15"
        • US date      "04/15/2025"   (MM/DD/YYYY — Workday convention)
        • Relative     "5 days ago", "6 hours ago"
        • Same-day     "Posted today", "Just posted"

    Returns None when no signal is found (uniform across callers). Relative
    offsets are anchored to `datetime.now(UTC)` at call time. Absolute dates
    win over relative offsets when both appear in the same blob. Bounds-checked
    on the relative offsets to prevent regex matches against unrelated numbers
    (e.g. "10000 days ago" from a salary string) producing a 1970 date.
    """
    if not text:
        return None

    m = _DATE_ISO_RE.search(text)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            ).isoformat()
        except ValueError:
            pass

    m = _DATE_US_RE.search(text)
    if m:
        try:
            return datetime.strptime(
                f"{m.group(1)}/{m.group(2)}/{m.group(3)}", "%m/%d/%Y"
            ).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            pass

    m = _DATE_DAYS_AGO_RE.search(text)
    if m:
        try:
            days = int(m.group(1))
            if 0 <= days <= 3650:
                return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        except ValueError:
            pass

    m = _DATE_HOURS_AGO_RE.search(text)
    if m:
        try:
            hours = int(m.group(1))
            if 0 <= hours <= 24 * 365:
                return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        except ValueError:
            pass

    if _DATE_TODAY_RE.search(text):
        return datetime.now(timezone.utc).isoformat()

    return None

REMOTE_KEYWORDS = [
    "remote", "anywhere", "distributed", "work from home",
    "fully remote", "100% remote", "remote-first", "wfh",
    "telecommute", "virtual",
]


def is_remote(location: str, title: str, description: str) -> bool:
    """Return True if any remote signal appears in location, title, or description."""
    combined = f"{location} {title} {description[:500]}".lower()
    return any(kw in combined for kw in REMOTE_KEYWORDS)


_BLOCK_TAGS = {"p", "div", "br", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "tr", "section"}
_SKIP_TAGS = {"script", "style"}
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            return
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:  # li ends without a break; the next li starts one
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(raw: str | None, cap: int | None = 8000) -> str:
    """Turn (possibly escaped) HTML into readable plain text.

    Unescapes until stable (Greenhouse sends escaped HTML), strips tags while
    keeping paragraph and list structure, redacts email addresses and
    truncates to ``cap`` characters (``None`` means no cap).
    """
    if not raw:
        return ""
    text = raw
    for _ in range(3):
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped
    parser = _TextExtractor()
    # Whatever "&" is left after unescaping is literal; hide it from the parser.
    parser.feed(text.replace("&", "&amp;"))
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    # Each substitution walks the whole text, and every posting comes through
    # here twice a cycle. So each runs only when the text holds something it
    # would change.
    if "  " in text or "\t" in text:
        text = re.sub(r"[ \t]+", " ", text)
    if " \n" in text or "\n " in text:
        text = re.sub(r" ?\n ?", "\n", text)
    if "\n\n\n" in text:
        text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip()
    if "@" in text:
        text = _EMAIL_RE.sub("[email]", text)
    if cap is not None:
        text = text[:cap]
    return text


strip_html = html_to_text  # backwards-compatible alias


# Range separator: hyphen, en-dash, em-dash, or "to"
_SEP = r'(?:\s*[-–—]\s*|\s+to\s+)'
_HOURS_PER_YEAR = 2080  # 40 hrs/wk × 52 wk — standard FTE annualization

# Each pattern is (regex, kind). All patterns must be anchored on a literal $ or
# K/k suffix to avoid matching unrelated numeric strings (referral bonuses,
# equity grants, year counts). Quantifiers are bounded — no catastrophic backtracking.
SALARY_PATTERNS = [
    # 1. K-suffix range: $180K - $250K, $200K to $280K, $200K–$280K
    (r'\$(\d{2,3})\s*[Kk]' + _SEP + r'\$?(\d{2,3})\s*[Kk]', 'k_range'),
    # 2. Comma format range: $80,000 - $120,000, $200,000 to $280,000
    (r'\$(\d{2,3}),(\d{3})' + _SEP + r'\$?(\d{2,3}),(\d{3})', 'comma_range'),
    # 3. K-suffix with USD/per year suffix: 180K-250K USD
    (r'(\d{2,3})\s*[Kk]' + _SEP + r'(\d{2,3})\s*[Kk]\s*(?:USD|per\s+year)', 'k_usd'),
    # 4. Hourly range: $50-$70/hr, $50 to $70 per hour → annualize × 2080
    (r'\$(\d{2,3})' + _SEP + r'\$?(\d{2,3})\s*(?:/|\s*per\s+)(?:hr|hour)\b', 'hourly_range'),
    # 5. Hourly single: $50/hr, $50 per hour → both min and max get the same value
    (r'\$(\d{1,3})\s*(?:/|\s*per\s+)(?:hr|hour)\b', 'hourly_single'),
]

# Words appearing immediately before a $-amount that indicate it's NOT base salary.
# Catches: "signing bonus of $25,000 to $50,000", "equity grant $200,000 to $400,000",
# "tuition cap $10,500 - $15,000", "referral bonus of $5,000", "401(k) match up to $X".
# Lower-cased; "equity" alone is not here because "Salary $200K plus equity" is common
# and the negative cue follows the match, not precedes it.
_NEGATIVE_CONTEXT_WORDS = (
    'bonus', 'rsu', 'grant', 'stipend', 'tuition', 'reimbursement',
    'referral', '401(k)', '401k', 'sign-on', 'signing', 'scholarship',
    'severance', 'relocation', 'equity grant', 'stock grant',
)


def _has_negative_context_before(text: str, match_start: int, window: int = 30) -> bool:
    """True if a non-salary qualifier appears in the `window` chars before the match.
    Only the leading context is inspected — trailing words like 'plus equity' after a
    legitimate base-salary range must not cause rejection.
    """
    before = text[max(0, match_start - window):match_start].lower()
    return any(kw in before for kw in _NEGATIVE_CONTEXT_WORDS)


def parse_salary(text: str) -> tuple:
    """Extract (salary_min, salary_max) from JD text. Returns (0, 0) if no range found.

    Handles K-suffix ranges, full-number ranges (with optional 2-digit prefix
    like $80,000-$120,000), and hourly rates (annualized as rate × 2080).
    Non-monetary or vague phrases ("competitive", "equity only") naturally
    fall through to (0, 0) because no pattern matches.

    Matches with a non-salary qualifier in the preceding 30 chars (signing bonus,
    equity grant, tuition cap, 401(k) match, etc.) are rejected — without that
    filter, ranges like "$25,000 to $50,000 signing bonus" would pollute salary.

    First valid match wins. Multi-region postings ("Bay Area: $300K-$400K,
    NYC: $280K-$350K") take the first cited range; pickle-the-max behavior
    is a future enhancement (see PR notes).
    """
    if not text:
        return 0, 0

    for pattern, kind in SALARY_PATTERNS:
        for m in re.finditer(pattern, text):
            if _has_negative_context_before(text, m.start()):
                continue
            try:
                if kind in ('k_range', 'k_usd'):
                    lo = int(m.group(1)) * 1000
                    hi = int(m.group(2)) * 1000
                elif kind == 'comma_range':
                    lo = int(m.group(1)) * 1000 + int(m.group(2))
                    hi = int(m.group(3)) * 1000 + int(m.group(4))
                elif kind == 'hourly_range':
                    lo = int(m.group(1)) * _HOURS_PER_YEAR
                    hi = int(m.group(2)) * _HOURS_PER_YEAR
                elif kind == 'hourly_single':
                    lo = hi = int(m.group(1)) * _HOURS_PER_YEAR
                else:
                    continue
            except (ValueError, IndexError):
                continue

            # Sanity bounds: realistic FTE salary ($10k–$1M annualized).
            # Rejects mis-parses like a 4-digit year or contractor flat fees.
            if 10_000 <= lo <= hi <= 1_000_000:
                return lo, hi
    return 0, 0


def scrape_with_retry(fn, company_name: str, max_attempts: int = 3, base_delay: float = 2.0) -> list:
    """
    Call fn() up to max_attempts times with exponential backoff.
    Returns [] and logs error if all attempts fail — never raises.

    The empty list it returns after a failure looks like an empty board, so
    the scrape orchestrator uses fetch_with_retry() instead.
    """
    for attempt in range(max_attempts):
        try:
            return fn()
        except Exception as e:
            if attempt == max_attempts - 1:
                log.error("x %s — all %d attempts failed: %s", company_name, max_attempts, e)
                return []
            delay = base_delay * (2 ** attempt)  # 2s, 4s
            log.warning("x %s — attempt %d failed (%s), retrying in %.0fs",
                        company_name, attempt + 1, e, delay)
            time.sleep(delay)
    return []


# Retry timing. A server that asks us to wait longer than MAX_RETRY_AFTER
# seconds is not worth waiting for inside one sweep: the company is skipped for
# this run (its jobs stay as they are) and tried again on the next one.
MAX_RETRY_AFTER = 10.0
# Random extra wait, up to this many seconds, so retries do not line up.
JITTER_MAX = 0.5


def fetch_with_retry(fn: Callable[[], T], company_name: str, max_attempts: int = 3,
                     base_delay: float = 2.0) -> T:
    """Call fn() with backoff, re-raising the last ScrapeError.

    Retries network errors (status None), 429 and 5xx. Any other 4xx is raised
    at once. Errors that are not ScrapeError are not retried.

    When the server sent Retry-After the wait is that value, otherwise
    base_delay doubles each attempt. A little random jitter is added either
    way. A Retry-After longer than MAX_RETRY_AFTER is not waited out.
    """
    for attempt in range(max_attempts):
        try:
            return fn()
        except ScrapeError as e:
            retryable = e.status is None or e.status == 429 or e.status >= 500
            if not retryable or attempt == max_attempts - 1:
                log.error("x %s - fetch failed after %d attempt(s): %s",
                          company_name, attempt + 1, e)
                raise
            if e.retry_after is not None:
                if e.retry_after > MAX_RETRY_AFTER:
                    log.error("x %s - server asked for a %.0fs wait, giving up for this run: %s",
                              company_name, e.retry_after, e)
                    raise
                delay = e.retry_after
            else:
                delay = base_delay * (2 ** attempt)
            delay += random.uniform(0, JITTER_MAX)
            log.warning("x %s - attempt %d failed (%s), retrying in %.1fs",
                        company_name, attempt + 1, e, delay)
            time.sleep(delay)
    raise ScrapeError(f"{company_name}: no attempts made", company=company_name)  # max_attempts < 1
