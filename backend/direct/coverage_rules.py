"""Coverage rules for PRD #160: partial listings, suspicious emptiness, verification
results, compliance drift and the ToS review clock.

Everything here is pure (no network, no database writes, no clock of its own):
callers inject ``now`` / ``today`` so tests are deterministic.  The pipeline and the
scheduler call into this module through one-line hooks; the verification command
(``commands/verify_targets.py``) and the collectors never import the scheduler.

Rule index
----------
* ``refine_status``      an ``error`` that still returned roles is ``partial``
* ``suspicious_empty``   N consecutive ``empty`` runs after a non-zero count -> alarm
* verification file      ``targets/verified.json`` (see the section further down)
* compliance             robots.txt hash drift and the 180-day ToS review clock
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import quote, urlencode, urlsplit

from direct.models import COVERAGE_OK_STATUSES, COVERAGE_STATUSES, CoverageEntry, Target

# --------------------------------------------------------------------------- #
# Slice 1: partial status
# --------------------------------------------------------------------------- #


def refine_status(entry: CoverageEntry, roles_found: int) -> CoverageEntry:
    """Reclassify a truncated listing as ``partial`` (in place).

    The ATS collectors report a pagination / role cap hit or a mid-way failure as
    coverage ``error`` while still returning the roles they did read (a collector
    never returns ``ok`` for an incomplete window).  Such an entry is not a failed
    fetch: roles were read, the list is just incomplete.  ``partial`` says so, and
    because only ``ok`` closes roles (``store.reconcile_closed``) a partial listing
    can never close anything.  Statuses with their own meaning (``rate_limited``,
    ``blocked``, ``tenant_migrated`` ...) are left alone, and an ``error`` that
    returned no roles stays ``error``.
    """
    if entry.status == "error" and roles_found > 0:
        entry.status = "partial"
    return entry


# --------------------------------------------------------------------------- #
# Slice 1: the empty-board rule
# --------------------------------------------------------------------------- #

DEFAULT_EMPTY_RUNS = 3
_INFORMATIVE = ("ok", "empty", "partial")


def _target_entry(run: Mapping, company: str) -> Optional[Mapping]:
    for t in (run.get("coverage") or {}).get("targets", []):
        if t.get("company") == company:
            return t
    return None


def suspicious_empty(runs: Sequence[Mapping], *, min_runs: int = DEFAULT_EMPTY_RUNS) -> list[dict]:
    """Targets that returned ``empty`` for ``min_runs`` consecutive observations
    after having a non-zero count.

    ``runs`` is newest first (``store.latest_runs``).  Per target the runs are
    walked newest to oldest:

    * runs that did not visit the target (fast sweeps) and runs whose status says
      nothing about the board's contents (``error``, ``rate_limited`` ...) are
      skipped, they neither extend nor break the streak;
    * ``empty`` extends the streak;
    * the first ``ok`` / ``partial`` entry ends it; the streak counts only when
      that entry had roles (``count > 0``).  With no such entry in the window
      the ``previous_count`` the oldest empty entry recorded is the baseline.

    A board that never had roles is legitimately empty and never alarms.  The rule
    only raises an alarm: roles stay open until a human decides (``empty`` never
    closes roles in the pipeline).  Returns plain dicts (kind
    ``suspicious_empty``) sorted by company; the scheduler turns them into alarms.
    """
    if min_runs < 1:
        raise ValueError("min_runs must be >= 1")
    latest = runs[0] if runs else None
    if latest is None:
        return []
    out: list[dict] = []
    for t in (latest.get("coverage") or {}).get("targets", []):
        company = t.get("company")
        if t.get("status") != "empty" or not isinstance(company, str):
            continue
        streak = 0
        baseline: Optional[int] = None
        oldest_empty: Optional[Mapping] = None
        for run in runs:
            e = _target_entry(run, company)
            if e is None or e.get("status") not in _INFORMATIVE:
                continue
            if e["status"] == "empty":
                streak += 1
                oldest_empty = e
                continue
            baseline = int(e.get("count") or 0)
            break
        if baseline is None and oldest_empty is not None:
            prev = oldest_empty.get("previous_count")
            baseline = int(prev) if isinstance(prev, int) and not isinstance(prev, bool) else None
        if streak >= min_runs and baseline and baseline > 0:
            out.append({
                "kind": "suspicious_empty", "company": company, "ats": t.get("ats"),
                "empty_runs": streak, "last_nonzero_count": baseline,
            })
    return sorted(out, key=lambda f: f["company"])


# --------------------------------------------------------------------------- #
# Slice 2: verification probes and the verified.json file
# --------------------------------------------------------------------------- #

VERIFIED_SCHEMA_VERSION = 1
STALE_AFTER_DAYS = 30
TOS_STALE_AFTER_DAYS = 180
VERIFIED_PATH_ENV = "DIRECT_VERIFIED_PATH"
VERIFIED_PATH = Path(__file__).resolve().parent / "targets" / "verified.json"

#: Statuses a verification result can carry: the coverage vocabulary plus ``skipped``.
VERIFY_STATUSES = tuple(sorted(COVERAGE_STATUSES | {"skipped"}))
SKIP_REASONS = ("disabled", "restricted", "no_probe", "host_rate_limited")
#: ATS names the verification pass never sends a request for (no collector, or a
#: portal whose decision record forbids / lacks an automated read).
NO_PROBE_ATS = frozenset({"playwright", "portal_unsupported", "oracle_hcm"})
#: Statuses worth re-checking even while fresh (they say nothing durable).
TRANSIENT_STATUSES = frozenset({"rate_limited", "blocked", "timeout", "error", "skipped"})

_DATE_RE = r"^\d{4}-\d{2}-\d{2}$"


@dataclass
class Probe:
    """One cheap request that answers "does this target still work, and how big is it"."""

    method: str
    url: str
    label: str
    params: Optional[dict] = None
    json: Optional[dict] = None
    headers: Optional[dict] = None

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc.lower()

    @property
    def path(self) -> str:
        return urlsplit(self.url).path or "/"


@dataclass
class ProbeOutcome:
    status: str
    http_status: Optional[int] = None
    count: Optional[int] = None
    detail: str = ""


def _param(target: Target, key: str) -> Optional[str]:
    v = (target.params or {}).get(key)
    return v.strip() if isinstance(v, str) and v.strip() else None


def build_probe(target: Target) -> Optional[Probe]:
    """The single request that checks ``target`` (None for ATS types without a probe).

    The URLs are the ones the collectors use, minus pagination and bodies: a count
    comes from the listing itself or from the API's own total.
    """
    ats, slug = target.ats, _param(target, "slug")
    if ats == "greenhouse" and slug:
        return Probe("GET", f"https://boards-api.greenhouse.io/v1/boards/{quote(slug, safe='')}/jobs", "greenhouse.jobs")
    if ats == "lever" and slug:
        base = "https://api.eu.lever.co" if str(target.params.get("region", "")).lower() == "eu" else "https://api.lever.co"
        return Probe("GET", f"{base}/v0/postings/{quote(slug, safe='')}", "lever.postings",
                     params={"mode": "json", "limit": 100})
    if ats == "ashby" and slug:
        return Probe("GET", f"https://api.ashbyhq.com/posting-api/job-board/{quote(slug, safe='')}", "ashby.board")
    if ats == "smartrecruiters" and slug:
        return Probe("GET", f"https://api.smartrecruiters.com/v1/companies/{quote(slug, safe='')}/postings",
                     "smartrecruiters.postings", params={"limit": 1})
    if ats == "bamboohr" and slug and re.fullmatch(r"[A-Za-z0-9-]+", slug):
        return Probe("GET", f"https://{slug.lower()}.bamboohr.com/careers/list", "bamboohr.list",
                     headers={"Accept": "application/json"})
    if ats == "workday":
        host, board = _param(target, "host"), _param(target, "wd_board")
        if host and slug and board:
            return Probe("POST", f"https://{host.lower()}/wday/cxs/{quote(slug, safe='')}/{quote(board, safe='')}/jobs",
                         "workday.cxs", json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
    if ats == "eightfold":
        host, domain = _param(target, "host"), _param(target, "domain")
        if host and domain:
            if _param(target, "api") == "pcsx":
                return Probe("GET", f"https://{host.lower()}/api/pcsx/search", "eightfold.pcsx",
                             params={"domain": domain, "query": "data engineer", "start": 0})
            return Probe("GET", f"https://{host.lower()}/api/apply/v2/jobs", "eightfold.apply_v2",
                         params={"domain": domain, "query": "data engineer", "start": 0, "num": 1})
    if ats == "sitemap_jsonld":
        url = _param(target, "sitemap_url")
        if url and urlsplit(url).scheme == "https":
            return Probe("GET", url, "sitemap.xml")
    return None


def collected_paths(target: Target) -> tuple[Optional[str], list[str]]:
    """``(host, [path, ...])`` the target's collector reads (robots rules are matched on these)."""
    probe = build_probe(target)
    if probe is None:
        return None, []
    paths = [probe.path]
    if target.ats == "sitemap_jsonld":
        inc = (target.params or {}).get("url_include")
        # posting pages are read too; their path prefix is the first include pattern when it is literal
        if isinstance(inc, list) and inc and isinstance(inc[0], str) and re.fullmatch(r"[/\w.-]+", inc[0]):
            paths.append(inc[0])
    return probe.host, paths


