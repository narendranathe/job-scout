"""Candidate profile + target registry loading.

PRIVACY (R5): candidate-specific facts live ONLY in the gitignored
``backend/direct/candidate.local.json`` (or the file named by
``$DIRECT_CANDIDATE_PATH``).  Tracked files carry placeholders.  Nothing here
logs or prints candidate values.

Targets are merged from ``backend/direct/targets/*.json`` with precedence
``seed < ats < portals < (other *.json, alphabetical) < local``.
"""

from __future__ import annotations

import json
import logging
import os
import typing
from dataclasses import MISSING, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional, Union

from direct.models import Target

log = logging.getLogger(__name__)

PACKAGE_DIR = Path(__file__).resolve().parent
CANDIDATE_ENV_VAR = "DIRECT_CANDIDATE_PATH"
#: Overrides where the local profile is read from (default ``backend/direct/candidate.local.json``).
#: A path that does not exist means "no local profile", so tests and CI can ask for the example.
LOCAL_CANDIDATE_ENV_VAR = "DIRECT_LOCAL_CANDIDATE_PATH"
LOCAL_CANDIDATE_PATH = PACKAGE_DIR / "candidate.local.json"
EXAMPLE_CANDIDATE_PATH = PACKAGE_DIR / "candidate.example.json"
TARGETS_DIR = PACKAGE_DIR / "targets"
TARGET_LAYER_ORDER = ("seed", "ats", "portals")  # then others alphabetically, then "local"

#: Ordered seniority levels used by ``seniority.min`` / ``seniority.max``.
LEVELS = ("intern", "junior", "mid", "senior", "staff", "principal", "distinguished")
EMBEDDERS = ("fastembed", "sentence-transformers", "ollama", "none")


class ConfigError(ValueError):
    """Invalid candidate or targets configuration (message says where/why).

    Messages for candidate files name the key path and the expected type or
    set only; they never echo the offending value (R5: they reach stdout and
    public CI logs).
    """


# --------------------------------------------------------------------------- #
# Candidate model
# --------------------------------------------------------------------------- #


@dataclass
class Seniority:
    min: str = "senior"
    max: str = "staff"
    junior_terms: list[str] = field(default_factory=list)
    manager_terms: list[str] = field(default_factory=list)


@dataclass
class Locations:
    allow_countries: list[str] = field(default_factory=list)
    allow_remote: bool = True
    relocate: bool = False
    reject_terms: list[str] = field(default_factory=list)


@dataclass
class WorkAuthorization:
    needs_sponsorship: bool = False
    refusal_phrases: list[str] = field(default_factory=list)
    clearance_terms: list[str] = field(default_factory=list)
    citizenship_terms: list[str] = field(default_factory=list)


@dataclass
class Comp:
    target: Optional[float] = None
    relaxed_floor: Optional[float] = None
    currency: str = "USD"
    knockout_when_disclosed_below_floor: bool = True


@dataclass
class Skills:
    claimed: list[str] = field(default_factory=list)
    in_progress: list[str] = field(default_factory=list)
    never_claim: list[str] = field(default_factory=list)
    #: skills the candidate does not have and cannot credibly claim (additive
    #: to the PRD list; needed to express hard-gap knockouts)
    hard_gaps: list[str] = field(default_factory=list)
    #: how many distinct hard-gap skills a JD must *require* before the
    #: knockout stage fires (interpretation is owned by the scoring stream)
    hard_gap_required_threshold: int = 1


@dataclass
class Thresholds:
    # ``pass`` is a Python keyword; JSON key "pass" maps to ``pass_``.
    pass_: float = 0.62
    lane_floor: float = 0.35


@dataclass
class Models:
    embedder: str = "fastembed"
    embedder_name: str = "BAAI/bge-small-en-v1.5"
    rerank_model: str = "qwen2.5:7b"
    ollama_host: str = "http://localhost:11434"


