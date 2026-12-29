"""``python -m direct init``: create ``candidate.local.json`` interactively.

* Sensitive answers (visa need, compensation, every skill list) are read with
  :func:`getpass.getpass`, so they are not echoed by the terminal; the rest uses ``input``.
* Nothing the user typed is printed back: errors name the question and the
  allowed set, never the answer.  No logging happens here at all.
* The file is created with mode ``0600`` (``O_EXCL`` for a new file, a ``0600``
  temp file moved into place for ``--force``), never inside a public path, and
  only after the whole profile validated; an interrupted or invalid run leaves
  nothing behind.
* Questions start from the tracked placeholder profile's *structure* (reject
  terms, refusal phrases ...) and never prefill an answer from an existing file.
"""

from __future__ import annotations

import copy
import getpass
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Union

MAX_ATTEMPTS = 3


class FieldError(ValueError):
    """A rejected answer.  The message never contains the answer."""


class InitAborted(RuntimeError):
    """The run was abandoned (too many bad answers); nothing was written."""


@dataclass(frozen=True)
class Field:
    key: str  # dotted path into the candidate JSON
    prompt: str
    kind: str  # list | level | bool | number | currency | path
    sensitive: bool = False
    default: Optional[str] = None
    required: bool = False


FIELDS: tuple[Field, ...] = (
    Field("lane_titles", "Target job titles, comma separated: ", "list", required=True),
    Field("seniority.min", "Lowest seniority [senior]: ", "level", default="senior"),
    Field("seniority.max", "Highest seniority [staff]: ", "level", default="staff"),
    Field("locations.allow_countries", "Countries you can work in, comma separated [US]: ", "list", default="US"),
    Field("locations.allow_remote", "Accept remote roles? (y/n) [y]: ", "bool", default="y"),
    Field("locations.relocate", "Willing to relocate? (y/n) [n]: ", "bool", default="n"),
    Field("work_authorization.needs_sponsorship", "Need visa sponsorship? (y/n, hidden) [n]: ", "bool", True, default="n"),
    Field("comp.target", "Target compensation, a number (hidden, blank to skip): ", "number", True),
    Field("comp.relaxed_floor", "Lowest acceptable compensation (hidden, blank to skip): ", "number", True),
    Field("comp.currency", "Compensation currency [USD]: ", "currency", default="USD"),
    Field("skills.claimed", "Skills you claim, comma separated (hidden): ", "list", True),
    Field("skills.in_progress", "Skills in progress, comma separated (hidden, blank to skip): ", "list", True),
    Field("skills.never_claim", "Skills you never claim, comma separated (hidden, blank to skip): ", "list", True),
    Field("skills.hard_gaps", "Skills you do not have, comma separated (hidden, blank to skip): ", "list", True),
    Field("profile_text_path", "Path to your resume text file (plain text, blank to skip): ", "path"),
    Field("registry_path", "Path to your applied-jobs registry file (blank to skip): ", "path"),
    Field("notion_snapshot_path", "Path to your Notion applications export (blank to skip): ", "path"),
)


class Reader:
    """Reads one answer; ``ask`` uses getpass for sensitive fields."""

    def ask(self, field: Field) -> str:
        if field.sensitive:
            return getpass.getpass(field.prompt)
        return input(field.prompt)


def default_reader() -> Reader:
    return Reader()


# --------------------------------------------------------------------------- #
# answer parsing (messages are value-free)
# --------------------------------------------------------------------------- #


def _parse(field: Field, raw: str) -> Any:
    text = raw.strip()
    if not text and field.default is not None:
        text = field.default
    if not text:
        if field.required:
            raise FieldError("an answer is required")
        return None
    if field.kind == "list":
        items = [p.strip() for p in text.split(",") if p.strip()]
        return list(dict.fromkeys(items))
    if field.kind == "level":
        from direct.config import LEVELS

        if text.lower() not in LEVELS:
            raise FieldError(f"not one of {', '.join(LEVELS)}")
        return text.lower()
    if field.kind == "bool":
        low = text.lower()
        if low in ("y", "yes", "true", "1"):
            return True
        if low in ("n", "no", "false", "0"):
            return False
        raise FieldError("answer y or n")
    if field.kind == "number":
        try:
            value = float(text.replace(",", "").replace("_", ""))
        except ValueError:
            raise FieldError("not a number") from None
        if value != value or value in (float("inf"), float("-inf")) or value < 0:
            raise FieldError("not a non-negative number")
        return int(value) if value == int(value) else value
    if field.kind == "currency":
        if not re.fullmatch(r"[A-Za-z]{3}", text):
            raise FieldError("expected a 3-letter currency code")
        return text.upper()
    return text  # path