def _json(res) -> tuple[Any, Optional[str]]:
    try:
        return json.loads(res.text), None
    except (ValueError, TypeError):
        return None, "malformed JSON"


def _failure(res) -> ProbeOutcome:
    if getattr(res, "robots_disallowed", False):
        status = "robots_disallowed"
    elif getattr(res, "rate_limited", False) or res.status == 429:
        status = "rate_limited"
    elif getattr(res, "blocked", False):
        status = "blocked"
    elif res.status in (404, 410):
        status = "not_found"
    elif getattr(res, "timed_out", False):
        status = "timeout"
    else:
        status = "error"
    detail = (res.error or (f"HTTP {res.status}" if res.status else "no response"))[:160]
    return ProbeOutcome(status, res.status or None, None, detail)


def _counted(status_ok_count: int, res, detail: str = "") -> ProbeOutcome:
    return ProbeOutcome("ok" if status_ok_count > 0 else "empty", res.status or None, status_ok_count, detail)


def interpret_probe(target: Target, probe: Probe, res) -> ProbeOutcome:
    """Map an ``HttpResult`` to a verification outcome.  Never raises."""
    if not res.ok:
        out = _failure(res)
        if probe.label == "workday.cxs" and res.status in (404, 422):
            out.detail = f"HTTP {res.status}: tenant instance or board name may have moved"
        return out
    label = probe.label
    if label == "sitemap.xml":
        try:
            from direct.collectors.portal_sitemap import parse_sitemap

            kind, entries = parse_sitemap(res.text)
        except ValueError as exc:
            return ProbeOutcome("error", res.status, None, f"malformed sitemap: {exc}")
        includes = [i for i in ((target.params or {}).get("url_include") or []) if isinstance(i, str)]
        if kind == "sitemapindex":
            return _counted(len(entries), res, "sitemap index (sub-sitemaps counted)")
        hit = [loc for loc, _ in entries if not includes or any(i in loc for i in includes)]
        return _counted(len(hit), res)
    data, err = _json(res)
    if err:
        if label == "bamboohr.list":
            return ProbeOutcome("not_found", res.status, None, "answered a non-JSON page (retired or moved board)")
        return ProbeOutcome("error", res.status, None, err)
    if label == "bamboohr.list":
        if urlsplit(res.url or probe.url).netloc.lower() != probe.host:
            return ProbeOutcome("not_found", res.status, None, f"redirected to {urlsplit(res.url).netloc}")
        items = data.get("result") if isinstance(data, dict) else None
        return _counted(len(items), res) if isinstance(items, list) else ProbeOutcome("error", res.status, None, "unexpected shape")
    if label in ("greenhouse.jobs", "ashby.board"):
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            return ProbeOutcome("error", res.status, None, "unexpected shape (no jobs list)")
        return _counted(len(jobs), res)
    if label == "lever.postings":
        if not isinstance(data, list):
            return ProbeOutcome("error", res.status, None, "unexpected shape (not a list)")
        return _counted(len(data), res, "count capped at 100" if len(data) >= 100 else "")
    if label == "smartrecruiters.postings":
        total = data.get("totalFound") if isinstance(data, dict) else None
        if not isinstance(total, int) or isinstance(total, bool):
            return ProbeOutcome("error", res.status, None, "unexpected shape (no totalFound)")
        return _counted(total, res)
    if label == "workday.cxs":
        total = data.get("total") if isinstance(data, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("jobPostings"), list):
            return ProbeOutcome("error", res.status, None, "unexpected shape (no jobPostings)")
        return _counted(total if isinstance(total, int) and not isinstance(total, bool) else len(data["jobPostings"]), res)
    if label in ("eightfold.pcsx", "eightfold.apply_v2"):
        body = data.get("data") if label == "eightfold.pcsx" and isinstance(data, dict) else data
        if not isinstance(body, dict) or not isinstance(body.get("positions"), list):
            return ProbeOutcome("error", res.status, None, "unexpected shape (no positions)")
        count = body.get("count")
        return _counted(count if isinstance(count, int) and not isinstance(count, bool) else len(body["positions"]), res)
    return ProbeOutcome("error", res.status, None, f"no interpreter for probe {label}")


