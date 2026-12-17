"""Core dataclasses and vocabularies shared by every stream.

Nothing here touches the network, the database, or optional dependencies.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
import sys
from array import array
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

# --------------------------------------------------------------------------- #
# Vocabularies (single source of truth; the SQLite CHECK constraints use them)
# --------------------------------------------------------------------------- #

VERDICTS = frozenset({"PASS", "MAYBE", "LOW", "KNOCKOUT", "UNSCORED"})
STATUSES = frozenset(
    {"new", "digested", "claimed", "awaiting_approval", "applied", "skipped", "closed"}
)
COVERAGE_STATUSES = frozenset(
    {
        "ok",
        "empty",
        "partial",
        "not_found",
        "blocked",
        "rate_limited",
        "robots_disallowed",
        "restricted",
        "unsupported",
        "tenant_migrated",
        "timeout",
        "error",
    }
)

#: ``partial`` (PRD #160): a truncated listing (cap hit / mid-way failure) that still returned
#: roles.  It is a failure for alarms and NEVER closes roles (only ``ok`` does).
#: Coverage statuses that mean "the collector did its job".
COVERAGE_OK_STATUSES = frozenset({"ok", "empty"})
#: Statuses that are expected/neutral (policy), not failures worth an alarm.
COVERAGE_NEUTRAL_STATUSES = frozenset({"restricted", "unsupported"})

# --------------------------------------------------------------------------- #
# Time helpers
# --------------------------------------------------------------------------- #


def iso_utc(value: Any) -> Optional[str]:
    """Normalize a datetime / epoch / ISO-ish string to ``YYYY-MM-DDTHH:MM:SSZ``.

    Returns None for None / empty / unparseable input (never raises), so
    collectors can pass whatever an API gives them for ``posted_at``.
    Epoch values above 1e11 are treated as milliseconds.  Naive datetimes and
    date-only strings are assumed to be UTC.
    """
    if value is None or value == "":
        return None
    dt: Optional[datetime] = None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, bool):
        return None
    elif isinstance(value, (int, float)):
        secs = float(value)
        if secs > 1e11:
            secs /= 1000.0
        try:
            dt = datetime.fromtimestamp(secs, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z") or text.endswith("z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- #
# Content hash
# --------------------------------------------------------------------------- #

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _normalize_text(value: Optional[str]) -> str:
    text = value or ""
    # Unescape twice: employer APIs often double-escape (&amp;lt;p&amp;gt;).
    text = html.unescape(html.unescape(text))
    text = _TAG_RE.sub(" ", text)
    text = text.replace("\xa0", " ")
    return _WS_RE.sub(" ", text).strip().casefold()


def compute_content_hash(title: str, location: str, description: str) -> str:
    """sha256 over title/location/description after normalization.

    Normalization: HTML entities unescaped, tags stripped, whitespace
    collapsed, case folded.  The same posting rendered as HTML or as plain text
    therefore hashes identically.
    """
    payload = "\x1f".join(_normalize_text(p) for p in (title, location, description))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Dataclasses
# --------------------------------------------------------------------------- #


@dataclass
class Target:
    """One employer to collect from.

    ``params`` is ATS specific: ``slug`` (most ATSs), ``wd_instance`` /
    ``wd_board`` / ``host`` (Workday), ... ``access`` records policy:

    * ``robots``  free text note on robots.txt review ("unknown" by default)
    * ``tos``     "unreviewed" | "allowed" | "restricted" | "disallowed"
    * ``enabled`` False => never contacted
    * ``note``    free text

    The pipeline refuses to run (coverage status ``restricted``) a target that
    is disabled or whose ``tos`` is "restricted"/"disallowed".
    """

    company: str
    ats: str
    tier: int = 3
    params: dict = field(default_factory=dict)
    access: dict = field(default_factory=dict)
    careers_url: Optional[str] = None

    def __post_init__(self) -> None:
        defaults = {"robots": "unknown", "tos": "unreviewed", "enabled": True, "note": ""}
        merged = dict(defaults)
        merged.update(self.access or {})
        self.access = merged

    @property
    def enabled(self) -> bool:
        return bool(self.access.get("enabled", True))

    @property
    def restricted(self) -> bool:
        return str(self.access.get("tos", "")).lower() in {"restricted", "disallowed"}

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Target":
        return cls(
            company=data["company"],
            ats=data["ats"],
            tier=int(data.get("tier", 3)),
            params=dict(data.get("params") or {}),
            access=dict(data.get("access") or {}),
            careers_url=data.get("careers_url"),
        )


@dataclass
class NormalizedRole:
    """A job posting normalized across ATSs.  ``url`` is the primary key.

    ``posted_at`` is ISO-8601 (use :func:`iso_utc`) or None when the employer
    does not publish it.  ``comp_min`` / ``comp_max`` are annual amounts in
    whole currency units, only when the employer discloses compensation
    (currency goes in ``extra["comp_currency"]``).  ``remote`` is None when
    unknown.  ``content_hash`` is computed automatically when left empty.
    """

    url: str
    company: str
    title: str
    location: str = ""
    ats: str = ""
    posted_at: Optional[str] = None
    description: str = ""
    comp_min: Optional[int] = None
    comp_max: Optional[int] = None
    external_id: Optional[str] = None
    remote: Optional[bool] = None
    content_hash: str = ""
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.posted_at is not None:
            self.posted_at = iso_utc(self.posted_at)
        if not self.content_hash:
            self.refresh_hash()

    def refresh_hash(self) -> str:
        self.content_hash = compute_content_hash(self.title, self.location, self.description)
        return self.content_hash

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CoverageEntry:
    """Per-target outcome of a sweep (one row of the coverage report)."""

    company: str
    ats: str
    status: str
    http_status: Optional[int] = None
    count: int = 0
    previous_count: Optional[int] = None
    tenant_used: Optional[str] = None
    detail: str = ""
    duration_ms: int = 0
    requests: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PipelineRole:
    """A role as seen by stages during one sweep.

    Wraps the collector's :class:`NormalizedRole` plus the mutable scoring
    state.  Stages may set ``verdict`` / ``score`` / ``status`` / ``reasons`` /
    ``embedding`` / ``flags`` and (detail_fetch) ``role.description`` etc.
    Every run starts each role at ``UNSCORED``; a role still ``UNSCORED`` after
    all stages keeps the verdict stored from earlier runs.
    """

    role: NormalizedRole
    verdict: str = "UNSCORED"
    score: Optional[float] = None
    reasons: list = field(default_factory=list)
    status: Optional[str] = None  # None => leave the stored status unchanged
    embedding: Optional[bytes] = None
    embedding_model: Optional[str] = None
    flags: dict = field(default_factory=dict)
    is_new: bool = False
    prior: Optional[dict] = None  # stored row before this run (None when new)
    content_changed: bool = False

    @property
    def url(self) -> str:
        return self.role.url

    @property
    def company(self) -> str:
        return self.role.company

    @property
    def title(self) -> str:
        return self.role.title

    @property
    def location(self) -> str:
        return self.role.location

    @property
    def description(self) -> str:
        return self.role.description

    @property
    def knocked_out(self) -> bool:
        return self.verdict == "KNOCKOUT"

    def add_reason(self, stage: str, rule: str, detail: str = "", **extra: Any) -> dict:
        reason = {"stage": stage, "rule": rule, "detail": detail}
        reason.update(extra)
        self.reasons.append(reason)
        return reason

    def set_verdict(
        self,
        verdict: str,
        score: Optional[float] = None,
        *,
        stage: Optional[str] = None,
        rule: Optional[str] = None,
        detail: str = "",
    ) -> None:
        """Set verdict (validated) and optionally record the reason in one call."""
        if verdict not in VERDICTS:
            raise ValueError(f"unknown verdict {verdict!r}")
        self.verdict = verdict
        if score is not None:
            self.score = score
        if stage and rule:
            self.add_reason(stage, rule, detail)


def pack_embedding(vector) -> bytes:
    """The ONE on-disk layout of ``roles.embedding``: little-endian float32,
    L2-normalised (unit length), no header; dimension = ``len(blob) // 4``.
    An all-zero vector is stored as zeros.  Pure stdlib (no numpy needed)."""
    values = [float(v) for v in vector]
    norm = math.sqrt(sum(v * v for v in values))
    if norm > 0:
        values = [v / norm for v in values]
    arr = array("f", values)
    if sys.byteorder == "big":  # pragma: no cover
        arr.byteswap()
    return arr.tobytes()


def unpack_embedding(blob: bytes) -> list[float]:
    """Inverse of :func:`pack_embedding` (floats; cosine == dot product)."""
    if len(blob) % 4:
        raise ValueError(f"embedding blob length {len(blob)} is not a multiple of 4")
    arr = array("f")
    arr.frombytes(bytes(blob))
    if sys.byteorder == "big":  # pragma: no cover
        arr.byteswap()
    return list(arr)


def dumps_json(value: Any) -> str:
    """Deterministic compact JSON used for every JSON column."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
