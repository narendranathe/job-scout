"""Versioned schema migrations for the job database.

The schema version lives in ``PRAGMA user_version``. Each numbered step runs
in its own transaction, one statement at a time, and bumps the version on
commit. A failed step rolls back and leaves the version at the last step that
completed.
"""

import json
import logging
import os
import sqlite3
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

# Module constant so tests can point it somewhere else. It is only read when a
# pre-versioned database that already holds rows is upgraded.
LEGACY_API_DATA_PATH: str = os.path.join(_REPO_ROOT, "frontend", "public", "api-data.json")

_FTS_COLUMNS = "title, company, department, location, description"

_state = threading.local()


def fts5_available(conn: sqlite3.Connection) -> bool:
    """True when this SQLite build can create FTS5 tables."""
    try:
        conn.execute("CREATE VIRTUAL TABLE temp.__fts5_probe USING fts5(x)")
        conn.execute("DROP TABLE temp.__fts5_probe")
    except sqlite3.OperationalError:
        return False
    return True


def add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, decl: str) -> bool:
    """Add a column unless it exists. Returns True when it was added."""
    existing = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
    if column in existing:
        return False
    conn.execute(f'ALTER TABLE "{table}" ADD COLUMN {column} {decl}')
    return True


def _run_all(conn: sqlite3.Connection, statements: list[str]) -> None:
    for stmt in statements:
        conn.execute(stmt)


# --- step 1: legacy tables ------------------------------------------------