# --------------------------------------------------------------------------- #
# verified.json: schema, load / dump, staleness
# --------------------------------------------------------------------------- #

_DATE = {"type": "string", "pattern": _DATE_RE}
_NULLABLE_DATE = {"type": ["string", "null"], "pattern": _DATE_RE}

VERIFIED_SCHEMA: dict = {
    "type": "object",
    "required": ["schema_version", "generated_on", "hosts", "targets"],
    "additionalProperties": True,   # leading-underscore keys such as _comment
    "properties": {
        "schema_version": {"type": "integer", "enum": [VERIFIED_SCHEMA_VERSION]},
        "generated_on": _DATE,
        "hosts": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "required": ["robots_status", "checked_on"],
                "additionalProperties": False,
                "properties": {
                    "robots_status": {"type": "string", "enum": ["fetched", "absent", "unreachable"]},
                    "robots_sha256": {"type": ["string", "null"], "pattern": r"^[0-9a-f]{64}$"},
                    "decided_on": _NULLABLE_DATE,
                    "checked_on": _DATE,
                    "changed_on": _NULLABLE_DATE,
                    "disallowed_paths": {"type": "array", "items": {"type": "string"}},
                    "drift": {
                        "type": ["object", "null"],
                        "additionalProperties": False,
                        "required": ["detected_on", "disallowed_paths", "companies"],
                        "properties": {
                            "detected_on": _DATE,
                            "disallowed_paths": {"type": "array", "items": {"type": "string"}},
                            "companies": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
            },
        },
        "targets": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["company"],
                "additionalProperties": False,
                "properties": {
                    "company": {"type": "string", "minLength": 1},
                    "_verified": {
                        "type": "object",
                        "required": ["status", "checked_on", "requests"],
                        "additionalProperties": False,
                        "properties": {
                            "status": {"type": "string", "enum": list(VERIFY_STATUSES)},
                            "checked_on": _DATE,
                            "http_status": {"type": ["integer", "null"]},
                            "count": {"type": ["integer", "null"], "minimum": 0},
                            "requests": {"type": "integer", "minimum": 0},
                            "probe": {"type": ["string", "null"]},
                            "skip_reason": {"type": ["string", "null"], "enum": [*SKIP_REASONS, None]},
                            "detail": {"type": "string"},
                        },
                    },
                    "_compliance": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "tos_reviewed_on": _NULLABLE_DATE,
                            "tos_basis": {"type": "string"},
                        },
                    },
                },
            },
        },
    },
}


