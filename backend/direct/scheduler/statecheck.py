"""State persistence helpers for the scheduled sweep (used by ``.github/workflows/direct-sweep.yml``).

``direct.db`` carries the ``first_seen_at`` history.  Runner disks are
ephemeral, so the workflow restores the file at the start of a run and saves it
at the end.  If the restore silently fails, a fresh database is created, every
role looks "first seen now" and the freshness ranking lies.  This module makes
that failure LOUD:

* ``check``    after the restore steps: verify the file is a usable direct.db with at
               least one recorded run, then export ``DIRECT_STATE_RESTORED=true|false``
               (and ``DIRECT_STATE_DETAIL``) to ``$GITHUB_ENV`` so ``python -m direct
               alarms`` raises the ``state_not_restored`` alarm.
* ``finalize`` before the save steps: fold the WAL into the main file so a single
               file is a complete snapshot.

``--bootstrap`` marks the very first run (nothing can exist yet), where a missing
state is expected and must not alarm.  Nothing here prints database content: only
counts and file-level facts reach the (public) CI log.

Run from ``backend/``::

    python -m direct.scheduler.statecheck check --db direct/direct.db --github-env "$GITHUB_ENV"
    python -m direct.scheduler.statecheck finalize --db direct/direct.db
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from dataclasses import dataclass
from typing import Optional, Sequence


@dataclass
class StateReport:
    restored: bool
    detail: str
    runs: int = 0
    roles: int = 0
    bootstrap: bool = False


def inspect_state(path: str, *, bootstrap: bool = False) -> StateReport:
    """Is ``path`` a restored, usable direct.db?  Never raises."""
    if not os.path.isfile(path):
        return _missing("no database file was restored", bootstrap)
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return _missing(f"database could not be opened ({type(exc).__name__})", bootstrap)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return _missing("restored database failed the integrity check", bootstrap)
        runs = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        roles = conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0]
    except sqlite3.Error as exc:
        return _missing(f"restored file is not a direct.db ({type(exc).__name__})", bootstrap)
    finally:
        conn.close()
    if runs < 1:
        return _missing("restored database holds no recorded sweep", bootstrap, runs, roles)
    return StateReport(True, f"restored {roles} roles and {runs} runs", runs, roles)


def _missing(why: str, bootstrap: bool, runs: int = 0, roles: int = 0) -> StateReport:
    if bootstrap:
        return StateReport(True, f"bootstrap run (expected): {why}", runs, roles, True)
    return StateReport(False, why + "; a fresh database is used, first_seen_at history restarts", runs, roles)


def finalize(path: str) -> bool:
    """Checkpoint the WAL into the main file (True when it was done)."""
    if not os.path.isfile(path):
        return False
    try:
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return True


def _write_env(path: str, report: StateReport) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"DIRECT_STATE_RESTORED={'true' if report.restored else 'false'}\n")
        fh.write(f"DIRECT_STATE_DETAIL={report.detail}\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m direct.scheduler.statecheck", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    chk = sub.add_parser("check", help="verify the restored database and export DIRECT_STATE_RESTORED")
    chk.add_argument("--db", required=True)
    chk.add_argument("--bootstrap", action="store_true", help="first ever run: a missing state is expected")
    chk.add_argument("--github-env", default=os.environ.get("GITHUB_ENV"), help="file to append KEY=VALUE lines to")
    fin = sub.add_parser("finalize", help="checkpoint the WAL before saving the file")
    fin.add_argument("--db", required=True)
    args = parser.parse_args(argv)
    if args.action == "finalize":
        ok = finalize(args.db)
        print("state: " + ("WAL checkpointed" if ok else "nothing to finalize"))
        return 0
    report = inspect_state(args.db, bootstrap=args.bootstrap)
    print(f"state: restored={str(report.restored).lower()} ({report.detail})")
    if args.github_env:
        _write_env(args.github_env, report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