@dataclass
class Candidate:
    lane_titles: list[str]
    title_reject_terms: list[str] = field(default_factory=list)
    seniority: Seniority = field(default_factory=Seniority)
    locations: Locations = field(default_factory=Locations)
    work_authorization: WorkAuthorization = field(default_factory=WorkAuthorization)
    comp: Comp = field(default_factory=Comp)
    skills: Skills = field(default_factory=Skills)
    thresholds: Thresholds = field(default_factory=Thresholds)
    models: Models = field(default_factory=Models)
    profile_text_path: Optional[str] = None
    registry_path: Optional[str] = None
    notion_snapshot_path: Optional[str] = None
    # populated by the loader, not part of the file
    is_example: bool = False
    source: str = ""


_JSON_KEY_TO_ATTR = {"pass": "pass_"}
_SECTIONS = {
    "seniority": Seniority,
    "locations": Locations,
    "work_authorization": WorkAuthorization,
    "comp": Comp,
    "skills": Skills,
    "thresholds": Thresholds,
    "models": Models,
}
_LOADER_FIELDS = {"is_example", "source"}


def _type_name(tp: Any) -> str:
    return getattr(tp, "__name__", str(tp)).replace("typing.", "")


def _coerce(value: Any, tp: Any, path: str) -> Any:
    origin = typing.get_origin(tp)
    if origin is Union:
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if value is None:
            return None
        return _coerce(value, args[0], path)
    if origin is list:
        (inner,) = typing.get_args(tp)
        if not isinstance(value, list):
            raise ConfigError(f"{path}: expected a list of {_type_name(inner)}, got {type(value).__name__}")
        return [_coerce(v, inner, f"{path}[{i}]") for i, v in enumerate(value)]
    if tp is bool:
        if not isinstance(value, bool):
            raise ConfigError(f"{path}: expected true/false, got {type(value).__name__}")
        return value
    if tp is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{path}: expected an integer, got {type(value).__name__}")
        return value
    if tp is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{path}: expected a number, got {type(value).__name__}")
        return float(value)
    if tp is str:
        if not isinstance(value, str):
            raise ConfigError(f"{path}: expected a string, got {type(value).__name__}")
        return value
    raise ConfigError(f"{path}: unsupported type {tp!r}")  # pragma: no cover


def _build(cls: type, data: Any, path: str) -> Any:
    if not isinstance(data, dict):
        raise ConfigError(f"{path or 'candidate'}: expected an object, got {type(data).__name__}")
    hints = typing.get_type_hints(cls)
    known = {f.name: f for f in fields(cls) if f.name not in _LOADER_FIELDS}
    kwargs: dict[str, Any] = {}
    for raw_key, value in data.items():
        if raw_key.startswith("_"):
            continue  # "_comment" and friends
        attr = _JSON_KEY_TO_ATTR.get(raw_key, raw_key)
        if attr not in known:
            valid = sorted(k for k in (_reverse(a) for a in known))
            raise ConfigError(f"{path + '.' if path else ''}{raw_key}: unknown key (valid keys: {', '.join(valid)})")
        where = f"{path + '.' if path else ''}{raw_key}"
        if attr in _SECTIONS and cls is Candidate:
            kwargs[attr] = _build(_SECTIONS[attr], value, where)
        else:
            kwargs[attr] = _coerce(value, hints[attr], where)
    for name, f in known.items():
        if name not in kwargs and f.default is MISSING and f.default_factory is MISSING:  # type: ignore[misc]
            raise ConfigError(f"{path + '.' if path else ''}{_reverse(name)}: required key is missing")
    return cls(**kwargs)


def _reverse(attr: str) -> str:
    for k, v in _JSON_KEY_TO_ATTR.items():
        if v == attr:
            return k
    return attr


