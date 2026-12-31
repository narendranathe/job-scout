"""Private companies: read for the owner only, never published.

Their sites allow the job lists to be read but restrict republishing them. An
entry of config/companies.py says so with ``"private": True``. The rules:

* They are read only where COLLECT_PRIVATE is on: the owner's API server or a
  local command line. Never in GitHub Actions, whose logs and saved database
  are public.
* Nothing public includes their rows: the job feed and its counts, the picker
  lists, the corpus snapshot, alerts and the direct-sourcing exports.
* A run whose database is public removes rows stored before the company became
  private (purge).
* Only the owner's route (routes/private_routes.py) serves their postings.

Which company is private is read from config/companies.py by name, so a row is
covered whichever scraper stored it.
"""
import logging
import os
import sqlite3

from config import companies as registry

log = logging.getLogger(__name__)

_ON = ("1", "true", "yes")
_CAUGHT_UP = "caught_up:"  # core.ingest.caught_up_key


def database_is_published() -> bool:
    """True in the scheduled GitHub run, which uploads its database. Only there
    are stored private postings removed."""
    return os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true"


def collect_private() -> bool:
    """True where private companies may be read. Off unless switched on."""
    if os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true":
        return False
    return os.environ.get("COLLECT_PRIVATE", "").strip().lower() in _ON


def _key(name) -> str:
    return str(name or "").strip().casefold()


def private_names() -> frozenset[str]:
    """Every private company's name and former names, ready to compare."""
    return frozenset(
        _key(name)
        for company in registry.COMPANIES if company.get("private")
        for name in (company["name"], *company.get("former_names", ())))


def is_private(name) -> bool:
    return _key(name) in private_names()


def register(conn: sqlite3.Connection) -> None:
    """Make private_company(name) available to SQL on `conn`."""
    names = private_names()
    conn.create_function("private_company", 1, lambda name: int(_key(name) in names))


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone() is not None


def purge(conn: sqlite3.Connection) -> int:
    """Remove every stored row of a private company from `conn`'s database.

    For a database that is published. The file is rewritten afterwards, so that
    no deleted text stays in its free pages or its search index. The owner's
    tracker is left alone. Commits. Returns the number of postings removed.
    """
    register(conn)
    conn.commit()
    mine = "SELECT id FROM jobs WHERE private_company(company)"
    for table in ("job_family", "job_skill"):
        conn.execute(f"DELETE FROM {table} WHERE job_id IN ({mine})")
    postings = conn.execute("DELETE FROM jobs WHERE private_company(company)").rowcount
    other = conn.execute("DELETE FROM company_daily WHERE private_company(company)").rowcount
    other += conn.execute(
        "DELETE FROM meta WHERE key LIKE ? AND private_company(substr(key, ?))",
        (_CAUGHT_UP + "%", len(_CAUGHT_UP) + 1)).rowcount
    conn.commit()
    if not postings and not other:
        return 0
    if postings and _has_table(conn, "jobs_fts"):
        # A delete only marks entries in the index; building it again drops them.
        conn.execute("INSERT INTO jobs_fts(jobs_fts) VALUES('rebuild')")
        conn.commit()
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    log.info("Removed %d stored postings of private companies", postings)
    return postings
