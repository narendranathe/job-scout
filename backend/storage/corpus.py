"""A shareable snapshot of the public posting corpus.

A snapshot is an xz-compressed SQLite file with posting metadata and derived
fields. It holds no description text, no error text and nothing about the person
running JobScout. The export writes a new database and copies into it only the
tables and columns named here, so anything added to the schema later stays out
until it is listed.

Nothing in this module uses the network.
"""
from __future__ import annotations

import hashlib
import json
import lzma
import os
import shutil
import sqlite3
import tempfile
import tomllib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from search.derive import derive_pending
from storage.db import get_conn, meta_get, meta_set
from storage.migrations import migrate

FORMAT = "jobscout-corpus"
NOTICE = (
    "Postings belong to their employers. To ask for a posting or a company to be "
    "left out, open an issue in the repository that published this file."
)
# Never published.
PERSONAL_TABLES = ("user_profile", "applications", "resume_versions",
                   "resume_edge", "resume_node", "user_feedback")
DERIVED_TABLES = ("skill_df",)  # left out of a snapshot
PUBLISHED_DERIVED_TABLES = ("job_family", "job_skill")
PUBLISHED_JOB_COLUMNS = (
    "id", "external_id", "title", "company", "location", "department", "url", "ats",
    "is_remote", "posted_at", "salary_min", "salary_max", "first_seen_at",
    "last_seen_at", "is_active", "closed_at", "cycles_missing", "ats_published_at",
    "norm_title", "seniority", "is_manager", "derived_version",
)
EXCLUSIONS_PATH = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir, "config", "corpus_exclusions.toml"))

_DERIVED_COLUMNS = dict(zip(PUBLISHED_DERIVED_TABLES, (("family", "weight"), ("skill", "kind"))))
# company_daily.error is not listed: it stays NULL in a snapshot.
_DAY_COLUMNS = ("company", "day", "ats", "fetch_status", "postings_seen",
                "new_count", "closed_count", "active_count")

_SNAPSHOT_SCHEMA = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY,
    external_id TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT DEFAULT '',
    department TEXT DEFAULT '',
    url TEXT DEFAULT '',
    ats TEXT DEFAULT '',
    is_remote INTEGER DEFAULT 0,
    posted_at TEXT DEFAULT '',
    salary_min INTEGER DEFAULT 0,
    salary_max INTEGER DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    is_active INTEGER DEFAULT 1,
    closed_at TEXT,
    cycles_missing INTEGER DEFAULT 0,
    ats_published_at TEXT,
    norm_title TEXT DEFAULT '',
    seniority INTEGER,
    is_manager INTEGER DEFAULT 0,
    derived_version INTEGER
);
CREATE TABLE job_family (
    job_id INTEGER NOT NULL,
    family TEXT NOT NULL,
    weight REAL NOT NULL,
    PRIMARY KEY (job_id, family)
);
CREATE TABLE job_skill (
    job_id INTEGER NOT NULL,
    skill TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (job_id, skill)
);
CREATE TABLE company_daily (
    company TEXT NOT NULL,
    day TEXT NOT NULL,
    ats TEXT NOT NULL DEFAULT '',
    fetch_status TEXT NOT NULL,
    postings_seen INTEGER NOT NULL DEFAULT 0,
    new_count INTEGER NOT NULL DEFAULT 0,
    closed_count INTEGER NOT NULL DEFAULT 0,
    active_count INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    PRIMARY KEY (company, day)
);
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@dataclass
class Manifest:
    """What manifest.json says about one snapshot."""

    format: str
    schema_version: int
    generated_at: str
    asset: str
    sha256: str
    bytes: int
    postings_total: int
    postings_active: int
    companies: int  # companies with at least one active posting
    taxonomy_version: int
    notice: str


def load_exclusions(path: str | None = None) -> tuple[set[str], set[str]]:
    """The takedown list as (external_ids, lower-cased company names).

    A missing file gives two empty sets. A file that does not say what it seems
    to raises ValueError, so a typing mistake cannot publish a listed posting.
    """
    try:
        with open(EXCLUSIONS_PATH if path is None else path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        return set(), set()
    keys = ("external_ids", "companies")
    unknown = sorted(set(data) - set(keys))
    if unknown:
        raise ValueError(f"unknown keys in the exclusions file: {', '.join(unknown)}")
    for key in keys:
        value = data.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"exclusions: {key} must be a list of strings")
    return (set(data.get("external_ids", [])),
            {name.strip().lower() for name in data.get("companies", [])})


