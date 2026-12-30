#!/usr/bin/env python3
"""JobScout on the command line.

    python backend/cli.py --db demo.db demo
    python backend/cli.py --db demo.db search "data engineer"

``--db`` goes before the command. Without it the DB_PATH variable names the
database, else it is backend/jobscout.db. Exit codes: 0 done, 1 the command
failed, 2 it was called wrongly.

Every app module is imported inside the function that needs it, so importing
this file does nothing and no module reads DB_PATH before it is set.
"""
import os
import sys

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BACKEND_DIR)

import argparse  # noqa: E402
import json  # noqa: E402
from contextlib import closing, contextmanager  # noqa: E402

DEFAULT_DB = os.path.join(BACKEND_DIR, "jobscout.db")


class _Refused(Exception):
    """The command will not do this to this database. The message says why."""


@contextmanager
def _environment(**values):
    """Set variables for the duration of a call. None leaves one as it is."""
    before = {name: os.environ.get(name) for name in values}
    os.environ.update({name: value for name, value in values.items() if value is not None})
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def _derive(conn) -> None:
    """Give new and changed postings their career field and skills.

    Progress goes to stderr, so stdout holds only the command's own output.
    """
    from search.derive import DERIVE_VERSION, derive_pending

    pending = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE derived_version IS NULL OR derived_version < ?",
        (DERIVE_VERSION,)).fetchone()[0]
    if pending:
        print(f"Preparing {_count(pending, 'posting')} for search...", file=sys.stderr)
        derive_pending(conn)


# --- commands ---------------------------------------------------------------

def _init(args, db: str) -> None:
    from storage.db import get_conn

    with closing(get_conn(db)) as conn:
        _derive(conn)
        total, active = conn.execute(
            "SELECT COUNT(*), coalesce(SUM(is_active = 1), 0) FROM jobs").fetchone()
    print(f"Database: {os.path.abspath(db)}")
    print(f"Schema version: {args.schema_version}")
    print(f"Postings: {total} ({active} open)")


def _holds_other_than_sample(conn) -> bool:
    """True when a stored posting is not one of the made-up sample postings."""
    from search.sample import DEFAULT_PATH

    with open(DEFAULT_PATH, encoding="utf-8") as fh:
        made_up = {posting["external_id"] for posting in json.load(fh)["postings"]}
    return any(row[0] not in made_up
               for row in conn.execute("SELECT external_id FROM jobs"))


def _demo(args, db: str) -> None:
    from search.sample import load_sample_corpus
    from storage.db import get_conn

    with closing(get_conn(db)) as conn:
        if _holds_other_than_sample(conn):
            raise _Refused(
                f"{db} holds postings that are not the sample ones; demo only fills "
                "a new or demo database, so name another with --db")
        load_sample_corpus(conn)
        _derive(conn)
        total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    print(f"Loaded {total} fictional sample postings. "
          "Results are labelled as sample data.")


# --- the program ------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cli.py",
        description="Search stored job postings from the terminal and keep them up to date.")
    parser.add_argument(
        "--db", default="",
        help="database file, before the command (default: DB_PATH, else backend/jobscout.db)")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, handler, summary: str):
        sub = commands.add_parser(name, help=summary, description=summary)
        sub.set_defaults(handler=handler)
        return sub

    command("init", _init, "create or upgrade the database and print what it holds")
    command("demo", _demo, "load made-up sample postings to try the search on")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        if args.command == "demo" and not (args.db or os.environ.get("DB_PATH")):
            parser.error("demo needs --db or DB_PATH, so made-up postings never go "
                         "into your own database")
    except SystemExit as stop:  # argparse has printed the help or the mistake
        return stop.code

    db = args.db or os.environ.get("DB_PATH") or DEFAULT_DB
    with _environment(DB_PATH=db):
        try:
            from storage.migrations import migrate

            os.makedirs(os.path.dirname(os.path.abspath(db)), exist_ok=True)
            args.schema_version = migrate(db)
            args.handler(args, db)
        except Exception as error:
            message = " ".join(str(error).split()) or type(error).__name__
            print(f"error: {message}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