def _set(data: dict, dotted: str, value: Any) -> None:
    target = data
    parts = dotted.split(".")
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = value


def build_profile(reader: Reader, out=None) -> dict:
    """Ask every question; returns the profile dict (not yet validated as a whole)."""
    out = out or sys.stdout
    from direct.config import EXAMPLE_CANDIDATE_PATH

    data = json.loads(EXAMPLE_CANDIDATE_PATH.read_text("utf-8"))
    data.pop("_comment", None)
    data["skills"] = {"claimed": [], "in_progress": [], "never_claim": [], "hard_gaps": [], "hard_gap_required_threshold": 1}
    data["comp"] = {**data.get("comp", {}), "target": None, "relaxed_floor": None}
    data["seniority"] = {**data.get("seniority", {})}
    for fld in FIELDS:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            raw = reader.ask(fld)
            try:
                value = _parse(fld, raw or "")
                break
            except FieldError as exc:
                print(f"  invalid answer ({exc}); {MAX_ATTEMPTS - attempt} attempt(s) left", file=out)
        else:
            raise InitAborted("too many invalid answers")
        if fld.kind == "list" and value is None:
            value = []
        _set(data, fld.key, value)
    return data


# --------------------------------------------------------------------------- #
# writing
# --------------------------------------------------------------------------- #


def write_private(path: Path, payload: bytes, force: bool) -> None:
    """Create ``path`` with mode 0600; replace an existing file only when ``force``."""
    if path.exists() and not force:
        raise FileExistsError
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
        except BaseException:
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
        return
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def run_init(out_path: Union[str, os.PathLike, None] = None, *, reader: Optional[Reader] = None, force: bool = False,
             out=None, err=None) -> int:
    """Interactive profile creation.  Exit codes: 0 written, 1 refused or invalid, 130 interrupted."""
    from direct import config
    from direct.config import ConfigError, candidate_from_dict
    from direct.safe import guard

    out = out or sys.stdout  # resolved per call so redirected streams (and tests) see the output
    err = err or sys.stderr
    path = Path(out_path) if out_path is not None else Path(config.LOCAL_CANDIDATE_PATH)
    try:
        guard.assert_may_write(path, guard.MODE_PRIVATE)
    except guard.PublicationError as exc:
        print(f"init: {exc}", file=err)
        return 1
    if path.exists() and not force:
        print("init: the profile file already exists; pass --force to replace it (nothing was changed)", file=err)
        return 1
    if not path.parent.is_dir():
        print("init: the destination directory does not exist", file=err)
        return 1
    reader = reader or default_reader()
    print("Creating your candidate profile. Hidden questions are not echoed and nothing you type is printed back.", file=out)
    try:
        data = build_profile(reader, out)
        candidate_from_dict(copy.deepcopy(data), source="answers")
    except (KeyboardInterrupt, EOFError) as exc:
        print("\ninit: cancelled; nothing was written", file=err)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1
    except InitAborted as exc:
        print(f"init: {exc}; nothing was written", file=err)
        return 1
    except ConfigError as exc:
        print(f"init: the profile is not valid - {exc}; nothing was written", file=err)
        return 1
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        write_private(path, payload, force)
    except FileExistsError:
        print("init: the profile file appeared meanwhile; nothing was changed", file=err)
        return 1
    except OSError as exc:
        print(f"init: the profile could not be written ({type(exc).__name__})", file=err)
        return 1
    print("Profile written (file mode 0600). Next: python -m direct doctor", file=out)
    return 0
