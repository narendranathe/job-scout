"""The checks behind ``python -m direct doctor``.

``doctor`` answers "is this installation set up so that a real candidate profile
can be used safely, and will the digest be meaningful?".  It runs **offline** (no
network probe of Ollama, nothing is downloaded), reads the database read-only (a
missing file is reported, never created) and never prints a candidate value:
messages carry codes, counts, ages and file kinds, not paths or profile content, and not
even the name of the rerank model (CI logs are public).

Every check yields a :class:`Check` with a level:

``ok``    fine
``info``  worth knowing, nothing to fix
``skip``  not applicable here (for example the state before a CI restore)
``warn``  a misconfiguration with a safe fallback (the system degrades visibly)
``fail``  a misconfiguration that is unsafe or breaks the run

Exit codes (:func:`exit_code`): ``0`` no warning or failure, ``1`` at least one
``fail``, ``2`` warnings only.  ``--ci`` (the workflow's preflight) maps a
warnings-only result to ``0`` because the workflow runs its safe degraded modes
by design (placeholder profile, ``state_unprotected`` alarm); it still fails the
run on a ``fail``.

Groups (``--only``): ``profile``, ``protection``, ``models``, ``dependencies``,
``registry``, ``state``, ``public_leaks``.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import re
import sqlite3
import stat
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence

from direct.safe import guard

LEVEL_OK, LEVEL_INFO, LEVEL_SKIP, LEVEL_WARN, LEVEL_FAIL = "ok", "info", "skip", "warn", "fail"
GROUPS = ("profile", "protection", "models", "dependencies", "registry", "state", "public_leaks")
BACKEND_DIR = Path(__file__).resolve().parents[2]
REQUIREMENTS_DIRECT = BACKEND_DIR / "requirements-direct.txt"

EXIT_OK, EXIT_FAIL, EXIT_WARN = 0, 1, 2

#: pip distribution name -> importable module, for the optional dependencies
_MODULE_OF = {"sqlite-vec": "sqlite_vec", "fastembed": "fastembed", "mcp": "mcp", "pyyaml": "yaml",
              "sentence-transformers": "sentence_transformers"}


@dataclass(frozen=True)
class Check:
    group: str
    level: str
    code: str
    message: str
    fix: str = ""

    def as_dict(self) -> dict:
        return {"group": self.group, "level": self.level, "code": self.code, "message": self.message, "fix": self.fix}


def _module_present(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _dist_version(name: str) -> Optional[str]:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _vec_loadable() -> bool:
    """True when sqlite-vec can really be loaded here: installed AND this Python's sqlite3 allows
    loading extensions.  Asks the real store loader (an in-memory database, nothing is written)."""
    from direct.scoring import vecstore

    try:
        vecstore.SqliteVecStore(1).close()
    except Exception:  # noqa: BLE001 - not installed, no extension support, platform trouble: all mean "no"
        return False
    return True


def _git_tracked(path: Path) -> bool:
    """True when git tracks ``path`` (False when git is missing or ``path`` is not in a repository)."""
    try:
        res = subprocess.run(["git", "ls-files", "--error-unmatch", "--", str(path)], cwd=str(path.parent),
                             capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


@dataclass
class Context:
    now: datetime
    env: Optional[Mapping[str, str]] = None
    db_path: Optional[Path] = None
    repo_root: Path = guard.REPO_ROOT
    ci: bool = False
    only: Sequence[str] = ()
    stale_hours: float = 14.0
    registry_stale_days: float = 14.0
    load_candidate: Optional[Callable[[], object]] = None
    module_present: Callable[[str], bool] = _module_present
    dist_version: Callable[[str], Optional[str]] = _dist_version
    openssl_available: Optional[bool] = None
    git_tracked: Callable[[Path], bool] = _git_tracked
    vec_loadable: Callable[[], bool] = _vec_loadable
    requirements_path: Path = REQUIREMENTS_DIRECT

    def environment(self) -> Mapping[str, str]:
        return os.environ if self.env is None else self.env


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _parse_ts(text: Optional[str]) -> Optional[datetime]:
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _age_text(delta_seconds: float) -> str:
    hours = delta_seconds / 3600.0
    return f"{hours:.0f}h" if hours < 48 else f"{hours / 24:.0f}d"


def _version_tuple(text: str) -> tuple:
    parts = []
    for piece in re.split(r"[.\-+]", text.strip()):
        m = re.match(r"\d+", piece)
        if not m:
            break
        parts.append(int(m.group(0)))
    return tuple(parts)


def _source_kind(source: str) -> str:
    if source.startswith("secret:"):
        return "the CI secret"
    try:
        from direct.config import LOCAL_CANDIDATE_PATH

        if Path(source) == LOCAL_CANDIDATE_PATH:
            return "candidate.local.json"
    except (ImportError, OSError):  # pragma: no cover - defensive
        pass
    return "a file"


@dataclass
class _Profile:
    candidate: object = None
    error: str = ""
    real: bool = True  # an unreadable profile is assumed real (protect first), as in state_cli


def _load_profile(ctx: Context) -> _Profile:
    from direct.config import ConfigError, load_candidate

    loader = ctx.load_candidate or load_candidate
    try:
        cand = loader()
    except ConfigError as exc:
        return _Profile(error=str(exc), real=True)
    return _Profile(candidate=cand, real=not getattr(cand, "is_example", False))


# --------------------------------------------------------------------------- #
# groups
# --------------------------------------------------------------------------- #


def _profile_text_check(ctx: Context, cand: object, *, hosted: bool) -> list[Check]:
    """Without readable profile text the semantic stage cannot embed: scores fall back to the title alone.

    A local run can fix that (WARN).  A hosted run (the CI secret, or ``--ci``) is lane-only by design, so
    there it is only worth knowing (INFO).  Never prints the path or any of the text."""
    from direct.stages.semantic import read_profile_text

    if read_profile_text(getattr(cand, "profile_text_path", None)) is not None:
        return []
    if hosted or ctx.ci:
        return [Check("profile", LEVEL_INFO, "profile_text_missing",
                      "no readable profile text here (unset, missing or empty): scores fall back to the title alone; "
                      "hosted runs are lane-only by design")]
    return [Check("profile", LEVEL_WARN, "profile_text_missing",
                  "profile_text_path is unset, or its file is missing or empty: scores fall back to the title alone "
                  "(lane-only matching, no semantic score)",
                  "set profile_text_path to a plain-text file with your resume text (`python -m direct init` asks for it)")]


def check_profile(ctx: Context, prof: _Profile) -> list[Check]:
    out: list[Check] = []
    if prof.error:
        out.append(Check("profile", LEVEL_FAIL, "profile_invalid", f"the candidate profile does not load: {prof.error}",
                         "fix the keys named in the message (values are never echoed); `python -m direct init` writes a valid file"))
        return out
    cand = prof.candidate
    if getattr(cand, "is_example", False):
        out.append(Check("profile", LEVEL_WARN, "profile_example",
                         "the placeholder profile is loaded: scores are not meaningful and the digest withholds role listings",
                         "run `python -m direct init` to create candidate.local.json, or set the repository secret DIRECT_CANDIDATE_JSON_B64"))
        return out
    source = str(getattr(cand, "source", ""))
    kind = _source_kind(source)
    out.append(Check("profile", LEVEL_OK, "profile_real", f"a real profile is loaded (from {kind})"))
    out.extend(_profile_text_check(ctx, cand, hosted=kind == "the CI secret"))
    path = Path(source) if kind != "the CI secret" and source and Path(source).is_file() else None
    if path is not None:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            out.append(Check("profile", LEVEL_WARN, "profile_permissions",
                             f"the profile file is readable by other users (mode {mode:04o})",
                             "chmod 600 on the profile file"))
        if guard.is_public_path(path, ctx.environment(), ctx.repo_root):
            out.append(Check("profile", LEVEL_FAIL, "profile_in_public_path",
                             "the profile file lives under a public path (frontend/public or the staging directory)",
                             "move it out of the public path; candidate.local.json is the intended location"))
        if ctx.git_tracked(path):
            out.append(Check("profile", LEVEL_FAIL, "profile_tracked",
                             "git tracks the profile file: its content is in the repository history",
                             "git rm --cached the file, keep it gitignored, and treat the committed values as published"))
    env = ctx.environment()
    from direct.safe import secret_profile

    if secret_profile.secret_value(env) is not None and (env.get("DIRECT_CANDIDATE_PATH") or "") and kind != "the CI secret":
        out.append(Check("profile", LEVEL_INFO, "profile_precedence",
                         "both DIRECT_CANDIDATE_PATH and DIRECT_CANDIDATE_JSON_B64 are set: the file wins (path, then secret, then candidate.local.json)"))
    return out


def check_protection(ctx: Context, prof: _Profile) -> list[Check]:
    from direct.safe import statecrypt
    from direct.scheduler import state

    env = ctx.environment()
    out: list[Check] = []
    problem = state.passphrase_problem(env)
    if problem:
        out.append(Check("protection", LEVEL_FAIL, "passphrase_weak", problem,
                         "use a random passphrase of 16 or more characters (for example `openssl rand -base64 24`)"))
    openssl = ctx.openssl_available if ctx.openssl_available is not None else statecrypt.openssl_path() is not None
    decision = state.decide_protection(prof.real, env, openssl_available=openssl)
    if decision.mode == "encrypted":
        out.append(Check("protection", LEVEL_OK, "state_encrypted",
                         "a real profile with a passphrase: the state is saved encrypted" if prof.real
                         else "a passphrase is set: the state is saved encrypted, whichever profile a run loads"))
    elif statecrypt.passphrase_set(env) and not openssl:
        out.append(Check("protection", LEVEL_FAIL, "openssl_missing",
                         "a passphrase is set but openssl is not installed: the state cannot be encrypted",
                         "install openssl (it is present on GitHub-hosted runners)"))
    elif not prof.real:
        out.append(Check("protection", LEVEL_OK, "state_plain_ok", "placeholder profile: the saved state holds nothing about the candidate"))
    else:
        level = LEVEL_WARN if ctx.ci else LEVEL_INFO
        cause = ("a real profile with a too short DIRECT_STATE_PASSPHRASE (never used)" if decision.code == state.CODE_PASSPHRASE_TOO_SHORT
                 else "a real profile without DIRECT_STATE_PASSPHRASE")
        out.append(Check("protection", level, "state_unprotected",
                         f"{cause}: a hosted run will not persist state (alarmed)",
                         "set the repository secret DIRECT_STATE_PASSPHRASE (16+ characters), or keep real-profile runs local"))
    return out


def check_models(ctx: Context, prof: _Profile) -> list[Check]:
    out: list[Check] = []
    models = getattr(prof.candidate, "models", None)
    embedder = getattr(models, "embedder", "fastembed")
    needed = {"fastembed": "fastembed", "sentence-transformers": "sentence_transformers"}.get(embedder)
    if needed is None:
        detail = "no model runtime needed (hashing fallback)" if embedder == "none" else "the Ollama embedder is not probed (doctor is offline)"
        out.append(Check("models", LEVEL_INFO, "embedder_unprobed", f"embedder '{embedder}': {detail}"))
    elif ctx.module_present(needed):
        out.append(Check("models", LEVEL_OK, "embedder_ready", f"embedder '{embedder}' is importable"))
    else:
        out.append(Check("models", LEVEL_WARN, "embedder_missing",
                         f"embedder '{embedder}' is configured but its package is not installed: scoring degrades visibly",
                         "pip install -r backend/requirements-direct.txt"))
    if ctx.module_present("sqlite_vec"):
        out.append(Check("models", LEVEL_OK, "vecstore_ready", "sqlite-vec is importable"))
    else:
        out.append(Check("models", LEVEL_WARN, "vecstore_missing", "sqlite-vec is not installed: vector search falls back (visibly)",
                         "pip install -r backend/requirements-direct.txt"))
    out.append(Check("models", LEVEL_INFO, "vector_search_backend",
                     "vector search: sqlite-vec can load" if ctx.vec_loadable() else
                     "vector search: sqlite-vec cannot load extensions in this Python; "
                     "a pure-Python fallback is used (slower, identical scores)"))
    # the model name is a profile value and CI logs are public: say that one is configured, never which
    rerank = getattr(models, "rerank_model", "")
    out.append(Check("models", LEVEL_INFO, "rerank_unprobed",
                     "a rerank model is configured; it needs a local Ollama, doctor is offline and does not probe it (rerank degrades visibly when it is down)"
                     if rerank else "no rerank model configured"))
    return out


def _requirement_minimums(path: Path) -> list[tuple[str, str]]:
    try:
        lines = path.read_text("utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        m = re.match(r"^\s*([A-Za-z0-9_.\-]+)\s*>=\s*([0-9][0-9A-Za-z.\-+]*)", line.split("#", 1)[0])
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def check_dependencies(ctx: Context) -> list[Check]:
    reqs = _requirement_minimums(ctx.requirements_path)
    if not reqs:
        return [Check("dependencies", LEVEL_INFO, "requirements_unreadable", "backend/requirements-direct.txt could not be read")]
    out: list[Check] = []
    for name, minimum in reqs:
        installed = ctx.dist_version(name)
        if installed is None:
            out.append(Check("dependencies", LEVEL_INFO, "dep_not_installed", f"{name} is not installed (optional; needed {minimum} or newer)"))
        elif _version_tuple(installed) < _version_tuple(minimum):
            out.append(Check("dependencies", LEVEL_WARN, "dep_outdated", f"{name} {installed} is older than the required {minimum}",
                             "pip install -U -r backend/requirements-direct.txt"))
        else:
            out.append(Check("dependencies", LEVEL_OK, "dep_ok", f"{name} {installed} (>= {minimum})"))
    return out


def _open_readonly(path: Optional[Path]):
    if path is None or not path.is_file():
        return None
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def check_registry(ctx: Context, prof: _Profile) -> list[Check]:
    if ctx.ci:
        return [Check("registry", LEVEL_SKIP, "registry_deferred", "the applied-roles index lives in the restored state: checked after the restore")]
    cand = prof.candidate
    if cand is None:
        return [Check("registry", LEVEL_SKIP, "registry_no_profile", "no profile loaded: registry paths unknown")]
    configured = {"registry": getattr(cand, "registry_path", None), "notion": getattr(cand, "notion_snapshot_path", None)}
    configured = {k: v for k, v in configured.items() if v}
    out: list[Check] = []
    if not configured:
        level = LEVEL_WARN if prof.real else LEVEL_INFO
        out.append(Check("registry", level, "registry_not_configured",
                         "no registry or Notion snapshot is configured: roles you already handled will re-surface in the digest",
                         "set registry_path / notion_snapshot_path in the profile, then `python -m direct import-registry --dry-run`"))
        return out
    conn = None
    try:
        conn = _open_readonly(ctx.db_path)
        for source, file_path in configured.items():
            fp = Path(os.path.expanduser(str(file_path)))
            if not fp.is_file():
                out.append(Check("registry", LEVEL_WARN, "registry_file_missing", f"the configured {source} file does not exist",
                                 f"fix {source}_path in the profile (or restore the file), then `python -m direct import-registry`"))
                continue
            row = None
            if conn is not None and _table_exists(conn, "applied_index"):
                row = conn.execute("SELECT COUNT(*) AS n, MAX(imported_at) AS at FROM applied_index WHERE source = ?", (source,)).fetchone()
            if row is None or not row["n"]:
                out.append(Check("registry", LEVEL_WARN, "registry_not_imported", f"the {source} file is configured but nothing is imported from it",
                                 "`python -m direct import-registry --dry-run`, then without --dry-run"))
                continue
            imported = _parse_ts(row["at"])
            if imported is None:
                out.append(Check("registry", LEVEL_WARN, "registry_age_unknown", f"the {source} index has no import time",
                                 "re-run `python -m direct import-registry`"))
                continue
            age = (ctx.now - imported).total_seconds()
            if datetime.fromtimestamp(fp.stat().st_mtime, tz=timezone.utc) > imported:
                out.append(Check("registry", LEVEL_WARN, "registry_changed", f"the {source} file changed after it was imported ({row['n']} rows indexed)",
                                 "re-run `python -m direct import-registry`"))
            elif age > ctx.registry_stale_days * 86400:
                out.append(Check("registry", LEVEL_WARN, "registry_stale", f"the {source} index was imported {_age_text(age)} ago",
                                 "re-run `python -m direct import-registry`"))
            else:
                out.append(Check("registry", LEVEL_OK, "registry_fresh", f"the {source} index holds {row['n']} rows, imported {_age_text(age)} ago"))
    except sqlite3.Error as exc:
        out.append(Check("registry", LEVEL_WARN, "registry_unreadable", f"the database could not be read ({type(exc).__name__})"))
    finally:
        if conn is not None:
            conn.close()
    return out


def check_state(ctx: Context) -> list[Check]:
    if ctx.ci:
        return [Check("state", LEVEL_SKIP, "state_deferred", "the state is restored after the preflight: checked by the state steps")]
    if ctx.db_path is None or not ctx.db_path.is_file():
        return [Check("state", LEVEL_WARN, "state_missing",
                      "no database file: first_seen_at history starts now, so every role looks new",
                      "run `python -m direct sweep` once, and keep the database between runs")]
    conn = None
    try:
        conn = _open_readonly(ctx.db_path)
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return [Check("state", LEVEL_FAIL, "state_corrupt", "the database failed its integrity check", "restore the last good copy")]
        if not _table_exists(conn, "runs"):
            return [Check("state", LEVEL_FAIL, "state_corrupt", "the file is not a direct database (no runs table)", "restore the last good copy")]
        row = conn.execute("SELECT COUNT(*) AS n, MAX(started_at) AS at FROM runs").fetchone()
        roles = conn.execute("SELECT COUNT(*) AS n FROM roles").fetchone()["n"]
    except sqlite3.Error as exc:
        return [Check("state", LEVEL_FAIL, "state_corrupt", f"the database could not be read ({type(exc).__name__})", "restore the last good copy")]
    finally:
        if conn is not None:
            conn.close()
    if not row["n"]:
        return [Check("state", LEVEL_WARN, "state_no_runs", f"the database has {roles} roles but no recorded sweep", "run `python -m direct sweep`")]
    last = _parse_ts(row["at"])
    if last is None:
        return [Check("state", LEVEL_WARN, "state_age_unknown", "the last sweep has no start time")]
    age = (ctx.now - last).total_seconds()
    if age > ctx.stale_hours * 3600:
        return [Check("state", LEVEL_WARN, "state_stale", f"the last sweep was {_age_text(age)} ago ({row['n']} runs, {roles} roles)",
                      "run `python -m direct sweep`; scheduled runs should never be this far apart")]
    return [Check("state", LEVEL_OK, "state_fresh", f"{row['n']} runs, {roles} roles, last sweep {_age_text(age)} ago")]


def _term_hits(ctx: Context, terms: Sequence[str]) -> list[str]:
    """Relative paths of direct outputs in public paths that contain a profile term as raw text."""
    lowered = [t.casefold() for t in terms if isinstance(t, str) and len(t.strip()) >= 4]
    if not lowered:
        return []
    env, root = ctx.environment(), ctx.repo_root
    stage = guard.staging_dir(env, root)
    stage_real = Path(os.path.realpath(stage))
    hits: list[str] = []
    for pub in guard.public_roots(env, root):
        if not pub.is_dir():
            continue
        if pub == stage_real:
            files = [p for p in pub.rglob("*") if p.is_file() and p.suffix != ".enc"]
        else:
            files = [p for p in pub.rglob("*.json") if p.is_file()
                     and (p.name == guard.PUBLIC_COVERAGE_NAME or guard.PUBLIC_SHARDS_DIRNAME in p.relative_to(pub).parts)]
        for p in sorted(files):
            try:
                if p.stat().st_size > guard.MAX_SCAN_BYTES:
                    continue
                text = p.read_bytes().decode("utf-8", "ignore").casefold()
            except OSError:
                continue
            if any(t in text for t in lowered):
                hits.append(p.relative_to(pub).as_posix())
    return hits


_PLAIN_STATE_CODES = ("plain_state_in_staging", "plain_state_with_passphrase")
_PLAIN_STATE_FIX = ("delete the plain direct.db from the staging directory and never upload it; with a passphrase set the state "
                    "is staged encrypted by `python -m direct.safe.state_cli save`")


def check_public_leaks(ctx: Context, prof: _Profile) -> list[Check]:
    env, root = ctx.environment(), ctx.repo_root
    findings = guard.scan_public_paths(env=env, repo_root=root, real_profile=prof.real)
    out = [Check("public_leaks", LEVEL_FAIL, f"leak_{f.code}", f"{f.code.replace('_', ' ')}: {f.path}",
                 _PLAIN_STATE_FIX if f.code in _PLAIN_STATE_CODES else
                 "delete the file and re-run the export in public mode (DIRECT_EXPORT_MODE=public); never upload it")
           for f in findings]
    skills = getattr(getattr(prof.candidate, "skills", None), "__dict__", {})
    terms = [*skills.get("never_claim", []), *skills.get("hard_gaps", []), *skills.get("in_progress", [])]
    for rel in _term_hits(ctx, terms) if prof.real else []:
        out.append(Check("public_leaks", LEVEL_WARN, "leak_private_term", f"a profile skill term appears in a public file: {rel}",
                         "usually employer text that happens to match; open the file and confirm it is not candidate data"))
    if not out:
        out.append(Check("public_leaks", LEVEL_OK, "public_clean", "nothing private under the public paths or the staging directory"))
    return out


# --------------------------------------------------------------------------- #
# orchestration and rendering
# --------------------------------------------------------------------------- #


def run_checks(ctx: Context) -> list[Check]:
    wanted = set(ctx.only) if ctx.only else set(GROUPS)
    unknown = wanted - set(GROUPS)
    if unknown:
        raise ValueError(f"unknown check group(s): {', '.join(sorted(unknown))} (valid: {', '.join(GROUPS)})")
    prof = _load_profile(ctx)
    runners: list[tuple[str, Callable[[], list[Check]]]] = [
        ("profile", lambda: check_profile(ctx, prof)),
        ("protection", lambda: check_protection(ctx, prof)),
        ("models", lambda: check_models(ctx, prof)),
        ("dependencies", lambda: check_dependencies(ctx)),
        ("registry", lambda: check_registry(ctx, prof)),
        ("state", lambda: check_state(ctx)),
        ("public_leaks", lambda: check_public_leaks(ctx, prof)),
    ]
    out: list[Check] = []
    for group, fn in runners:
        if group in wanted:
            out.extend(fn())
    return out


def exit_code(checks: Iterable[Check], ci: bool = False) -> int:
    levels = {c.level for c in checks}
    if LEVEL_FAIL in levels:
        return EXIT_FAIL
    if LEVEL_WARN in levels and not ci:
        return EXIT_WARN
    return EXIT_OK


_LABEL = {LEVEL_OK: " ok ", LEVEL_INFO: "info", LEVEL_SKIP: "skip", LEVEL_WARN: "WARN", LEVEL_FAIL: "FAIL"}


def render_text(checks: Sequence[Check]) -> str:
    lines = []
    for c in checks:
        lines.append(f"[{_LABEL[c.level]}] {c.group:<12} {c.message}")
        if c.fix and c.level in (LEVEL_WARN, LEVEL_FAIL):
            lines.append(f"       fix: {c.fix}")
    counts = {lvl: sum(1 for c in checks if c.level == lvl) for lvl in (LEVEL_FAIL, LEVEL_WARN)}
    lines.append(f"doctor: {counts[LEVEL_FAIL]} failure(s), {counts[LEVEL_WARN]} warning(s)")
    return "\n".join(lines)


def _annotation_text(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "").replace("\n", " ")


def render_ci(checks: Sequence[Check]) -> str:
    """GitHub Actions annotations for warnings and failures, then the plain report."""
    notes = []
    for c in checks:
        if c.level in (LEVEL_WARN, LEVEL_FAIL):
            kind = "error" if c.level == LEVEL_FAIL else "warning"
            notes.append(f"::{kind} title=direct doctor {c.code}::{_annotation_text(c.message + (' | fix: ' + c.fix if c.fix else ''))}")
    return "\n".join([*notes, render_text(checks)])


def render_json(checks: Sequence[Check], ci: bool = False) -> str:
    return json.dumps({"exit_code": exit_code(checks, ci), "checks": [c.as_dict() for c in checks]}, indent=2, sort_keys=True)
