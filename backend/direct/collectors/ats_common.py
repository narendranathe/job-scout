"""Shared helpers for the stream-01 ATS collectors (no registration here).

Everything below is pure (no network, no database).  The collectors in
``ats_<name>.py`` do all I/O through the ``PoliteClient`` they are handed.

Conventions used by every ATS collector
---------------------------------------
* ``role.url`` is the employer's canonical posting URL (tracking parameters
  stripped), ``external_id`` is ``"<ats>:<slug>:<id>"``.
* ``posted_at`` is only ever the employer's own publication date; when the
  feed has none the role carries ``None`` and freshness falls back to the
  store-owned ``first_seen_at`` (collectors never set that column).
* Compensation comes from structured fields first; the JD-text heuristic
  (``scrapers.utils.parse_salary``) is only a fallback and is marked with
  ``extra["comp_source"] == "text"`` so later stages can weigh it.
* Coverage ``detail`` is a ``"; "``-joined list of ``key=value`` notes
  (``pages=3; roles=240; cap_hit=...``) built with :class:`Notes`.  Hitting a
  pagination/role safety cap is ALWAYS recorded there as ``cap_hit=...``.
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from direct.models import CoverageEntry, Target

log = logging.getLogger(__name__)

HOURS_PER_YEAR = 2080
#: Query parameters that are tracking noise, never part of a posting identity.
_TRACKING_PARAMS = {
    "gh_src", "source", "src", "ref", "referrer", "lever-source", "lever-via",
    "ashby_source", "ashby_source_platform", "utm_source_platform", "from_theconsensus",
}


# --------------------------------------------------------------------------- #
# Coverage detail notes
# --------------------------------------------------------------------------- #


class Notes:
    """Ordered ``key=value`` notes rendered into ``CoverageEntry.detail``."""

    def __init__(self) -> None:
        self._parts: list[str] = []

    def add(self, key: str, value: Any = None) -> None:
        self._parts.append(key if value is None else f"{key}={value}")

    def text(self) -> str:
        return "; ".join(self._parts)

    def __bool__(self) -> bool:
        return bool(self._parts)


def param_int(target: Target, key: str, default: int, *, minimum: int = 1) -> int:
    """Integer target parameter with a floor (bad values fall back to default)."""
    value = (target.params or {}).get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(minimum, value)


def slug_of(target: Target) -> Optional[str]:
    slug = (target.params or {}).get("slug")
    return slug.strip() if isinstance(slug, str) and slug.strip() else None


# --------------------------------------------------------------------------- #
# HTTP result -> coverage
# --------------------------------------------------------------------------- #


def failure_status(res) -> str:
    """Coverage status for a non-ok ``HttpResult``.

    Like ``HttpResult.suggested_status`` but a 429 is always ``rate_limited``
    (Workday answers 429 together with a challenge page, which the client
    classifies as ``blocked``; either way we back off and never retry).
    """
    if getattr(res, "robots_disallowed", False):
        return "robots_disallowed"
    if getattr(res, "rate_limited", False) or res.status == 429:
        return "rate_limited"
    if getattr(res, "blocked", False):
        return "blocked"
    if res.status in (404, 410):
        return "not_found"
    if getattr(res, "timed_out", False):
        return "timeout"
    return "error"


def fail_entry(target: Target, res, notes: Optional[Notes] = None, *, status: Optional[str] = None) -> CoverageEntry:
    notes = notes or Notes()
    st = status or failure_status(res)
    if res.error:
        notes.add("error", res.error)
    elif res.status:
        notes.add("http", res.status)
    return CoverageEntry(target.company, target.ats, st, http_status=res.status or None, detail=notes.text())


def entry(target: Target, status: str, *, http_status: Optional[int] = None, count: int = 0,
          notes: Optional[Notes] = None, tenant_used: Optional[str] = None) -> CoverageEntry:
    return CoverageEntry(target.company, target.ats, status, http_status=http_status, count=count,
                         tenant_used=tenant_used, detail=(notes.text() if notes else ""))


def parse_json(res) -> tuple[Any, Optional[str]]:
    """``(data, None)`` or ``(None, reason)``; never raises."""
    try:
        return json.loads(res.text), None
    except (ValueError, TypeError) as exc:
        return None, f"malformed JSON ({type(exc).__name__})"


def host_of(url: str) -> str:
    return urlsplit(url or "").netloc.lower()


# --------------------------------------------------------------------------- #
# Text / URL helpers
# --------------------------------------------------------------------------- #

_DROP_BLOCKS = re.compile(r"(?is)<(script|style)\b.*?</\1\s*>")
_BR = re.compile(r"(?i)<br\s*/?>")
_BLOCK_END = re.compile(r"(?i)</(p|div|li|h[1-6]|tr|ul|ol|section|table)\s*>")
_LI_START = re.compile(r"(?i)<li\b[^>]*>")
_TAG = re.compile(r"<[^>]+>")


def html_to_text(value: Optional[str]) -> str:
    """Employer HTML (often entity-escaped, e.g. Greenhouse) -> readable text."""
    if not value:
        return ""
    text = str(value)
    if "&lt;" in text and "<" not in text:
        text = html.unescape(text)
    text = _DROP_BLOCKS.sub(" ", text)
    text = _BR.sub("\n", text)
    text = _BLOCK_END.sub("\n", text)
    text = _LI_START.sub("- ", text)
    text = _TAG.sub(" ", text)
    text = html.unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def canonical_url(url: Optional[str]) -> str:
    """Strip fragments and tracking parameters; keep identity parameters (gh_jid)."""
    if not url or not isinstance(url, str):
        return ""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def join_locations(*values: Any) -> str:
    seen: list[str] = []
    for value in values:
        if isinstance(value, str) and value.strip() and value.strip() not in seen:
            seen.append(value.strip())
    return "; ".join(seen)


def looks_remote(*texts: Any) -> Optional[bool]:
    blob = " ".join(t for t in texts if isinstance(t, str)).lower()
    return True if "remote" in blob else None


# --------------------------------------------------------------------------- #
# Compensation
# --------------------------------------------------------------------------- #


def annualize(amount: Any, interval: Optional[str] = None) -> Optional[int]:
    """Convert an advertised amount to an annual whole-unit figure.

    ``interval`` is free text ("1 YEAR", "per-hour-wage", "annual" ...).
    Unknown/absent interval: values that already look annual (>= 1000) pass
    through, tiny ones are rejected (they are hourly rates, not salaries).
    """
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    text = (interval or "").lower()
    if "hour" in text:
        value *= HOURS_PER_YEAR
    elif "month" in text:
        value *= 12
    elif "week" in text:
        value *= 52
    elif "day" in text:
        return None
    elif value < 1000:
        return None
    return int(round(value))


def comp_range(lo: Any, hi: Any, interval: Optional[str] = None) -> Optional[tuple[int, int]]:
    a, b = annualize(lo, interval), annualize(hi if hi is not None else lo, interval)
    if a is None or b is None:
        return None
    if a > b:
        a, b = b, a
    return a, b


def text_comp(text: str) -> Optional[tuple[int, int]]:
    """Fallback: a USD range quoted in the JD text (see ``scrapers.utils``)."""
    if not text:
        return None
    try:
        from scrapers.utils import parse_salary  # backend/scrapers, imported lazily
    except ImportError:  # pragma: no cover - backend not on sys.path
        return None
    lo, hi = parse_salary(text)
    return (lo, hi) if lo else None


def apply_comp(extra: dict, structured: Optional[tuple[int, int]], currency: Optional[str], description: str):
    """``(comp_min, comp_max)`` preferring the structured range; sets
    ``extra['comp_source']`` / ``extra['comp_currency']`` accordingly."""
    if structured:
        extra["comp_source"] = "structured"
        if currency:
            extra["comp_currency"] = str(currency).upper()
        return structured
    fallback = text_comp(description)
    if fallback:
        extra["comp_source"] = "text"
        extra["comp_currency"] = "USD"
        return fallback
    return None, None
