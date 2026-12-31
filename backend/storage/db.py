"""
SQLite storage — persists scraped + scored jobs with deduplication.
"""

import hashlib
import json
import sqlite3
import logging
import os
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Literal

log = logging.getLogger(__name__)

_DEFAULT_DB_PATH = os.path.join(os.path.dirname(__file__), "..", "jobscout.db")
DB_PATH = os.environ.get("DB_PATH", _DEFAULT_DB_PATH)


def compute_content_hash(title, company, salary_max, description):
    """Stable identity for a job that survives external_id churn (Greenhouse/Lever
    re-publish). Title+company+salary+leading description are what a human would
    recognize as 'the same job'."""
    payload = f"{(title or '').lower().strip()}|{(company or '').lower().strip()}|{salary_max or 0}|{(description or '')[:200]}"
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def get_conn(db_path: str | None = None) -> sqlite3.Connection:
    """Open a connection. ``None`` follows $DB_PATH at call time, else the default file."""
    if db_path is None:
        db_path = os.environ.get("DB_PATH") or _DEFAULT_DB_PATH
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(db_path: str | None = None) -> int:
    """Create or upgrade the schema. Returns the schema version."""
    from storage.migrations import migrate

    if db_path is None:
        db_path = os.environ.get("DB_PATH") or _DEFAULT_DB_PATH
    version = migrate(db_path)
    log.info("Database initialized at %s (schema version %d)", db_path, version)
    return version


def meta_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return default if row is None else row[0]


def meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Write a meta value. The caller owns the commit."""
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# Fields whose change counts as a new version of the posting.
_CONTENT_FIELDS = (
    "title", "location", "department", "description_hash", "url", "is_remote",
    "salary_min", "salary_max", "ats_published_at", "tier", "sponsorship",
)


def _matched_skills_value(value):
    if value is None or isinstance(value, str):
        return value
    return json.dumps(value)


def upsert_job(conn: sqlite3.Connection, job: dict) -> Literal["new", "updated", "unchanged"]:
    """
    Insert or update a job, keyed by external_id. Returns 'new', 'updated' or
    'unchanged'. Only a change in a content field rewrites the row (and so the
    search index); every sighting refreshes last_seen_at and reopens the job.
    Does not commit.
    """
    for key in ("external_id", "title", "company"):
        if not job.get(key):
            raise ValueError(f"upsert_job needs a non-empty {key}")

    now = datetime.now(timezone.utc).isoformat()
    description = job.get("description") or ""
    description_hash = hashlib.sha256(description.encode("utf-8")).hexdigest()
    content_hash = compute_content_hash(
        job.get("title"), job.get("company"),
        job.get("salary_max", 0), job.get("description"),
    )
    has_score = job.get("relevance_score") is not None
    score = job.get("relevance_score") if has_score else None
    skills = _matched_skills_value(job.get("matched_skills"))

    existing = conn.execute(
        "SELECT 1 FROM jobs WHERE external_id = ?", (job["external_id"],)
    ).fetchone()

    changed = " OR ".join(f"jobs.{f} IS NOT excluded.{f}" for f in _CONTENT_FIELDS)
    # A content change drops the cached score and derived data unless the
    # caller supplies a fresh score. A caller's score comes without its parts,
    # so the saved parts are dropped either way.
    score_set = (
        "relevance_score = excluded.relevance_score, matched_skills = excluded.matched_skills"
        if has_score else
        "relevance_score = NULL, matched_skills = excluded.matched_skills"
    ) + ", score_detail = NULL"
    cur = conn.execute(f"""
        INSERT INTO jobs (
            external_id, title, company, location, department,
            description, url, ats, is_remote, posted_at,
            salary_min, salary_max, relevance_score, matched_skills,
            sponsorship, first_seen_at, last_seen_at, is_active, tier,
            content_hash, description_hash, ats_published_at, norm_title
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
        ON CONFLICT(external_id) DO UPDATE SET
            title = excluded.title, location = excluded.location,
            department = excluded.department, description = excluded.description,
            url = excluded.url, ats = excluded.ats, is_remote = excluded.is_remote,
            posted_at = excluded.posted_at, salary_min = excluded.salary_min,
            salary_max = excluded.salary_max, sponsorship = excluded.sponsorship,
            tier = excluded.tier, content_hash = excluded.content_hash,
            description_hash = excluded.description_hash,
            ats_published_at = excluded.ats_published_at,
            norm_title = excluded.norm_title,
            {score_set},
            derived_version = NULL
        WHERE {changed}
    """, (
        job["external_id"], job["title"], job["company"],
        job.get("location", ""), job.get("department", ""),
        description, job.get("url", ""),
        job.get("ats", ""), int(job.get("is_remote", False)),
        job.get("posted_at", ""),
        job.get("salary_min", 0), job.get("salary_max", 0),
        score, skills,
        int(job.get("sponsorship", False)),
        now, now,
        job.get("tier", "tier1"),
        content_hash, description_hash,
        job.get("ats_published_at"), job.get("norm_title") or "",
    ))
    # Updating only these columns leaves the full-text trigger quiet.
    conn.execute(
        "UPDATE jobs SET last_seen_at = ?, cycles_missing = 0, is_active = 1, closed_at = NULL "
        "WHERE external_id = ?",
        (now, job["external_id"]),
    )
    if existing is None:
        return "new"
    if cur.rowcount == 1:
        return "updated"
    # The score also depends on the scoring rules and profile, so keep it current
    # for a posting whose own content is the same.
    if has_score:
        conn.execute(
            "UPDATE jobs SET relevance_score = ?, matched_skills = ?, score_detail = NULL "
            "WHERE external_id = ? AND (relevance_score IS NOT ? OR matched_skills IS NOT ?)",
            (score, skills, job["external_id"], score, skills),
        )
    return "unchanged"


def mark_stale_jobs(conn: sqlite3.Connection, hours: int = 72,
                    companies: Iterable[str] | None = None) -> int:
    """Mark jobs not seen in the last N hours as inactive (likely taken down).

    This is the time-based fallback; for cycle-driven scrapes prefer
    increment_cycles_missing() which understands "missed N scrapes in a row".

    ``companies`` limits the sweep to jobs of those company names. Scrape runs
    pass the companies whose board was read in full this run: a company whose
    fetch failed (or was partial, or was not due this cycle) has told us
    nothing about its postings, so its jobs must not age out. None means every
    company; an empty collection means none. Returns the number of jobs closed
    (the caller owns the commit).
    """
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()

    if companies is None:
        closed = conn.execute(
            "UPDATE jobs SET is_active = 0 WHERE last_seen_at < ? AND is_active = 1",
            (cutoff,),
        ).rowcount
    else:
        names = sorted(set(companies))
        closed = 0
        # Stay under SQLite's limit on bound variables.
        for i in range(0, len(names), 500):
            batch = names[i:i + 500]
            marks = ",".join("?" * len(batch))
            closed += conn.execute(
                "UPDATE jobs SET is_active = 0 "
                f"WHERE last_seen_at < ? AND is_active = 1 AND company IN ({marks})",
                [cutoff, *batch],
            ).rowcount

    if closed > 0:
        log.info("Marked %d stale jobs as inactive", closed)
    return closed


def increment_cycles_missing(
    conn: sqlite3.Connection,
    seen_external_ids: set,
    scraped_companies: set | None = None,
    threshold: int = 3,
) -> dict:
    """Cycle-absence inference for active jobs.

    For every is_active=1 job whose external_id is NOT in `seen_external_ids`,
    bump `cycles_missing` by 1. Jobs that reach `threshold` consecutive misses
    are flipped to is_active=0 (assumed taken down). A job that reappears in a
    later cycle has its counter reset by upsert_job() — including jobs already
    deactivated, which re-activate cleanly on the next sighting.

    Args:
        conn: open DB connection (caller owns commit).
        seen_external_ids: external_ids observed in the just-finished cycle.
        scraped_companies: company names whose scrapers actually ran this cycle.
            Jobs from OTHER companies are left alone (they're on a rotating
            schedule — see config.companies.get_batch). When None, all active
            jobs are eligible for the penalty (callers must guarantee a full
            sweep ran; partial sweeps will incorrectly penalise out-of-batch
            jobs).
        threshold: consecutive misses before deactivation. Default 3 — at one
            full sweep per hour that's ≥2h of disappearance, which absorbs
            transient ATS errors while still retiring genuinely removed posts.

    Returns:
        {"incremented": N, "deactivated": M} for logging.
    """
    if not isinstance(seen_external_ids, (set, frozenset)):
        seen_external_ids = set(seen_external_ids or [])
    if scraped_companies is not None and not isinstance(
        scraped_companies, (set, frozenset)
    ):
        scraped_companies = set(scraped_companies or [])

    # Run the increment + deactivate as one transaction. SQLite is single-writer
    # under WAL — if a second writer (manual /api/scrape, parallel Actions run)
    # is mid-write, `BEGIN IMMEDIATE` fails fast with SQLITE_BUSY instead of
    # letting the two passes interleave and leave counters partially advanced.
    # The `with conn:` block commits on clean exit and rolls back on exception,
    # so a crash between the two UPDATEs cannot leave the table half-updated.
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as e:
        log.warning("Cycle absence skipped — DB busy: %s", e)
        return {"incremented": 0, "deactivated": 0}

    try:
        # Pull active jobs along with company so we can scope penalties to the
        # companies that actually ran this cycle. Avoid a single giant NOT IN
        # (...) against external_ids (SQLite var limit ~999) by diffing in
        # Python.
        active_rows = conn.execute(
            "SELECT external_id, company FROM jobs WHERE is_active = 1"
        ).fetchall()

        if scraped_companies is not None:
            candidate_rows = [r for r in active_rows if r[1] in scraped_companies]
        else:
            candidate_rows = active_rows

        missing_ids = [r[0] for r in candidate_rows if r[0] not in seen_external_ids]
        if not missing_ids:
            conn.commit()
            return {"incremented": 0, "deactivated": 0}

        incremented = 0
        CHUNK = 500
        for i in range(0, len(missing_ids), CHUNK):
            batch = missing_ids[i:i + CHUNK]
            placeholders = ",".join("?" * len(batch))
            cur = conn.execute(
                f"UPDATE jobs SET cycles_missing = COALESCE(cycles_missing, 0) + 1 "
                f"WHERE external_id IN ({placeholders}) AND is_active = 1",
                batch,
            )
            incremented += cur.rowcount

        cur = conn.execute(
            "UPDATE jobs SET is_active = 0 "
            "WHERE is_active = 1 AND COALESCE(cycles_missing, 0) >= ?",
            (threshold,)
        )
        deactivated = cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    if incremented or deactivated:
        log.info(
            "Cycle absence: %d jobs incremented, %d deactivated (threshold=%d)",
            incremented, deactivated, threshold,
        )
    return {"incremented": incremented, "deactivated": deactivated}


def start_run(conn: sqlite3.Connection) -> int:
    """Record start of a scrape run. Returns run_id."""
    now = datetime.now(timezone.utc).isoformat()
    cursor = conn.execute(
        "INSERT INTO scrape_runs (started_at) VALUES (?)", (now,)
    )
    conn.commit()
    return cursor.lastrowid


def finish_run(conn: sqlite3.Connection, run_id: int, stats: dict):
    """Record completion of a scrape run."""
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("""
        UPDATE scrape_runs SET
            finished_at = ?, companies_scraped = ?, jobs_found = ?,
            new_jobs = ?, updated_jobs = ?, errors = ?, status = ?
        WHERE id = ?
    """, (
        now, stats.get("companies", 0), stats.get("found", 0),
        stats.get("new", 0), stats.get("updated", 0),
        stats.get("errors", 0), "complete", run_id,
    ))
    conn.commit()


def get_stats(db_path: str = DB_PATH) -> dict:
    """Get summary stats for display. Public: private companies are not counted."""
    from core import private, visibility

    conn = get_conn(db_path)
    visibility.register(conn)
    private.register(conn)
    row = conn.execute("""
        SELECT
            COUNT(*) as total,
            SUM(CASE WHEN relevance_score >= 0.7 THEN 1 ELSE 0 END) as high_match,
            SUM(CASE WHEN is_remote THEN 1 ELSE 0 END) as remote,
            AVG(CASE WHEN salary_max > 0 THEN salary_max ELSE NULL END) as avg_salary,
            COUNT(DISTINCT company) as companies
        FROM jobs WHERE is_active = 1 AND user_visible(title, relevance_score)
          AND NOT private_company(company)
    """).fetchone()
    conn.close()
    return dict(row) if row else {}


# ─── Resume version helpers ───────────────────────────────────────

def upsert_resume_version(
    conn: sqlite3.Connection,
    version_key: str,
    display_name: str,
    resume_text: str = "",
    skills: list = None,
    target_roles: list = None,
    target_companies: list = None,
    notes: str = "",
    submitted_at: str | None = None,
) -> str:
    """Insert or update a resume version. Returns 'new' or 'updated'.

    When ``submitted_at`` (ISO 8601 string) is provided it is used as the
    row's ``updated_at`` value — and on INSERT also as ``created_at``.
    This lets bulk-imports preserve the original application date
    instead of stamping every row with the import moment.
    """
    now = datetime.now(timezone.utc).isoformat()
    ts = submitted_at or now
    skills = skills or []
    target_roles = target_roles or []
    target_companies = target_companies or []

    existing = conn.execute(
        "SELECT id FROM resume_versions WHERE version_key = ?", (version_key,)
    ).fetchone()

    if existing is None:
        conn.execute("""
            INSERT INTO resume_versions
                (version_key, display_name, resume_text, extracted_skills,
                 target_roles, target_companies, notes, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (
            version_key, display_name, resume_text,
            json.dumps(skills), json.dumps(target_roles), json.dumps(target_companies),
            notes, ts, ts,
        ))
        return "new"
    else:
        conn.execute("""
            UPDATE resume_versions SET
                display_name = ?, resume_text = ?, extracted_skills = ?,
                target_roles = ?, target_companies = ?, notes = ?, updated_at = ?
            WHERE version_key = ?
        """, (
            display_name, resume_text,
            json.dumps(skills), json.dumps(target_roles), json.dumps(target_companies),
            notes, ts, version_key,
        ))
        return "updated"


def _parse_rv_row(row) -> dict:
    d = dict(row)
    for field in ["extracted_skills", "target_roles", "target_companies"]:
        try:
            d[field] = json.loads(d[field])
        except Exception:
            d[field] = []
    return d


def get_resume_version(conn: sqlite3.Connection, version_key: str) -> dict | None:
    """Get a single resume version by key."""
    row = conn.execute(
        "SELECT * FROM resume_versions WHERE version_key = ?", (version_key,)
    ).fetchone()
    return _parse_rv_row(row) if row else None


def list_resume_versions(conn: sqlite3.Connection) -> list[dict]:
    """List all resume versions ordered by updated_at."""
    rows = conn.execute(
        "SELECT * FROM resume_versions ORDER BY updated_at DESC"
    ).fetchall()
    return [_parse_rv_row(r) for r in rows]
