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
import logging  # noqa: E402
from contextlib import closing, contextmanager  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

DEFAULT_DB = os.path.join(BACKEND_DIR, "jobscout.db")
MAX_TARGET_CHARS = 300
NO_DESCRIPTIONS = ("The public corpus has no job descriptions; run "
                   "`python backend/cli.py scrape` to fetch them for the postings "
                   "you care about.")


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


def _count(number: int, noun: str, plural: str = "") -> str:
    return f"{number} {noun if number == 1 else plural or noun + 's'}"


def _line(value) -> str:
    """Text from a board or a snapshot, safe to print: one line, no control codes."""
    kept = "".join(c for c in str(value or "") if c.isprintable() or c.isspace())
    return " ".join(kept.split())


def _whole_number(minimum: int):
    """An argparse type: a whole number of at least `minimum`."""
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a whole number: {text}") from None
        if value < minimum:
            raise argparse.ArgumentTypeError(f"must be {minimum} or more")
        return value

    return parse


def _name(text: str) -> str:
    """An argparse type: a job id or a company name."""
    text = text.strip()
    if not 0 < len(text) <= MAX_TARGET_CHARS:
        raise argparse.ArgumentTypeError(f"must be 1 to {MAX_TARGET_CHARS} characters")
    return text


def _derive(conn, *, refresh: bool = False) -> None:
    """Give new and changed postings their career field and skills.

    With `refresh` the skill counts are redone even when no posting is pending,
    because postings may have closed. Progress goes to stderr, so stdout holds
    only the command's own output.
    """
    from search.derive import DERIVE_VERSION, derive_pending

    pending = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE derived_version IS NULL OR derived_version < ?",
        (DERIVE_VERSION,)).fetchone()[0]
    if pending:
        print(f"Preparing {_count(pending, 'posting')} for search...", file=sys.stderr)
    if pending or refresh:
        derive_pending(conn)


def _refuse_sample(conn, db: str) -> None:
    """Keep real postings out of a database that holds the made-up ones."""
    from storage.db import meta_get

    if meta_get(conn, "corpus_source") == "sample":
        raise _Refused(f"{db} holds the made-up sample postings; name another "
                       "database with --db for real ones")


@contextmanager
def _progress_on_stderr():
    """Show the scraper's progress lines on stderr for the duration of a call."""
    handler = logging.StreamHandler(sys.stderr)
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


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


# Score parts, named for a reader.
_PART_LABELS = {"lex": "words", "skill_cov": "skills", "title_fit": "title",
                "sem": "meaning", "domain": "field", "freshness": "freshness",
                "company": "company"}


def _source_line(corpus) -> str:
    if corpus.sample:
        source = "sample data (made-up postings)"
    elif corpus.source == "sync":
        source = f"synced corpus dated {_line(corpus.generated_at) or 'unknown'}"
    else:
        source = "local database"
    return (f"Source: {source}, {_count(corpus.postings_active, 'open posting')} "
            f"from {_count(corpus.companies, 'company', 'companies')}")


def _print_results(response) -> None:
    print(_source_line(response.corpus))
    if response.results:
        print(f"{len(response.results)} of {response.total_candidates} matches. "
              "Each score is the sum of its parts before rounding.")
    else:
        print("No postings match.")
        if not response.corpus.postings_active:
            print("No open postings are stored: run `python backend/cli.py scrape`, "
                  "or try `demo` on a new --db.")
    for rank, result in enumerate(response.results, 1):
        job = result.job
        parts = " + ".join(f"{_PART_LABELS[key]} {weight * result.components[key]:.2f}"
                           for key, weight in response.weights.items())
        url = f" | {_line(job.url)}" if job.url else ""
        print()
        print(f"{rank:>2}. {result.score:.2f}  {_line(job.title)}")
        print(f"    {_line(job.company)} | {_line(job.location) or 'location not given'}")
        print(f"    parts: {parts}")
        print(f"    id {_line(job.external_id)}{url}")
    if response.notes:
        print()
        for note in response.notes:
            print(f"Note: {note}")