def _type_ok(value: Any, expected: Any) -> bool:
    names = expected if isinstance(expected, list) else [expected]
    for name in names:
        if name == "null" and value is None:
            return True
        if name == "string" and isinstance(value, str):
            return True
        if name == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if name == "boolean" and isinstance(value, bool):
            return True
        if name == "array" and isinstance(value, list):
            return True
        if name == "object" and isinstance(value, dict):
            return True
    return False


def _check(value: Any, schema: Mapping, path: str, errors: list[str]) -> None:
    if "type" in schema and not _type_ok(value, schema["type"]):
        errors.append(f"{path}: expected {schema['type']}, got {type(value).__name__}")
        return
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: {value!r} does not match {schema['pattern']}")
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']}")
    if isinstance(value, int) and not isinstance(value, bool) and "minimum" in schema and value < schema["minimum"]:
        errors.append(f"{path}: {value} is below {schema['minimum']}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required key {key!r}")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                _check(item, props[key], f"{path}.{key}", errors)
            elif isinstance(extra, Mapping):
                _check(item, extra, f"{path}.{key}", errors)
            elif extra is False and not str(key).startswith("_comment"):
                errors.append(f"{path}: unexpected key {key!r}")
    if isinstance(value, list) and isinstance(schema.get("items"), Mapping):
        for i, item in enumerate(value):
            _check(item, schema["items"], f"{path}[{i}]", errors)