def _validate(c: Candidate) -> None:
    if not c.lane_titles:
        raise ConfigError("lane_titles: must list at least one lane title")
    for label, value in (("seniority.min", c.seniority.min), ("seniority.max", c.seniority.max)):
        if value not in LEVELS:
            raise ConfigError(f"{label}: not one of {', '.join(LEVELS)}")
    if LEVELS.index(c.seniority.min) > LEVELS.index(c.seniority.max):
        raise ConfigError("seniority: min must not be above max")
    for label, value in (("thresholds.pass", c.thresholds.pass_), ("thresholds.lane_floor", c.thresholds.lane_floor)):
        if not 0.0 <= value <= 1.0:
            raise ConfigError(f"{label}: must be between 0 and 1")
    if c.thresholds.lane_floor > c.thresholds.pass_:
        raise ConfigError("thresholds: lane_floor must not exceed pass")
    if c.comp.target is not None and c.comp.relaxed_floor is not None and c.comp.relaxed_floor > c.comp.target:
        raise ConfigError("comp: relaxed_floor must not exceed target")
    for label, value in (("comp.target", c.comp.target), ("comp.relaxed_floor", c.comp.relaxed_floor)):
        if value is not None and value < 0:
            raise ConfigError(f"{label}: must not be negative")
    if c.models.embedder not in EMBEDDERS:
        raise ConfigError(f"models.embedder: not one of {', '.join(EMBEDDERS)}")
    if c.skills.hard_gap_required_threshold < 1:
        raise ConfigError("skills.hard_gap_required_threshold: must be >= 1")
    overlap = {s.casefold() for s in c.skills.claimed} & {s.casefold() for s in c.skills.never_claim}
    if overlap:
        raise ConfigError(f"skills: {len(overlap)} skill(s) appear in both claimed and never_claim")


def candidate_from_dict(data: dict, source: str = "<dict>", is_example: bool = False) -> Candidate:
    """Validate a candidate dict (strict: unknown keys and wrong types fail)."""
    try:
        cand = _build(Candidate, data, "")
    except ConfigError as exc:
        raise ConfigError(f"{source}: {exc}") from None
    try:
        _validate(cand)
    except ConfigError as exc:
        raise ConfigError(f"{source}: {exc}") from None
    cand.source = source
    cand.is_example = is_example
    return cand


def load_candidate(path: Union[str, os.PathLike, None] = None) -> Candidate:
    """Load the candidate profile.

    Resolution order (first hit wins):

    1. an explicit ``path`` (must exist);
    2. ``$DIRECT_CANDIDATE_PATH``, when that file exists;
    3. ``$DIRECT_CANDIDATE_JSON_B64``, the profile as base64 JSON from a CI secret
       (blank counts as unset; a value that does not decode or validate raises
       ``ConfigError`` instead of silently falling back; see ``direct.safe.secret_profile``);
    4. ``backend/direct/candidate.local.json`` (or the file named by
       ``$DIRECT_LOCAL_CANDIDATE_PATH``; a missing file there means "no local profile");
    5. the tracked ``candidate.example.json`` (``is_example=True``).

    An env/local path that does not exist falls through to the next entry;
    ``is_example`` then shows up in run coverage flags.
    """
    if path is not None:
        chosen = Path(path)
        if not chosen.is_file():
            raise ConfigError(f"candidate file not found: {chosen}")
        return _load_file(chosen, is_example=False)
    env = os.environ.get(CANDIDATE_ENV_VAR)
    if env and Path(env).is_file():
        return _load_file(Path(env), is_example=False)
    from direct.safe.secret_profile import candidate_from_secret

    from_secret = candidate_from_secret()
    if from_secret is not None:
        return from_secret
    local_env = os.environ.get(LOCAL_CANDIDATE_ENV_VAR)
    local_path = Path(local_env) if local_env else LOCAL_CANDIDATE_PATH
    if local_path.is_file():
        return _load_file(local_path, is_example=False)
    if env:
        log.warning("%s points to a missing file; falling back to the example profile", CANDIDATE_ENV_VAR)
    return _load_file(EXAMPLE_CANDIDATE_PATH, is_example=True)