def _search(args, db: str) -> None:
    from core import private
    from search.models import SearchRequest
    from search.service import search
    from storage.db import get_conn

    request = SearchRequest.from_query_args({
        "q": args.text, "location": args.location, "remote": "1" if args.remote else None,
        "posted_within_days": args.posted_within, "limit": args.limit})
    with closing(get_conn(db)) as conn:
        _derive(conn)
        # The private postings are stored only on the owner's own machine.
        response = search(conn, request, include_private=private.collect_private())
    if args.json:
        print(json.dumps(response.to_dict(), indent=2))
    else:
        _print_results(response)


def _print_stats(stats: dict) -> None:
    for key, value in stats.items():
        if isinstance(value, dict):
            value = ", ".join(f"{name} {took}s" for name, took in value.items()) or "none"
        elif isinstance(value, list):
            value = ", ".join(value) or "none"
        print(f"{key}: {value}")


def _scrape(args, db: str) -> None:
    from core import private
    from core.scrape_orchestrator import run_private_scrape, run_scrape
    from storage.db import get_conn

    only = ",".join(args.company) if args.company else None
    # "full" rotates the lower tiers, which could skip the very company asked for.
    mode = args.mode or ("all" if only else "full")
    with closing(get_conn(db)) as conn:
        _refuse_sample(conn, db)
        with _environment(SCRAPE_BROWSER="1" if args.browser else None, SCRAPE_ONLY=only):
            with _progress_on_stderr():
                stats = run_scrape(conn, mode=mode)
                if private.collect_private():
                    owner = run_private_scrape(conn)
                    print(f"Private companies: read {_count(owner['companies'], 'board')}, "
                          f"{_count(owner['found'], 'posting')}, "
                          f"{owner['unread']} not read in full.", file=sys.stderr)
                else:
                    for name in filter(private.is_private, args.company or ()):
                        print(f"{_line(name)} is private and was not read. Set "
                              "COLLECT_PRIVATE=1 to read it.", file=sys.stderr)
        _derive(conn, refresh=True)
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        _print_stats(stats)


_DONE = {"hide": ("Hidden", "Unhidden", "hidden"), "pin": ("Pinned", "Unpinned", "pinned")}


def _feedback(args, db: str) -> None:
    from storage.db import get_conn

    # A pin is always on a company.
    kind = "company" if args.company or args.action == "pin" else "job"
    row = (args.action, kind, args.target)
    with closing(get_conn(db)) as conn, conn:
        if args.undo:
            found = conn.execute(
                "DELETE FROM user_feedback WHERE user_id = 'legacy' AND action = ? "
                "AND target_kind = ? AND target = ?", row).rowcount
        else:
            conn.execute(
                "INSERT OR IGNORE INTO user_feedback "
                "(user_id, action, target_kind, target, created_at) "
                "VALUES ('legacy', ?, ?, ?, ?)",
                (*row, datetime.now(timezone.utc).isoformat()))
    done, undone, state = _DONE[args.action]
    if not args.undo:
        print(f"{done} {kind} {args.target}")
    elif found:
        print(f"{undone} {kind} {args.target}")
    else:
        print(f"{kind.capitalize()} {args.target} was not {state}")


def _sync(args, db: str) -> None:
    from core.ingest import optimize_fts
    from storage import corpus
    from storage.db import get_conn, meta_get

    with closing(get_conn(db)) as conn:
        _refuse_sample(conn, db)
        stats = corpus.import_corpus(conn, args.from_file, args.sha256)
        _derive(conn)
        with conn:
            optimize_fts(conn)
        generated = meta_get(conn, "corpus_generated_at")
    print(f"Synced: {stats.inserted} new, {stats.updated} updated, "
          f"{stats.unchanged} unchanged.")
    print(f"Corpus date: {_line(generated) or 'unknown'}")
    print(NO_DESCRIPTIONS)


