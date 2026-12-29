"""The publication guard: which paths are public, and what may be written there.

Two kinds of location leave the machine:

* ``frontend/public`` is served by GitHub Pages (and committed by mistake very
  easily);
* the **artifact staging directory** is what the sweep workflow uploads as an
  artifact or saves in a cache.  On a public repository an artifact is
  downloadable by any GitHub user.

Export **modes** (``DIRECT_EXPORT_MODE`` or an explicit ``mode`` argument):

``private``  verdicts, scores and reasons.  Local only; refused for any public path.
``public``   metadata only (see :mod:`direct.exporters.public`): the only mode
             allowed to write under a public path.

When no mode is given it is derived from the destination: a public path means
``public``, anything else keeps the historical ``private`` content.  That keeps
``python -m direct export-coverage`` (default output ``frontend/public``) working
while making it publication-safe.

Tests and unusual layouts add roots through ``DIRECT_PUBLIC_DIRS`` (a
``os.pathsep`` separated list) and ``DIRECT_STAGING_DIR``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Optional, Sequence, Union

REPO_ROOT = Path(__file__).resolve().parents[3]

ENV_EXPORT_MODE = "DIRECT_EXPORT_MODE"
ENV_PUBLIC_DIRS = "DIRECT_PUBLIC_DIRS"
ENV_STAGING_DIR = "DIRECT_STAGING_DIR"
DEFAULT_STAGING_NAME = ".direct-staging"

MODE_PRIVATE = "private"
MODE_PUBLIC = "public"
MODES = (MODE_PRIVATE, MODE_PUBLIC)

#: files in a public path that this package writes (and so may inspect)
PUBLIC_COVERAGE_NAME = "direct-coverage.json"
PUBLIC_SHARDS_DIRNAME = "direct-roles"

#: the only file names a staging directory may hold: ciphertext, or (example
#: profile and no usable passphrase only) the plain state file
STAGING_STATE_PLAIN = "direct.db"
STAGING_STATE_ENCRYPTED = "direct.db.enc"

MAX_SCAN_BYTES = 8 * 1024 * 1024

PathLike = Union[str, os.PathLike]


class PublicationError(RuntimeError):
    """Private data was about to be written to a public path (the message names the path only)."""


def _env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return os.environ if env is None else env


def _real(path: PathLike) -> Path:
    return Path(os.path.realpath(os.fspath(path)))


def staging_dir(env: Optional[Mapping[str, str]] = None, repo_root: Optional[PathLike] = None) -> Path:
    value = _env(env).get(ENV_STAGING_DIR)
    if value:
        return Path(value)
    return Path(repo_root or REPO_ROOT) / DEFAULT_STAGING_NAME


def public_roots(env: Optional[Mapping[str, str]] = None, repo_root: Optional[PathLike] = None) -> list[Path]:
    """Every directory whose content leaves the machine (resolved, symlinks followed)."""
    root = Path(repo_root or REPO_ROOT)
    roots = [root / "frontend" / "public", staging_dir(env, root)]
    extra = _env(env).get(ENV_PUBLIC_DIRS) or ""
    roots.extend(Path(p) for p in extra.split(os.pathsep) if p.strip())
    return [_real(p) for p in roots]


def is_public_path(path: PathLike, env: Optional[Mapping[str, str]] = None,
                   repo_root: Optional[PathLike] = None) -> bool:
    target = _real(path)
    for root in public_roots(env, repo_root):
        if target == root or root in target.parents:
            return True
    return False


def resolve_mode(explicit: Optional[str], out_path: PathLike, env: Optional[Mapping[str, str]] = None,
                 repo_root: Optional[PathLike] = None) -> str:
    """explicit argument, else ``DIRECT_EXPORT_MODE``, else ``public`` for a public path, else ``private``."""
    chosen = explicit or (_env(env).get(ENV_EXPORT_MODE) or "").strip().lower() or None
    if chosen is not None:
        if chosen not in MODES:
            raise ValueError(f"export mode must be one of {', '.join(MODES)}")
        return chosen
    return MODE_PUBLIC if is_public_path(out_path, env, repo_root) else MODE_PRIVATE


def assert_may_write(path: PathLike, mode: str, env: Optional[Mapping[str, str]] = None,
                     repo_root: Optional[PathLike] = None) -> None:
    """Refuse a non-public export into a public path (the message names the path, never content)."""
    if mode not in MODES:
        raise ValueError(f"export mode must be one of {', '.join(MODES)}")
    if mode != MODE_PUBLIC and is_public_path(path, env, repo_root):
        raise PublicationError(
            f"refusing to write private export data to the public path {os.fspath(path)!r}: "
            f"public paths only take the metadata-only public mode ({ENV_EXPORT_MODE}=public)")


# --------------------------------------------------------------------------- #
# Scanning what is already there (used by doctor and the leak test)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Finding:
    path: str  # relative to the scanned root
    code: str  # machine readable reason; never carries file content


def _json_or_none(path: Path):
    try:
        if path.stat().st_size > MAX_SCAN_BYTES:
            return None
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None


def scan_public_paths(roots: Optional[Iterable[PathLike]] = None, *, env: Optional[Mapping[str, str]] = None,
                      repo_root: Optional[PathLike] = None, real_profile: bool = False,
                      terms: Sequence[str] = ()) -> list[Finding]:
    """Structural leak scan of the public paths.  Reports codes and relative paths only.

    * ``direct-coverage.json`` / ``direct-roles/*.json`` must match the public allow-lists
      (``non_allowlisted_field``); an old export that still carries verdicts is flagged;
    * the staging directory may only hold ``direct.db.enc`` (``plain_state_in_staging`` for a
      plain database next to a real profile, ``plain_state_with_passphrase`` for a plain database
      while a usable ``DIRECT_STATE_PASSPHRASE`` is set, whatever the profile, and
      ``unexpected_staging_file`` for anything else);
    * ``terms`` (optional, caller supplied) are searched for as raw text (``private_term``).
    """
    from direct.exporters import public as pub

    from direct.scheduler import state

    findings: list[Finding] = []
    passphrase = state.passphrase_usable(env)
    stage = _real(staging_dir(env, repo_root))
    scan_roots = [Path(r) for r in (roots if roots is not None else public_roots(env, repo_root))]
    lowered = [t.casefold() for t in terms if isinstance(t, str) and t.strip()]
    for root in scan_roots:
        if not root.is_dir():
            continue
        in_stage = _real(root) == stage
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = path.relative_to(root).as_posix()
            if lowered:
                try:
                    if path.stat().st_size <= MAX_SCAN_BYTES:
                        text = path.read_bytes().decode("utf-8", "ignore").casefold()
                        if any(t in text for t in lowered):
                            findings.append(Finding(rel, "private_term"))
                except OSError:
                    pass
            if in_stage:
                if path.name == STAGING_STATE_ENCRYPTED:
                    continue
                if path.name == STAGING_STATE_PLAIN:
                    if real_profile:
                        findings.append(Finding(rel, "plain_state_in_staging"))
                    if passphrase:
                        findings.append(Finding(rel, "plain_state_with_passphrase"))
                    continue
                if path.suffix == ".json" and path.name != STAGING_STATE_PLAIN:
                    findings.extend(_scan_public_json(path, rel, pub))
                    continue
                findings.append(Finding(rel, "unexpected_staging_file"))
                continue
            top = rel.split("/", 1)[0]
            if rel == PUBLIC_COVERAGE_NAME or top == PUBLIC_SHARDS_DIRNAME:
                if path.suffix == ".json":
                    findings.extend(_scan_public_json(path, rel, pub))
    return findings


def _scan_public_json(path: Path, rel: str, pub) -> list[Finding]:
    doc = _json_or_none(path)
    if doc is None:
        return []
    try:
        if path.name == PUBLIC_COVERAGE_NAME:
            pub.validate_public_coverage(doc)
        elif path.name == "index.json":
            pub.validate_public_index(doc)
        elif path.name.startswith("page-"):
            pub.validate_public_shard(doc)
    except PublicationError:
        return [Finding(rel, "non_allowlisted_field")]
    return []