def export_corpus(src_db: str, out_dir: str, now: datetime | None = None,
                  exclusions_path: str | None = None) -> Manifest:
    """Write a snapshot of `src_db` and its manifest.json into `out_dir`.

    `src_db` is only read. Raises ValueError for a database holding the sample
    corpus or one that is not JobScout's.
    """
    external_ids, companies = load_exclusions(exclusions_path)
    if not os.path.isfile(src_db):
        raise FileNotFoundError(f"no database at {src_db}")
    now = now or datetime.now(timezone.utc)
    now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    generated_at = now.isoformat()
    asset = f"jobscout-corpus-{now:%Y%m%dT%H%M%SZ}.db.xz"
    path = os.path.join(out_dir, asset)

    # The working copy still holds personal data, so it never goes near out_dir.
    with tempfile.TemporaryDirectory(prefix="jobscout-corpus-") as tmp:
        work = os.path.join(tmp, "work.db")
        snapshot = os.path.join(tmp, "snapshot.db")
        _copy_database(src_db, work)
        _derive_copy(work)
        counts = _write_snapshot(work, snapshot, generated_at, external_ids, companies)
        os.makedirs(out_dir, exist_ok=True)
        _write_whole(path, lambda partial: _compress(snapshot, partial))

    manifest = Manifest(
        format=FORMAT, generated_at=generated_at, asset=asset, sha256=_sha256(path),
        bytes=os.path.getsize(path), notice=NOTICE, **counts)
    _write_whole(os.path.join(out_dir, "manifest.json"),
                 lambda partial: _write_json(partial, asdict(manifest)))
    return manifest


# --- helpers --------------------------------------------------------------

def _columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    """Column names of `table`, or an empty list when there is no such table."""
    return [row[1] for row in conn.execute(f"PRAGMA {schema}.table_info({table})")]


def _sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _write_whole(path: str, write) -> None:
    """Have `write` fill a side file, then move it to `path` in one step."""
    partial = path + ".part"
    try:
        write(partial)
        os.replace(partial, path)
    finally:
        if os.path.exists(partial):
            os.remove(partial)


def _write_json(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")


def _compress(source: str, dest: str) -> None:
    with open(source, "rb") as plain, lzma.open(dest, "wb") as packed:
        shutil.copyfileobj(plain, packed)


# --- export ---------------------------------------------------------------

def _copy_database(source: str, dest: str) -> None:
    conn = sqlite3.connect(source)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        if not _columns(conn, "main", "jobs"):
            raise ValueError(f"{source} is not a JobScout database")
        conn.execute("VACUUM INTO ?", (dest,))
    finally:
        conn.close()


def _derive_copy(path: str) -> None:
    """Bring the working copy up to date and derive it while it has descriptions."""
    migrate(path)
    conn = get_conn(path)
    try:
        if meta_get(conn, "corpus_source") == "sample":
            raise ValueError("this database holds the made-up sample corpus; "
                             "it is not published")
        derive_pending(conn)
    finally:
        conn.close()


def _write_snapshot(work: str, dest: str, generated_at: str,
                    external_ids: set[str], companies: set[str]) -> dict:
    """Copy what is published from `work` into a new database at `dest`.

    Returns the Manifest fields that describe its contents.
    """
    def taken_down(external_id, company):
        return external_id in external_ids or (company or "").strip().lower() in companies

    jobs = ", ".join(PUBLISHED_JOB_COLUMNS)
    days = ", ".join(_DAY_COLUMNS)
    conn = sqlite3.connect(dest)
    try:
        conn.create_function("taken_down", 2, taken_down)
        conn.execute("ATTACH DATABASE ? AS src", (work,))
        version = conn.execute("PRAGMA src.user_version").fetchone()[0]
        conn.executescript(_SNAPSHOT_SCHEMA)
        with conn:
            conn.execute(f"INSERT INTO main.jobs ({jobs}) SELECT {jobs} FROM src.jobs "
                         "WHERE NOT taken_down(external_id, company)")
            for table, columns in _DERIVED_COLUMNS.items():
                names = ", ".join(("job_id", *columns))
                conn.execute(f"INSERT INTO main.{table} ({names}) SELECT {names} "
                             f"FROM src.{table} WHERE job_id IN (SELECT id FROM main.jobs)")
            conn.execute(f"INSERT INTO main.company_daily ({days}) SELECT {days} "
                         "FROM src.company_daily WHERE NOT taken_down(NULL, company)")
            conn.execute("INSERT INTO main.meta (key, value) SELECT key, value "
                         "FROM src.meta WHERE key = 'taxonomy_version'")
            meta_set(conn, "corpus_generated_at", generated_at)
        conn.execute(f"PRAGMA main.user_version = {int(version)}")
        total, active, employers = conn.execute(
            "SELECT COUNT(*), coalesce(SUM(is_active = 1), 0), "
            "COUNT(DISTINCT CASE WHEN is_active = 1 THEN company END) FROM main.jobs"
        ).fetchone()
        taxonomy_version = int(conn.execute(
            "SELECT value FROM main.meta WHERE key = 'taxonomy_version'").fetchone()[0])
        conn.execute("DETACH DATABASE src")
        conn.execute("VACUUM")
    finally:
        conn.close()
    return {"schema_version": version, "postings_total": total, "postings_active": active,
            "companies": employers, "taxonomy_version": taxonomy_version}