def _corpus_export(args, db: str) -> None:
    from storage import corpus

    manifest = corpus.export_corpus(db, args.out)
    print(f"Wrote {os.path.join(args.out, manifest.asset)} and manifest.json")
    print(f"{_count(manifest.postings_total, 'posting')} ({manifest.postings_active} open) "
          f"from {_count(manifest.companies, 'company', 'companies')}, "
          "without descriptions or personal data.")
    print(f"sha256: {manifest.sha256}")


def _corpus_check(args, db: str) -> None:
    from storage import corpus
    from storage.db import get_conn

    with closing(get_conn(db)) as conn:
        warnings = corpus.check_corpus(conn)
    for warning in warnings:
        print(f"Warning: {_line(warning)}")
    if not warnings:
        print("No warnings.")


# --- the program ------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cli.py",
        description="Search stored job postings from the terminal and keep them up to date.")
    parser.add_argument(
        "--db", default="",
        help="database file, before the command (default: DB_PATH, else backend/jobscout.db)")
    # A command may set these: it reads a database that must already be there,
    # or it only reads one and leaves its schema as it is.
    parser.set_defaults(needs_file=False, migrates=True)
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, handler, summary: str, to=commands, **defaults):
        sub = to.add_parser(name, help=summary, description=summary)
        if handler:
            sub.set_defaults(handler=handler, **defaults)
        return sub

    command("init", _init, "create or upgrade the database and print what it holds")
    command("demo", _demo, "load made-up sample postings to try the search on")

    search = command("search", _search, "search the stored postings")
    search.add_argument("text", metavar="TEXT", help='what to look for, such as "data engineer"')
    search.add_argument("--location", help="only locations that contain this text")
    search.add_argument("--remote", action="store_true", help="only remote postings")
    search.add_argument("--posted-within", type=_whole_number(0), metavar="N",
                        help="only postings published in the last N days")
    search.add_argument("--limit", type=_whole_number(1), metavar="N",
                        help="how many to show (default 20, at most 100)")
    search.add_argument("--json", action="store_true", help="print the full response as JSON")

    scrape = command("scrape", _scrape, "read the company career pages and store the postings")
    scrape.add_argument("--mode", choices=("fast", "full", "all"),
                        help="the priority tiers, those due this cycle, or every "
                             "company (default: full, or all with --company)")
    scrape.add_argument("--browser", action="store_true",
                        help="also read the pages that need a browser (Playwright)")
    scrape.add_argument("--company", nargs="+", action="extend", metavar="NAME", type=_name,
                        help="only these companies, named or formerly named as in "
                             "config/companies.py")
    scrape.add_argument("--json", action="store_true", help="print the run stats as JSON")

    feedback = command("feedback", _feedback,
                       "hide a job or company from search, or pin a company")
    feedback.add_argument("action", choices=("hide", "pin"),
                          help="pin is stored but search does not use it yet")
    feedback.add_argument("target", metavar="TARGET", type=_name,
                          help="a job id as search shows it; a company name for pin "
                               "or --company, spelled as search shows it")
    feedback.add_argument("--company", action="store_true",
                          help="TARGET is a company name")
    feedback.add_argument("--undo", action="store_true", help="take it back")

    sync = command("sync", _sync, "merge a corpus snapshot file into the database")
    sync.add_argument("--from-file", required=True, metavar="PATH",
                      help="the .db.xz snapshot (downloading one is not built yet)")
    sync.add_argument("--sha256", metavar="HEX",
                      help="refuse the file unless this is its sha256")

    corpus = command("corpus", None, "make a shareable snapshot, or check the counts")
    actions = corpus.add_subparsers(dest="action", required=True, metavar="ACTION")
    export = command("export", _corpus_export,
                     "write the public fields of the postings to a snapshot file",
                     to=actions, needs_file=True, migrates=False)
    export.add_argument("--out", required=True, metavar="DIR",
                        help="folder for the snapshot and manifest.json")
    command("check", _corpus_check,
            "warn when a board type has under half its usual postings today "
            "(run it after a scrape)", to=actions, needs_file=True)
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
            if args.needs_file and not os.path.isfile(db):
                raise _Refused(f"there is no database at {db}")
            if args.migrates:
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