def _load_file(path: Path, is_example: bool) -> Candidate:
    try:
        data = json.loads(path.read_text("utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON at line {exc.lineno} column {exc.colno}: {exc.msg}") from None
    return candidate_from_dict(data, source=str(path), is_example=is_example)


# --------------------------------------------------------------------------- #
# Targets
# --------------------------------------------------------------------------- #

_TARGET_KEYS = {"company", "ats", "tier", "params", "access", "careers_url"}
_ACCESS_KEYS = {"robots", "tos", "enabled", "note"}


def _validate_target_dict(item: Any, where: str) -> dict:
    if not isinstance(item, dict):
        raise ConfigError(f"{where}: target must be an object")
    for key in item:
        if key.startswith("_"):
            continue
        if key not in _TARGET_KEYS:
            raise ConfigError(f"{where}: unknown key {key!r} (valid: {', '.join(sorted(_TARGET_KEYS))})")
    company = item.get("company")
    if not isinstance(company, str) or not company.strip():
        raise ConfigError(f"{where}: 'company' must be a non-empty string")
    where = f"{where} ({company})"
    return {k: v for k, v in item.items() if not k.startswith("_")} | {"_where": where}


def _check_target_fields(item: dict) -> None:
    where = item.get("_where", item.get("company"))
    ats = item.get("ats")
    if not isinstance(ats, str) or not ats.strip():
        raise ConfigError(f"{where}: 'ats' must be a non-empty string")
    tier = item.get("tier", 3)
    if isinstance(tier, bool) or not isinstance(tier, int) or not 0 <= tier <= 3:
        raise ConfigError(f"{where}: 'tier' must be an integer 0-3, got {tier!r}")
    if not isinstance(item.get("params", {}), dict):
        raise ConfigError(f"{where}: 'params' must be an object")
    access = item.get("access", {})
    if not isinstance(access, dict):
        raise ConfigError(f"{where}: 'access' must be an object")
    bad = set(access) - _ACCESS_KEYS
    if bad:
        raise ConfigError(f"{where}: unknown access keys {sorted(bad)} (valid: {', '.join(sorted(_ACCESS_KEYS))})")
    if "enabled" in access and not isinstance(access["enabled"], bool):
        raise ConfigError(f"{where}: access.enabled must be true/false")
    careers = item.get("careers_url")
    if careers is not None and not isinstance(careers, str):
        raise ConfigError(f"{where}: 'careers_url' must be a string")


def _read_target_file(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text("utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON at line {exc.lineno}: {exc.msg}") from None
    items = data.get("targets") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ConfigError(f"{path}: expected a list or {{'targets': [...]}}")
    out, seen = [], set()
    for i, item in enumerate(items):
        clean = _validate_target_dict(item, f"{path.name}[{i}]")
        if clean["company"] in seen:
            raise ConfigError(f"{path.name}: duplicate company {clean['company']!r}")
        seen.add(clean["company"])
        out.append(clean)
    return out


def _merge_target(base: Optional[dict], over: dict) -> dict:
    """Later layer wins per key; ``params``/``access`` merge key-wise unless
    the override changes ``ats`` (then ``params`` is replaced wholesale)."""
    if base is None:
        return dict(over)
    merged = dict(base)
    for key, value in over.items():
        if key in ("params", "access") and isinstance(value, dict) and isinstance(base.get(key), dict):
            if key == "params" and "ats" in over and over["ats"] != base.get("ats"):
                merged[key] = dict(value)
            else:
                merged[key] = {**base[key], **value}
        else:
            merged[key] = value
    return merged


class TargetSet:
    """Ordered, merged, validated targets."""

    def __init__(self, targets: list[Target], sources: Optional[dict] = None) -> None:
        self.targets = targets
        self.sources = sources or {}  # company -> comma list of layer names that touched it

    def __iter__(self):
        return iter(self.targets)

    def __len__(self) -> int:
        return len(self.targets)

    def get(self, company: str) -> Optional[Target]:
        for t in self.targets:
            if t.company == company:
                return t
        return None

    def by_ats(self) -> dict[str, list[Target]]:
        out: dict[str, list[Target]] = {}
        for t in self.targets:
            out.setdefault(t.ats, []).append(t)
        return out

    def enabled(self) -> list[Target]:
        return [t for t in self.targets if t.enabled]


def _layer_files(directory: Path) -> list[Path]:
    files = {p.stem: p for p in directory.glob("*.json")}
    ordered = [files[n] for n in TARGET_LAYER_ORDER if n in files]
    middle = sorted(p for n, p in files.items() if n not in TARGET_LAYER_ORDER and n != "local")
    if "local" in files:
        middle.append(files["local"])
    return ordered + middle


def load_targets(directory: Union[str, os.PathLike, None] = None) -> TargetSet:
    directory = Path(directory) if directory is not None else TARGETS_DIR
    merged: dict[str, dict] = {}
    sources: dict[str, list[str]] = {}
    for path in _layer_files(directory):
        for item in _read_target_file(path):
            company = item["company"]
            merged[company] = _merge_target(merged.get(company), item)
            sources.setdefault(company, []).append(path.stem)
    targets = []
    for company, item in merged.items():
        _check_target_fields(item)
        targets.append(Target.from_dict(item))
    return TargetSet(targets, {k: ",".join(v) for k, v in sources.items()})


# --------------------------------------------------------------------------- #
# Seed generation (python -m direct seed-targets)
# --------------------------------------------------------------------------- #

_CAREERS_URLS = {
    "greenhouse": "https://boards.greenhouse.io/{slug}",
    "lever": "https://jobs.lever.co/{slug}",
    "ashby": "https://jobs.ashbyhq.com/{slug}",
    "smartrecruiters": "https://careers.smartrecruiters.com/{slug}",
    "bamboohr": "https://{slug}.bamboohr.com/careers",
}

#: Entries verified live on 2026-12-16 that override / extend config/companies.py.
SEED_OVERRIDES = [
    {
        "company": "PayPal",
        "ats": "workday",
        "tier": 1,
        "params": {"slug": "paypal", "wd_instance": "wd1", "wd_board": "jobs"},
        "note": "verified 2026-12-16",
    },
    {
        "company": "Palo Alto Networks",
        "ats": "workday",
        "tier": 1,
        "params": {"slug": "paloaltonetworks", "wd_instance": "wd5", "wd_board": "panwexternalcareers"},
        "note": "verified 2026-12-16",
    },
    {
        "company": "Walmart",
        "ats": "workday",
        "tier": 1,
        "params": {"slug": "walmart", "wd_instance": "wd504", "wd_board": "WalmartExternal"},
        "note": "tenant moved wd1/wd5 -> wd504 (old CXS host answers 422); verified 2026-12-16",
    },
]


def _seed_entry(name: str, ats: str, tier: int, params: dict, note: str = "") -> dict:
    params = dict(params)
    careers = None
    if ats == "eightfold" and {"host", "domain"} <= set(params):
        params["api"] = "pcsx"
        careers = f"https://{params['host']}/careers?domain={params['domain']}"
    elif ats == "workday" and {"slug", "wd_instance", "wd_board"} <= set(params):
        params["host"] = f"{params['slug']}.{params['wd_instance']}.myworkdayjobs.com"
        careers = f"https://{params['host']}/{params['wd_board']}"
    elif ats in _CAREERS_URLS and "slug" in params:
        careers = _CAREERS_URLS[ats].format(slug=params["slug"])
    entry: dict[str, Any] = {"company": name, "ats": ats, "tier": tier, "params": params}
    if careers:
        entry["careers_url"] = careers
    access = {"robots": "unknown", "tos": "unreviewed", "enabled": True}
    if note:
        access["note"] = note
    entry["access"] = access
    return entry


def generate_seed() -> list[dict]:
    """Deterministic seed list from ``config/companies.py`` + SEED_OVERRIDES."""
    from config.companies import COMPANIES  # backend/config (top-level package)

    entries: dict[str, dict] = {}
    for co in COMPANIES:
        params = {"slug": co["slug"]}
        for key in ("wd_instance", "wd_board", "host", "domain"):
            if key in co:
                params[key] = co[key]
        entries[co["name"]] = _seed_entry(co["name"], co["ats"], int(co.get("tier", 3)), params)
    for ov in SEED_OVERRIDES:
        entries[ov["company"]] = _seed_entry(ov["company"], ov["ats"], ov["tier"], ov["params"], ov.get("note", ""))
    return list(entries.values())


def write_seed(path: Optional[Path] = None) -> Path:
    path = Path(path) if path else TARGETS_DIR / "seed.json"
    doc = {
        "_comment": "Generated by 'python -m direct seed-targets' from backend/config/companies.py. "
        "Do not hand-edit; put overrides in ats.json / portals.json / local.json.",
        "targets": generate_seed(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return path