def validate_verified(doc: Any) -> list[str]:
    """Schema errors of a verified.json document (empty list = valid)."""
    errors: list[str] = []
    _check(doc, VERIFIED_SCHEMA, "$", errors)
    if isinstance(doc, dict) and isinstance(doc.get("targets"), list):
        seen: set = set()
        for i, t in enumerate(doc["targets"]):
            name = t.get("company") if isinstance(t, dict) else None
            if name in seen:
                errors.append(f"$.targets[{i}]: duplicate company {name!r}")
            seen.add(name)
    return errors


def empty_verified(today: date) -> dict:
    return {"schema_version": VERIFIED_SCHEMA_VERSION, "generated_on": today.isoformat(), "hosts": {}, "targets": []}


def verified_path(path: Any = None) -> Path:
    import os

    if path:
        return Path(path)
    env = os.environ.get(VERIFIED_PATH_ENV)
    return Path(env) if env else VERIFIED_PATH


def load_verified(path: Any = None) -> Optional[dict]:
    """The verified document, or None when the file is missing or unreadable.

    Invalid documents are not trusted: the reader never raises (a sweep must not
    fail because a tracked data file is damaged); use :func:`validate_verified` to see why.
    """
    try:
        doc = json.loads(verified_path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and not validate_verified(doc) else None


def dump_verified(doc: Mapping) -> str:
    """Deterministic text for the tracked file (sorted keys, targets by company)."""
    out = dict(doc)
    out["targets"] = sorted(doc.get("targets", []), key=lambda t: t["company"].casefold())
    out["hosts"] = {k: doc["hosts"][k] for k in sorted(doc.get("hosts", {}))}
    return json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def entry_for(doc: dict, company: str, *, create: bool = False) -> Optional[dict]:
    for t in doc.get("targets", []):
        if t.get("company") == company:
            return t
    if create:
        t = {"company": company}
        doc.setdefault("targets", []).append(t)
        return t
    return None


def parse_date(value: Any) -> Optional[date]:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def age_days(checked_on: Any, today: date) -> Optional[int]:
    d = parse_date(checked_on)
    return None if d is None else (today - d).days


def is_stale(result: Optional[Mapping], today: date, days: int = STALE_AFTER_DAYS) -> bool:
    """A verification result older than ``days`` (or missing / undated) is stale.

    ``skipped`` results made by design (disabled, restricted, no probe) never go stale:
    there is nothing to re-check until the target changes.
    """
    if not result:
        return True
    if result.get("status") == "skipped" and result.get("skip_reason") in ("disabled", "restricted", "no_probe"):
        return False
    age = age_days(result.get("checked_on"), today)
    return age is None or age > days


def needs_check(result: Optional[Mapping], today: date) -> bool:
    """Is a re-check due: never checked, stale, or last time said nothing durable."""
    if not result:
        return True
    if result.get("status") in TRANSIENT_STATUSES and not (
            result.get("status") == "skipped" and result.get("skip_reason") in ("disabled", "restricted", "no_probe")):
        return True
    return is_stale(result, today)


def plan_order(targets: Iterable[Target]) -> list[Target]:
    """Verification order: non-Workday first (Workday answers 429 from shared IPs),
    then by tier (dream companies first), then name."""
    return sorted(targets, key=lambda t: (t.ats == "workday", t.tier, t.company.casefold()))