_M1_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        external_id TEXT UNIQUE NOT NULL,
        title TEXT NOT NULL,
        company TEXT NOT NULL,
        location TEXT DEFAULT '',
        department TEXT DEFAULT '',
        description TEXT DEFAULT '',
        url TEXT DEFAULT '',
        ats TEXT DEFAULT '',
        is_remote INTEGER DEFAULT 0,
        posted_at TEXT DEFAULT '',
        salary_min INTEGER DEFAULT 0,
        salary_max INTEGER DEFAULT 0,
        relevance_score REAL DEFAULT 0.0,
        matched_skills TEXT DEFAULT '',
        sponsorship INTEGER DEFAULT 0,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        is_active INTEGER DEFAULT 1,
        tier TEXT DEFAULT 'tier1'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_jobs_score   ON jobs(relevance_score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_active  ON jobs(is_active)",
    """CREATE TABLE IF NOT EXISTS scrape_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        companies_scraped INTEGER DEFAULT 0,
        jobs_found INTEGER DEFAULT 0,
        new_jobs INTEGER DEFAULT 0,
        updated_jobs INTEGER DEFAULT 0,
        errors INTEGER DEFAULT 0,
        status TEXT DEFAULT 'running'
    )""",
    """CREATE TABLE IF NOT EXISTS applications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        external_id TEXT NOT NULL,
        title TEXT NOT NULL,
        company TEXT NOT NULL,
        url TEXT DEFAULT '',
        status TEXT DEFAULT 'saved',
        relevance_score REAL DEFAULT 0.0,
        salary_min INTEGER DEFAULT 0,
        salary_max INTEGER DEFAULT 0,
        location TEXT DEFAULT '',
        notes TEXT DEFAULT '',
        resume_version TEXT DEFAULT '',
        saved_at TEXT NOT NULL,
        applied_at TEXT,
        updated_at TEXT NOT NULL
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_applications_extid ON applications(external_id)",
    "CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status)",
    "CREATE INDEX IF NOT EXISTS idx_applications_company ON applications(company)",
    """CREATE TABLE IF NOT EXISTS resume_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        version_key TEXT UNIQUE NOT NULL,
        display_name TEXT NOT NULL,
        resume_text TEXT DEFAULT '',
        extracted_skills TEXT DEFAULT '[]',
        target_roles TEXT DEFAULT '[]',
        target_companies TEXT DEFAULT '[]',
        notes TEXT DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    )""",
    "CREATE INDEX IF NOT EXISTS idx_resume_versions_key ON resume_versions(version_key)",
]


def m1_legacy(conn: sqlite3.Connection) -> None:
    _run_all(conn, _M1_STATEMENTS)
    add_column_if_missing(conn, "jobs", "tier", "TEXT DEFAULT 'tier1'")
    add_column_if_missing(conn, "jobs", "content_hash", "TEXT")
    add_column_if_missing(conn, "applications", "content_hash", "TEXT")
    # Consecutive scrape cycles in which the job was not seen.
    add_column_if_missing(conn, "jobs", "cycles_missing", "INTEGER DEFAULT 0")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_app_content_hash ON applications(content_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_content_hash ON jobs(content_hash)")


# --- step 2: corpus -------------------------------------------------------

_M2_STATEMENTS = [
    "CREATE INDEX IF NOT EXISTS idx_jobs_company_active ON jobs(company, is_active)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_closed_at ON jobs(closed_at)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_derived ON jobs(derived_version)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_dedupe ON jobs(company, norm_title, description_hash)",
    """CREATE TABLE IF NOT EXISTS meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS company_daily (
        company       TEXT NOT NULL,
        day           TEXT NOT NULL,
        ats           TEXT NOT NULL DEFAULT '',
        fetch_status  TEXT NOT NULL CHECK (fetch_status IN ('ok','partial','error','skipped')),
        postings_seen INTEGER NOT NULL DEFAULT 0,
        new_count     INTEGER NOT NULL DEFAULT 0,
        closed_count  INTEGER NOT NULL DEFAULT 0,
        active_count  INTEGER NOT NULL DEFAULT 0,
        error         TEXT,
        PRIMARY KEY (company, day)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_company_daily_day ON company_daily(day)",
    """CREATE TABLE IF NOT EXISTS job_family (
        job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        family TEXT NOT NULL,
        weight REAL NOT NULL,
        PRIMARY KEY (job_id, family)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_job_family_family ON job_family(family, job_id)",
    """CREATE TABLE IF NOT EXISTS job_skill (
        job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        skill  TEXT NOT NULL,
        kind   TEXT NOT NULL CHECK (kind IN ('required','preferred','other','title')),
        PRIMARY KEY (job_id, skill)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_job_skill_skill ON job_skill(skill)",
    """CREATE TABLE IF NOT EXISTS skill_df (
        skill TEXT PRIMARY KEY,
        df    INTEGER NOT NULL
    )""",
    # Column order is fixed: search code relies on it for bm25 weights and snippet().
    f"""CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5(
        {_FTS_COLUMNS},
        content = 'jobs', content_rowid = 'id',
        tokenize = "porter unicode61 remove_diacritics 2 tokenchars '+#'"
    )""",
    f"""CREATE TRIGGER IF NOT EXISTS jobs_fts_ai AFTER INSERT ON jobs BEGIN
        INSERT INTO jobs_fts(rowid, {_FTS_COLUMNS})
        VALUES (new.id, new.title, new.company, new.department, new.location, new.description);
    END""",
    f"""CREATE TRIGGER IF NOT EXISTS jobs_fts_ad AFTER DELETE ON jobs BEGIN
        INSERT INTO jobs_fts(jobs_fts, rowid, {_FTS_COLUMNS})
        VALUES ('delete', old.id, old.title, old.company, old.department, old.location, old.description);
    END""",
    # Fires only when an indexed text column actually changed, so a plain
    # last_seen_at update never touches the index.
    f"""CREATE TRIGGER IF NOT EXISTS jobs_fts_au
    AFTER UPDATE OF title, company, department, location, description ON jobs
    WHEN old.title IS NOT new.title OR old.company IS NOT new.company
      OR old.department IS NOT new.department OR old.location IS NOT new.location
      OR old.description IS NOT new.description
    BEGIN
        INSERT INTO jobs_fts(jobs_fts, rowid, {_FTS_COLUMNS})
        VALUES ('delete', old.id, old.title, old.company, old.department, old.location, old.description);
        INSERT INTO jobs_fts(rowid, {_FTS_COLUMNS})
        VALUES (new.id, new.title, new.company, new.department, new.location, new.description);
    END""",
    "INSERT INTO jobs_fts(jobs_fts) VALUES ('rebuild')",
]


def _seed_cycle_counter(conn: sqlite3.Connection) -> str:
    """Starting value for meta.cycle_counter.

    A fresh database starts at 0 and never reads the old export file. A legacy
    upgrade takes the counter from that file when it parses, else the highest
    scrape run id, else 0.
    """
    if not getattr(_state, "legacy_upgrade", False):
        return "0"
    try:
        with open(LEGACY_API_DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return str(int(data["metadata"]["cycle_counter"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    row = conn.execute("SELECT MAX(id) FROM scrape_runs").fetchone()
    return str(row[0] or 0)


def m2_corpus(conn: sqlite3.Connection) -> None:
    add_column_if_missing(conn, "jobs", "description_hash", "TEXT")
    add_column_if_missing(conn, "jobs", "ats_published_at", "TEXT")
    add_column_if_missing(conn, "jobs", "closed_at", "TEXT")
    add_column_if_missing(conn, "jobs", "norm_title", "TEXT DEFAULT ''")
    add_column_if_missing(conn, "jobs", "seniority", "INTEGER")
    add_column_if_missing(conn, "jobs", "is_manager", "INTEGER DEFAULT 0")
    add_column_if_missing(conn, "jobs", "derived_version", "INTEGER")
    _run_all(conn, _M2_STATEMENTS)
    conn.execute(
        "INSERT OR IGNORE INTO meta (key, value) VALUES ('cycle_counter', ?)",
        (_seed_cycle_counter(conn),),
    )


# --- step 3: profile graph ------------------------------------------------

_M3_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS resume_node (
        user_id     TEXT NOT NULL,
        id          TEXT NOT NULL,
        kind        TEXT NOT NULL CHECK (kind IN ('role','company','skill','project','achievement','education','domain')),
        label       TEXT NOT NULL,
        canonical   TEXT NOT NULL,
        start_ym    TEXT,
        end_ym      TEXT,
        attrs       TEXT NOT NULL DEFAULT '{}',
        source_span TEXT,
        evidence    TEXT,
        status      TEXT NOT NULL DEFAULT 'auto' CHECK (status IN ('auto','confirmed','rejected')),
        PRIMARY KEY (user_id, id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_resume_node_kind ON resume_node(user_id, kind)",
    """CREATE TABLE IF NOT EXISTS resume_edge (
        user_id  TEXT NOT NULL,
        src      TEXT NOT NULL,
        dst      TEXT NOT NULL,
        kind     TEXT NOT NULL CHECK (kind IN ('at_company','used_skill','achieved','evidences','studied','in_domain')),
        weight   REAL NOT NULL DEFAULT 1.0,
        evidence TEXT,
        PRIMARY KEY (user_id, src, dst, kind),
        FOREIGN KEY (user_id, src) REFERENCES resume_node(user_id, id) ON DELETE CASCADE,
        FOREIGN KEY (user_id, dst) REFERENCES resume_node(user_id, id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS user_feedback (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     TEXT NOT NULL,
        action      TEXT NOT NULL CHECK (action IN ('hide','pin')),
        target_kind TEXT NOT NULL CHECK (target_kind IN ('job','company')),
        target      TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        UNIQUE (user_id, action, target_kind, target)
    )""",
]


def m3_profile_graph(conn: sqlite3.Connection) -> None:
    _run_all(conn, _M3_STATEMENTS)
    add_column_if_missing(conn, "user_profile", "graph_updated_at", "TEXT")


# --- step 4: score detail -------------------------------------------------

def m4_score_detail(conn: sqlite3.Connection) -> None:
    # JSON: what each scoring rule added to relevance_score. Empty until the
    # posting is next scored.
    add_column_if_missing(conn, "jobs", "score_detail", "TEXT")


MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, m1_legacy),
    (2, m2_corpus),
    (3, m3_profile_graph),
    (4, m4_score_detail),
]


# --- driver ---------------------------------------------------------------

def _user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _table_has_rows(conn: sqlite3.Connection, table: str) -> bool:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if not exists:
        return False
    return conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() is not None


def _run_step(conn: sqlite3.Connection, number: int, step: Callable[[sqlite3.Connection], None]) -> bool:
    """Run one step in its own transaction. Returns False if it was already applied."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Another process may have finished this step while we waited for the lock.
        if _user_version(conn) >= number:
            conn.execute("ROLLBACK")
            return False
        step(conn)
        conn.execute(f"PRAGMA user_version = {int(number)}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    log.info("Applied schema migration %d", number)
    return True


def _run_pending(conn: sqlite3.Connection, up_to: int | None = None, from_step: int = 0) -> None:
    for number, step in sorted(MIGRATIONS, key=lambda m: m[0]):
        if number < from_step or (up_to is not None and number > up_to):
            continue
        if number > _user_version(conn):
            _run_step(conn, number, step)


def migrate(db_path: str) -> int:
    """Bring the database at ``db_path`` to the latest schema. Returns user_version."""
    from storage import migrate_add_user_id, profile_manager

    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        if not fts5_available(conn):
            raise RuntimeError(
                "SQLite was built without FTS5, which JobScout needs for search. "
                "Install a Python/SQLite build with FTS5 (for example the python.org "
                "or distribution packages, or `pip install pysqlite3-binary`)."
            )

        _state.legacy_upgrade = _user_version(conn) == 0 and (
            _table_has_rows(conn, "jobs") or _table_has_rows(conn, "scrape_runs")
        )

        # These open their own connections, so they run outside any transaction.
        profile_manager.init_profile_tables(db_path)

        _run_pending(conn, up_to=1)
        # Only alters applications / resume_versions when they exist, so it must follow step 1.
        migrate_add_user_id.migrate(db_path)
        _run_pending(conn, from_step=2)
        return _user_version(conn)
    finally:
        _state.legacy_upgrade = False
        conn.close()
