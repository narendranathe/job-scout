"""Helpers shared by the stream-02 portal collectors (no registration here).

Pure functions plus a tiny on-disk detail cache; every network call is made by
the collectors through the ``PoliteClient`` they are handed.  Nothing in this
module sends headers, keeps cookies or tries to look like a browser (R2/R3).

Conventions used by every portal collector
------------------------------------------
* Coverage ``detail`` is a ``"; "``-joined list of ``key=value`` notes built
  with :class:`Notes` (``pages=3; roles=240; cap_hit=...``).
* A result that is known to be a partial window (pagination / detail cap hit,
  a page failed half way) never reports ``ok``: the pipeline only closes roles
  that are absent from an ``ok`` result, so a partial window must not be ``ok``.
* ``posted_at`` is only ever a date the employer published; otherwise None.
* Compensation is only filled when the posting itself states it; a value that
  was parsed out of the JD text is marked ``extra["comp_source"] = "text"``.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Optional

from direct.models import CoverageEntry, Target

#: Role-title searches run against portals whose API needs a search term.
#: Lane terms only (the non-sensitive lane described in the task), never
#: candidate facts.
LANE_QUERIES = (
    "data engineer",
    "analytics engineer",
    "machine learning engineer",
    "ai engineer",
    "forward deployed engineer",
    "data platform engineer",
)

#: Words that mark a role as possibly in the lane when only a URL slug is known.
LANE_SLUG_KEYWORDS = (
    "data", "engineer", "engineering", "machine-learning", "ml", "ai", "analytics",
    "platform", "scientist", "software", "developer", "architect", "forward-deployed",
)

HOURS_PER_YEAR = 2080
_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")


# --------------------------------------------------------------------------- #
# Notes / coverage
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


def failure_status(res) -> str:
    """Coverage status for a non-ok ``HttpResult``.

    A 429 is always ``rate_limited`` (some hosts answer 429 together with a
    challenge page that the client classifies as ``blocked``); either way the
    collector backs off and never retries or switches endpoint.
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


def entry(target: Target, status: str, *, http_status: Optional[int] = None, count: int = 0,
          notes: Optional[Notes] = None, tenant_used: Optional[str] = None) -> CoverageEntry:
    return CoverageEntry(target.company, target.ats, status, http_status=http_status or None, count=count,
                         tenant_used=tenant_used, detail=(notes.text() if notes else ""))


def fail_notes(res, notes: Optional[Notes] = None) -> Notes:
    notes = notes or Notes()
    if res.error:
        notes.add("error", res.error)
    elif res.status:
        notes.add("http", res.status)
    return notes


# --------------------------------------------------------------------------- #
# Target parameters
# --------------------------------------------------------------------------- #


def param_int(target: Target, key: str, default: int, *, minimum: int = 0, maximum: int = 100000) -> int:
    value = (target.params or {}).get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(minimum, min(maximum, value))


def param_str(target: Target, key: str, default: Optional[str] = None) -> Optional[str]:
    value = (target.params or {}).get(key, default)
    return value.strip() if isinstance(value, str) and value.strip() else default


def param_list(target: Target, key: str, default: tuple = ()) -> list[str]:
    value = (target.params or {}).get(key)
    if isinstance(value, (list, tuple)):
        out = [str(v).strip() for v in value if isinstance(v, str) and v.strip()]
        if out:
            return out
    return list(default)


def valid_host(host: Optional[str]) -> bool:
    """Bare hostname only (no scheme, path, port or credentials)."""
    return bool(host) and bool(_HOST_RE.match(host)) and ".." not in host


# --------------------------------------------------------------------------- #
# Text helpers
# --------------------------------------------------------------------------- #

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def html_to_text(value: Optional[str]) -> str:
    text = html.unescape(html.unescape(value or ""))
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>|</h\d>", "\n", text)
    text = _TAG_RE.sub(" ", text).replace("\xa0", " ")
    lines = [_WS_RE.sub(" ", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def parse_json(res) -> tuple[Any, Optional[str]]:
    """``(data, None)`` or ``(None, reason)``; never raises."""
    try:
        return json.loads(res.text), None
    except (ValueError, TypeError):
        return None, "malformed JSON"


_MONEY = r"\$\s?(\d{1,3}(?:,\d{3})+|\d{5,7})(?:\.\d+)?"
_RANGE_RE = re.compile(_MONEY + r"\s*(?:-|\u2013|\u2014|to|and)\s*" + r"(?:USD\s*)?" + _MONEY, re.I)


def parse_comp_text(text: str) -> Optional[tuple[int, int]]:
    """Annual ``(min, max)`` from a ``$132,500 - $250,000`` style range in JD text.

    Deliberately conservative: two dollar amounts of at least 20,000 and at most
    2,000,000, min <= max, and the words ``hour`` / ``hourly`` must not sit in
    the 40 characters after the range.  Returns None when nothing matches, so a
    comp floor is never applied to a guess.
    """
    plain = html_to_text(text)
    for m in _RANGE_RE.finditer(plain):
        lo = int(m.group(1).replace(",", ""))
        hi = int(m.group(2).replace(",", ""))
        tail = plain[m.end(): m.end() + 40].lower()
        if "hour" in tail or "/hr" in tail:
            continue
        if 20_000 <= lo <= hi <= 2_000_000:
            return lo, hi
    return None


def annualize(amount: Any, unit: Optional[str]) -> Optional[int]:
    """Whole annual currency units from a structured amount + unit text."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    unit = (unit or "").strip().upper()
    if unit in ("YEAR", "ANNUAL", "YEARLY"):
        return int(round(value))
    if unit == "MONTH":
        return int(round(value * 12))
    if unit == "HOUR":
        return int(round(value * HOURS_PER_YEAR))
    return None


# --------------------------------------------------------------------------- #
# Detail cache (one JSON file per posting, keyed by a content marker)
# --------------------------------------------------------------------------- #


class DetailCache:
    """``<client.cache_dir>/portal_detail/<sha256>.json``; failures are silent.

    A role whose cached detail exists costs no request, so a 4x/day sweep only
    pays for postings that are new or changed (the key includes an
    ``updated`` marker such as the posting's own update timestamp).
    """

    def __init__(self, client, subdir: str = "portal_detail") -> None:
        base = getattr(client, "cache_dir", None)
        self.dir: Optional[Path] = Path(base) / subdir if base else None

    @staticmethod
    def key(*parts: Any) -> str:
        return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()

    def get(self, key: str) -> Optional[dict]:
        if self.dir is None:
            return None
        try:
            data = json.loads((self.dir / f"{key}.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def put(self, key: str, payload: dict) -> None:
        if self.dir is None:
            return
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.dir), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            os.replace(tmp, self.dir / f"{key}.json")
        except OSError:
            pass
