"""The candidate profile from a CI secret (``DIRECT_CANDIDATE_JSON_B64``).

Scheduled GitHub runs have no gitignored ``candidate.local.json``.  A repository
secret holds the profile instead: the base64 of the same JSON file.

* :func:`candidate_from_secret` decodes and validates it **in memory** (what
  :func:`direct.config.load_candidate` uses);
* :func:`materialize` writes it to a runtime temp file (directory ``0700``, file
  ``0600``, never inside a public path) for child processes that expect a path;
  the workflow exports that path as ``DIRECT_CANDIDATE_PATH`` through
  ``$GITHUB_ENV``, so the secret itself is exposed to one step only.

Nothing here prints, logs or raises with the value: errors name the variable,
the key path and the expected type, like every other candidate error (R5).
GitHub's secret masking does not cover *derived* values, so no derived value is
ever printed either.

Command line (run from ``backend/``)::

    python -m direct.safe.secret_profile materialize --github-env "$GITHUB_ENV"
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Mapping, Optional, Sequence

ENV_CANDIDATE_JSON_B64 = "DIRECT_CANDIDATE_JSON_B64"
ENV_CANDIDATE_PATH = "DIRECT_CANDIDATE_PATH"
ENV_REAL_PROFILE = "DIRECT_REAL_PROFILE"
SOURCE_LABEL = f"secret:{ENV_CANDIDATE_JSON_B64}"
FILE_NAME = "candidate.json"
MAX_SECRET_BYTES = 1024 * 1024


def _config_error(message: str):
    from direct.config import ConfigError

    return ConfigError(f"{ENV_CANDIDATE_JSON_B64}: {message}")


def secret_value(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The raw secret, or ``None`` when unset or blank (GitHub passes "" for a missing secret)."""
    value = (os.environ if env is None else env).get(ENV_CANDIDATE_JSON_B64)
    if value is None or not value.strip():
        return None
    return value


def decode_secret(value: str) -> dict:
    """base64 -> JSON object.  Raises ``ConfigError`` without echoing any part of ``value``."""
    compact = re.sub(r"\s+", "", value)
    if len(compact) > MAX_SECRET_BYTES * 2:
        raise _config_error("the secret is larger than 1 MB")
    try:
        raw = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        raise _config_error("not valid base64 (encode the profile file with `base64 -w0 candidate.local.json`)") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _config_error("the decoded secret is not UTF-8 JSON") from None
    if not isinstance(data, dict):
        raise _config_error("the decoded secret must be a JSON object")
    return data


def candidate_from_secret(env: Optional[Mapping[str, str]] = None):
    """The validated :class:`~direct.config.Candidate` from the secret, or ``None`` when it is unset."""
    value = secret_value(env)
    if value is None:
        return None
    from direct.config import candidate_from_dict

    return candidate_from_dict(decode_secret(value), source=SOURCE_LABEL, is_example=False)


def _write_private_file(directory: Path, data: bytes) -> Path:
    path = directory / FILE_NAME
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def materialize(env: Optional[Mapping[str, str]] = None, dest_dir: Optional[os.PathLike] = None) -> Optional[Path]:
    """Validate the secret and write it to a 0600 temp file; ``None`` when no secret is set.

    ``dest_dir`` defaults to a fresh ``0700`` directory under ``$RUNNER_TEMP`` (else the
    system temp dir).  A destination inside a public path (``frontend/public`` or the
    artifact staging directory) is refused.  The profile is validated first, so a bad
    secret leaves no file behind.
    """
    value = secret_value(env)
    if value is None:
        return None
    from direct.config import candidate_from_dict
    from direct.safe import guard

    data = decode_secret(value)
    candidate_from_dict(data, source=SOURCE_LABEL)  # validate (ConfigError names keys, never values)
    if dest_dir is not None:
        guard.assert_may_write(dest_dir, guard.MODE_PRIVATE)
        directory = Path(dest_dir)
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
    else:
        base = (os.environ if env is None else env).get("RUNNER_TEMP") or None
        directory = Path(tempfile.mkdtemp(prefix="direct-candidate-", dir=base))
        guard.assert_may_write(directory, guard.MODE_PRIVATE)
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return _write_private_file(directory, payload)


def cleanup(path: Optional[os.PathLike]) -> None:
    """Delete a materialized file and the temp directory made for it."""
    if not path:
        return
    p = Path(path)
    try:
        p.unlink()
    except OSError:
        pass
    if p.parent.name.startswith("direct-candidate-"):
        shutil.rmtree(p.parent, ignore_errors=True)


def _write_github_env(path: str, values: Mapping[str, str]) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            fh.write(f"{key}={value}\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m direct.safe.secret_profile", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    mat = sub.add_parser("materialize", help="decode the secret to a 0600 temp file and export its path")
    mat.add_argument("--github-env", default=os.environ.get("GITHUB_ENV"), help="file to append KEY=VALUE lines to")
    mat.add_argument("--dir", metavar="DIR", help="destination directory (default: a fresh 0700 temp dir)")
    args = parser.parse_args(argv)
    try:
        path = materialize(dest_dir=args.dir)
    except Exception as exc:  # noqa: BLE001 - ConfigError / PublicationError messages are value-free by design
        print(f"candidate secret: FAILED - {exc}", file=sys.stderr)
        return 1
    if path is None:
        print(f"no candidate secret ({ENV_CANDIDATE_JSON_B64} is unset or empty): the placeholder profile is used")
        return 0
    if args.github_env:
        _write_github_env(args.github_env, {ENV_CANDIDATE_PATH: str(path), ENV_REAL_PROFILE: "true"})
    print("candidate profile materialized (file mode 0600)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
