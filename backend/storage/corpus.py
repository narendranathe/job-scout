"""A shareable snapshot of the public posting corpus: export and import.

A snapshot is an xz-compressed SQLite file with posting metadata and derived
fields. It holds no description text, no error text, nothing about the person
running JobScout and no private company (core/private.py). The export writes a new database and copies into it only the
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
import statistics
import tempfile
import tomllib
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone

from core.private import private_names
from search.derive import derive_pending, refresh_frequencies
from storage.db import get_conn, meta_get, meta_set
from storage.migrations import migrate

FORMAT = "jobscout-corpus"
NOTICE = (
    "Postings belong to their employers. To ask for a posting or a company to be "
    "left out, open an issue in the repository that published this file."
)
# Neither published nor touched by an import.
PERSONAL_TABLES = ("user_profile", "applications", "resume_versions",
                   "resume_edge", "resume_node", "user_feedback")
DERIVED_TABLES = ("skill_df",)  # left out of a snapshot, recomputed on import
PUBLISHED_DERIVED_TABLES = ("job_family", "job_skill")
PUBLISHED_JOB_COLUMNS = (
    "id", "external_id", "title", "company", "location", "department", "url", "ats",
    "is_remote", "posted_at", "salary_min", "salary_max", "first_seen_at",
    "last_seen_at", "is_active", "closed_at", "cycles_missing", "ats_published_at",
    "norm_title", "seniority", "is_manager", "derived_version",
)
IMPORT_EXCLUDED_COLUMNS = {"id", "description", "description_hash", "content_hash",
                           "relevance_score", "matched_skills"}
EMPTY_DESCRIPTION_HASH = hashlib.sha256(b"").hexdigest()
EXCLUSIONS_PATH = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir, "config", "corpus_exclusions.toml"))
CHECK_DAYS = 7

_DERIVED_COLUMNS = dict(zip(PUBLISHED_DERIVED_TABLES, (("family", "weight"), ("skill", "kind"))))
# company_daily.error is not listed: it stays NULL in a snapshot.
_DAY_COLUMNS = ("company", "day", "ats", "fetch_status", "postings_seen",
                "new_count", "closed_count", "active_count")
# A file without these cannot be merged.
_REQUIRED_COLUMNS = {"id", "external_id", "title", "company", "first_seen_at", "last_seen_at"}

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


@dataclass
class SyncStats:
    """What one import did. The first three add up to the snapshot's postings."""

    inserted: int
    updated: int
    unchanged: int
    company_days: int  # company_daily rows taken from the snapshot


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


