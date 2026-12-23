"""Workflow entry points for the protected state (``direct-sweep.yml``).

::

    python -m direct.safe.state_cli restore --db .direct-state/direct.db --staging .direct-staging --github-env "$GITHUB_ENV"
    python -m direct.safe.state_cli save    --db .direct-state/direct.db --staging .direct-staging --github-env "$GITHUB_ENV"

Whether a real profile is loaded is decided by :func:`direct.config.load_candidate`
(placeholder profile -> plain state is fine; anything else, or a profile that does not
load, is treated as real).  ``--github-env`` receives ``DIRECT_STATE_PROTECTION`` and
``DIRECT_STATE_UNPROTECTED`` (and, when persistence is off, ``DIRECT_STATE_UNPROTECTED_REASON``,
a fixed code such as ``passphrase_too_short``) so ``python -m direct alarms`` can raise ``state_unprotected``.
Only the mode and a value-free reason are printed.  A passphrase shorter than 16 characters is never
used to encrypt (see :func:`direct.scheduler.state.decide_protection`).
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Optional, Sequence

from direct.scheduler import state


def real_profile_loaded() -> bool:
    from direct.config import ConfigError, load_candidate

    try:
        return not load_candidate().is_example
    except ConfigError:
        return True  # an unreadable profile is assumed to be the real one: protect first


def _export(path: Optional[str], decision: state.StateProtection) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{state.ENV_STATE_PROTECTION}={decision.mode}\n")
        fh.write(f"{state.ENV_STATE_UNPROTECTED}={'true' if decision.unprotected else 'false'}\n")
        fh.write(f"{state.ENV_STATE_UNPROTECTED_REASON}={decision.code if decision.unprotected else ''}\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m direct.safe.state_cli", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    for name, text in (("restore", "turn the restored cache/artifact into the working database"),
                       ("save", "stage the state for the cache/artifact steps")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--db", required=True, help="working database file")
        p.add_argument("--staging", required=True, help="directory the cache and artifact steps save")
        p.add_argument("--github-env", default=os.environ.get("GITHUB_ENV"))
    args = parser.parse_args(argv)
    real = real_profile_loaded()
    decision = state.decide_protection(real)
    _export(args.github_env, decision)
    profile = "real profile" if real else "placeholder profile"
    if args.action == "restore":
        result = state.restore_state(args.staging, args.db, real_profile=real)
        print(f"state restore: {result.status} ({profile}; persistence: {decision.mode})")
        if result.status in ("decrypt_failed", "encrypted_no_passphrase"):
            print(f"  {result.detail}")
        if decision.unprotected:
            print(f"  state persistence is OFF: {decision.reason}")
        elif state.passphrase_problem():
            print(f"  note: {decision.reason}")
        return 0
    from direct.safe.statecrypt import StateCryptError

    try:
        decision = state.save_state(args.db, args.staging, real_profile=real)
    except StateCryptError as exc:
        print(f"state save: FAILED - {exc}", file=sys.stderr)
        return 1
    print(f"state save: persistence {decision.mode} ({profile})")
    if decision.unprotected:
        print(f"  nothing was saved: {decision.reason}")
    elif state.passphrase_problem():
        print(f"  note: {decision.reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