def import_corpus(conn: sqlite3.Connection, path: str,
                  expected_sha256: str | None = None) -> SyncStats:
    """Merge the snapshot at `path` into `conn`'s database and commit.

    Any open transaction on `conn` is committed first. Descriptions stored here
    are kept, and nothing is scored: new and changed rows get a NULL
    relevance_score. Raises ValueError, before anything is written, for a wrong
    sha256, a newer schema or a file that is not a snapshot.
    """
    if expected_sha256 is not None and _sha256(path) != expected_sha256.strip().lower():
        raise ValueError(f"the sha256 of {path} is not the expected one")
    with tempfile.TemporaryDirectory(prefix="jobscout-sync-") as tmp:
        snapshot = os.path.join(tmp, "snapshot.db")
        _decompress(path, snapshot)
        _check_snapshot(snapshot, conn.execute("PRAGMA main.user_version").fetchone()[0])
        conn.commit()  # ATTACH cannot run inside a transaction
        conn.execute("ATTACH DATABASE ? AS src", (snapshot,))
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                stats = _merge(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.execute("DETACH DATABASE src")
    return stats


def check_corpus(conn: sqlite3.Connection, today: date | None = None) -> list[str]:
    """Warn for each ATS whose active postings today are under half of usual.

    Usual is the median daily total over those of the previous 7 days that have
    rows. An ATS with no row today counts as zero, so run this after a scrape.
    """
    today = today or datetime.now(timezone.utc).date()
    rows = conn.execute(
        "SELECT ats, day, SUM(active_count) FROM company_daily "
        "WHERE day BETWEEN ? AND ? GROUP BY ats, day",
        ((today - timedelta(days=CHECK_DAYS)).isoformat(), today.isoformat()),
    ).fetchall()
    current: dict[str, int] = {}
    earlier: dict[str, list[int]] = {}
    for ats, day, total in rows:
        if day == today.isoformat():
            current[ats] = total
        else:
            earlier.setdefault(ats, []).append(total)
    warnings = []
    for ats, totals in sorted(earlier.items()):
        usual, active = statistics.median(totals), current.get(ats, 0)
        if active < usual / 2:
            warnings.append(
                f"{ats or 'unknown'}: {active} active postings today, under half of the "
                f"{usual:g} median of the previous {CHECK_DAYS} days")
    return warnings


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


def _decompress(source: str, dest: str) -> None:
    try:
        with lzma.open(source, "rb") as packed, open(dest, "wb") as plain:
            shutil.copyfileobj(packed, plain)
    except (lzma.LZMAError, EOFError) as exc:
        raise ValueError(f"{source} is not a corpus snapshot: {exc}") from exc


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
    # A private company (core/private.py) is left out as a listed one is.
    left_out = companies | private_names()

    def taken_down(external_id, company):
        return external_id in external_ids or (company or "").strip().lower() in left_out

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


# --- import ---------------------------------------------------------------

def _check_snapshot(path: str, local_version: int) -> None:
    conn = sqlite3.connect(path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        columns = set(_columns(conn, "main", "jobs"))
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"not a corpus snapshot: {exc}") from exc
    finally:
        conn.close()
    if version > local_version:
        raise ValueError(f"the snapshot's schema version {version} is newer than this "
                         f"database's {local_version}; update JobScout first")
    if not _REQUIRED_COLUMNS <= columns:
        raise ValueError("not a corpus snapshot: it has no usable jobs table")


def _merge(conn: sqlite3.Connection) -> SyncStats:
    """Copy the attached snapshot `src` into main. The caller owns the transaction."""
    theirs = set(_columns(conn, "src", "jobs"))
    shared = [c for c in _columns(conn, "main", "jobs")
              if c in theirs and c not in IMPORT_EXCLUDED_COLUMNS]

    # New postings, and those the snapshot saw later than this database did.
    conn.execute(
        "CREATE TEMP TABLE touched AS "
        "SELECT s.external_id AS external_id, (j.id IS NULL) AS is_new "
        "FROM src.jobs s LEFT JOIN main.jobs j ON j.external_id = s.external_id "
        "WHERE j.id IS NULL OR s.last_seen_at > j.last_seen_at")
    moved = _apply_history(conn, set(shared))
    _upsert_jobs(conn, shared)
    _take_derived_rows(conn)
    company_days = _merge_company_days(conn)
    refresh_frequencies(conn)

    # Sample postings stay in a database that had them, so it stays marked: the
    # export refuses it and search says the data is made up.
    if meta_get(conn, "corpus_source") != "sample":
        meta_set(conn, "corpus_source", "sync")
    if _columns(conn, "src", "meta"):
        row = conn.execute(
            "SELECT value FROM src.meta WHERE key = 'corpus_generated_at'").fetchone()
        if row is not None:
            meta_set(conn, "corpus_generated_at", row[0])

    total = conn.execute("SELECT COUNT(*) FROM src.jobs").fetchone()[0]
    inserted, touched = conn.execute(
        "SELECT coalesce(SUM(is_new), 0), COUNT(*) FROM temp.touched").fetchone()
    conn.execute("DROP TABLE temp.touched")
    updated = touched - inserted + moved
    return SyncStats(inserted, updated, total - inserted - updated, company_days)


def _apply_history(conn: sqlite3.Connection, shared: set[str]) -> int:
    """Changes a snapshot makes to a posting it has not seen later than we have.

    Returns how many such postings changed.
    """
    # With the same last sighting on both sides, the lifecycle only moves forward.
    same_sighting = "s.last_seen_at = jobs.last_seen_at"
    rules = []
    if "cycles_missing" in shared:
        more_misses = "coalesce(s.cycles_missing, 0) > coalesce(jobs.cycles_missing, 0)"
        rules.append((f"{same_sighting} AND {more_misses}", "cycles_missing = s.cycles_missing"))
    if {"is_active", "closed_at"} <= shared:
        rules.append((f"{same_sighting} AND s.is_active = 0 AND jobs.is_active = 1",
                      "is_active = 0, closed_at = s.closed_at"))
    # The earlier first sighting wins, whichever side is newer.
    rules.append(("s.first_seen_at < jobs.first_seen_at", "first_seen_at = s.first_seen_at"))

    any_rule = " OR ".join(f"({test})" for test, _change in rules)
    moved = conn.execute(
        "SELECT COUNT(*) FROM main.jobs JOIN src.jobs s ON s.external_id = jobs.external_id "
        "WHERE jobs.external_id NOT IN (SELECT external_id FROM temp.touched) "
        f"AND ({any_rule})").fetchone()[0]
    for test, change in rules:
        conn.execute(f"UPDATE main.jobs SET {change} FROM src.jobs AS s "
                     f"WHERE jobs.external_id = s.external_id AND {test}")
    return moved


def _upsert_jobs(conn: sqlite3.Connection, shared: list[str]) -> None:
    """Insert new postings and overwrite those the snapshot saw later.

    The description columns are never overwritten.
    """
    columns = ", ".join(shared)
    changes = [f"{c} = excluded.{c}" for c in shared
               if c not in ("external_id", "first_seen_at", "derived_version")]
    # With a description stored here, derive from that text again.
    changes.append("derived_version = CASE WHEN coalesce(jobs.description, '') = '' "
                   "THEN excluded.derived_version END")
    changes.append("relevance_score = NULL")
    conn.execute(
        f"INSERT INTO main.jobs ({columns}, description, description_hash, relevance_score) "
        f"SELECT {columns}, '', ?, NULL FROM src.jobs WHERE true "
        f"ON CONFLICT(external_id) DO UPDATE SET {', '.join(changes)} "
        "WHERE excluded.last_seen_at > jobs.last_seen_at",
        (EMPTY_DESCRIPTION_HASH,))


def _take_derived_rows(conn: sqlite3.Connection) -> None:
    """Give touched postings without a description the snapshot's families and skills."""
    empty = "coalesce(j.description, '') = ''"
    for table, columns in _DERIVED_COLUMNS.items():
        if not _columns(conn, "src", table):
            continue
        conn.execute(
            f"DELETE FROM main.{table} WHERE job_id IN (SELECT j.id FROM main.jobs j "
            f"JOIN temp.touched t ON t.external_id = j.external_id WHERE {empty})")
        # Ids differ between the two databases, so rows are matched by external_id.
        conn.execute(
            f"INSERT INTO main.{table} (job_id, {', '.join(columns)}) "
            f"SELECT j.id, {', '.join(f'd.{c}' for c in columns)} FROM src.{table} d "
            "JOIN src.jobs sj ON sj.id = d.job_id "
            "JOIN main.jobs j ON j.external_id = sj.external_id "
            f"JOIN temp.touched t ON t.external_id = j.external_id WHERE {empty}")


def _merge_company_days(conn: sqlite3.Connection) -> int:
    """Merge company_daily; the snapshot wins for a company and day. Returns rows taken."""
    theirs = set(_columns(conn, "src", "company_daily"))
    shared = [c for c in _columns(conn, "main", "company_daily") if c in theirs]
    if not {"company", "day", "fetch_status"} <= set(shared):
        return 0
    columns = ", ".join(shared)
    changes = ", ".join(f"{c} = excluded.{c}" for c in shared if c not in ("company", "day"))
    return conn.execute(
        f"INSERT INTO main.company_daily ({columns}) "
        f"SELECT {columns} FROM src.company_daily WHERE true "
        f"ON CONFLICT(company, day) DO UPDATE SET {changes}").rowcount
