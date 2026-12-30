"""Store postings and track when they open and close.

Every posting from every company is kept: nothing here looks at a title or at
anyone's profile. A posting closes only when its company's board was read
successfully and in full and no longer lists it, on two such reads in a row.
A board type that is switched off is never read, so its postings close by age.

Only the two backfill functions commit. For the rest the caller owns the
transaction.
"""
import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

from core.sponsorship import detect_sponsorship
from scrapers.utils import html_to_text, parse_salary
from search.taxonomy import normalise_title
from storage.db import meta_get, meta_set, upsert_job

_TIERS = ("platinum", "tier1", "tier2", "tier3")
_TEXT_FIELDS = ("location", "department", "url", "posted_at")
# Characters of a description that are stored.
_DESCRIPTION_CHARS = 8000


def _tier_label(tier) -> str:
    if isinstance(tier, int):
        return "platinum" if tier == 0 else f"tier{tier}"
    return tier if tier in _TIERS else "tier1"


def external_id_for(raw: dict, company: dict) -> str:
    """The id ingest_posting stores, or "" when the posting has none."""
    return str(raw.get("external_id") or "")


def ingest_posting(conn: sqlite3.Connection, raw: dict, company: dict) -> str:
    """Store one scraped posting. Returns 'new', 'updated' or 'unchanged'.

    Raises KeyError, ValueError or TypeError for a malformed posting.
    """
    job = dict(raw)
    title = job["title"]
    if not isinstance(title, str):
        raise TypeError("title must be a string")
    # A value SQLite cannot bind would look like a database failure and cost the
    # whole company its run, so reject it here as a bad posting.
    for key in _TEXT_FIELDS:
        value = job.get(key) or ""
        if not isinstance(value, str):
            raise TypeError(f"{key} must be a string")
        job[key] = value
    published = job.get("ats_published_at")
    if published is not None and not isinstance(published, str):
        raise TypeError("ats_published_at must be a string")

    job["external_id"] = external_id_for(raw, company)
    job["company"] = company["name"]
    job["ats"] = company.get("ats") or job.get("ats", "")
    job["tier"] = _tier_label(company.get("tier", job.get("tier")))
    full_text = html_to_text(job.get("description"), cap=None)
    # A refusal often closes a long posting, so this reads all of it.
    job["sponsorship"] = detect_sponsorship(full_text, title)
    job["description"] = full_text[:_DESCRIPTION_CHARS].rstrip()
    job["norm_title"] = normalise_title(title)
    job["is_remote"] = bool(job.get("is_remote"))

    salary_min = int(job.get("salary_min") or 0)
    salary_max = int(job.get("salary_max") or 0)
    if not salary_min and not salary_max:
        low, high = parse_salary(job["description"])
        if low:
            salary_min, salary_max = low, high
    job["salary_min"], job["salary_max"] = salary_min, salary_max

    return upsert_job(conn, job)


def active_ids(conn: sqlite3.Connection, company: str) -> set[str]:
    """External ids of the open postings stored for `company`."""
    rows = conn.execute(
        "SELECT external_id FROM jobs WHERE company = ? AND is_active = 1", (company,),
    )
    return {row[0] for row in rows}


def mark_listed(conn: sqlite3.Connection, external_id: str) -> str:
    """A board still lists a stored posting that was not read again.

    Counts as a sighting, as ingest_posting does, and leaves the content alone.
    Returns 'unchanged'.
    """
    conn.execute(
        "UPDATE jobs SET last_seen_at = ?, cycles_missing = 0 WHERE external_id = ?",
        (datetime.now(timezone.utc).isoformat(), external_id),
    )
    return "unchanged"


def caught_up_key(company: str) -> str:
    """The meta key holding when record_caught_up first ran for `company`."""
    return f"caught_up:{company}"


def record_caught_up(conn: sqlite3.Connection, company: str) -> None:
    """Note when every posting a company lists had first been asked for.

    Postings first seen until then are its back catalogue: alerts leave them out.
    """
    if not meta_get(conn, caught_up_key(company)):
        meta_set(conn, caught_up_key(company), datetime.now(timezone.utc).isoformat())


def close_missing(conn: sqlite3.Connection, company: str, seen_ids: set[str],
                  miss_threshold: int = 2) -> int:
    """Count a miss for each active posting of `company` not in `seen_ids`.

    A posting that reaches `miss_threshold` misses is closed. Call only after a
    successful and complete fetch. Returns the number closed.
    """
    rows = conn.execute(
        "SELECT id, external_id, COALESCE(cycles_missing, 0) FROM jobs "
        "WHERE company = ? AND is_active = 1", (company,),
    ).fetchall()
    now = datetime.now(timezone.utc).isoformat()
    closed = 0
    for job_id, external_id, misses in rows:
        if external_id in seen_ids:
            # Listed but not stored (a malformed posting) still ends a run of misses.
            if misses:
                conn.execute("UPDATE jobs SET cycles_missing = 0 WHERE id = ?", (job_id,))
            continue
        misses += 1
        if misses >= miss_threshold:
            conn.execute(
                "UPDATE jobs SET cycles_missing = ?, is_active = 0, closed_at = ? WHERE id = ?",
                (misses, now, job_id),
            )
            closed += 1
        else:
            conn.execute("UPDATE jobs SET cycles_missing = ? WHERE id = ?", (misses, job_id))
    return closed


def close_unread(conn: sqlite3.Connection, ats_types: list[str], hours: int = 96) -> int:
    """Close active postings of the `ats_types` not seen for `hours` hours.

    Only for board types that are not scraped: no fetch can close their
    postings. Returns the number closed.
    """
    if not ats_types:
        return 0
    now = datetime.now(timezone.utc)
    marks = ",".join("?" * len(ats_types))
    return conn.execute(
        "UPDATE jobs SET is_active = 0, closed_at = ? "
        f"WHERE is_active = 1 AND last_seen_at < ? AND ats IN ({marks})",
        (now.isoformat(), (now - timedelta(hours=hours)).isoformat(), *ats_types),
    ).rowcount


def record_company_day(conn: sqlite3.Connection, company: str, ats: str, status: str,
                       seen: int, new: int, closed: int, error: str | None = None) -> None:
    """Record one fetch in today's (UTC) company_daily row.

    The latest run sets the status, postings seen and error; new and closed
    counts add up over the day. `status` is 'ok', 'partial' or 'error'.
    """
    day = datetime.now(timezone.utc).date().isoformat()
    active = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE company = ? AND is_active = 1", (company,),
    ).fetchone()[0]
    conn.execute(
        """
        INSERT INTO company_daily (company, day, ats, fetch_status, postings_seen,
                                   new_count, closed_count, active_count, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(company, day) DO UPDATE SET
            ats = excluded.ats,
            fetch_status = excluded.fetch_status,
            postings_seen = excluded.postings_seen,
            new_count = company_daily.new_count + excluded.new_count,
            closed_count = company_daily.closed_count + excluded.closed_count,
            active_count = excluded.active_count,
            error = excluded.error
        """,
        (company, day, ats, status, seen, new, closed, active, error),
    )


def purge_closed(conn: sqlite3.Connection, days: int = 180) -> int:
    """Delete postings closed more than `days` days ago. Returns the count."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    return conn.execute(
        "DELETE FROM jobs WHERE is_active = 0 AND closed_at < ?", (cutoff,),
    ).rowcount


def optimize_fts(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO jobs_fts(jobs_fts) VALUES('optimize')")


def backfill_clean_descriptions(conn: sqlite3.Connection, batch: int = 500) -> int:
    """Clean descriptions stored before ingest did so, once per database.

    Commits after each batch. Returns the number of rows rewritten.
    """
    if meta_get(conn, "descriptions_cleaned"):
        return 0
    rewritten = 0
    last_id = 0
    while True:
        rows = conn.execute(
            "SELECT id, description, description_hash FROM jobs WHERE id > ? "
            "ORDER BY id LIMIT ?", (last_id, batch),
        ).fetchall()
        if not rows:
            break
        for job_id, description, old_hash in rows:
            text = html_to_text(description)
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if text != description or digest != old_hash:
                conn.execute(
                    "UPDATE jobs SET description = ?, description_hash = ?, "
                    "derived_version = NULL WHERE id = ?",
                    (text, digest, job_id),
                )
                rewritten += 1
        last_id = rows[-1][0]
        conn.commit()
    meta_set(conn, "descriptions_cleaned", "1")
    conn.commit()
    return rewritten


def backfill_sponsorship(conn: sqlite3.Connection, batch: int = 500) -> int:
    """Detect sponsorship again on rows stored by the earlier phrase lists.

    Once per database, from the stored text. That text is shortened, so the next
    fetch of a posting, which reads all of it, has the last word. Commits after
    each batch. Returns the number of rows changed.
    """
    if meta_get(conn, "sponsorship_redetected"):
        return 0
    changed = 0
    last_id = 0
    while True:
        rows = conn.execute(
            "SELECT id, title, description, sponsorship FROM jobs WHERE id > ? "
            "ORDER BY id LIMIT ?", (last_id, batch),
        ).fetchall()
        if not rows:
            break
        for job_id, title, description, stored in rows:
            value = detect_sponsorship(description, title)
            if value != stored:
                conn.execute("UPDATE jobs SET sponsorship = ? WHERE id = ?", (value, job_id))
                changed += 1
        last_id = rows[-1][0]
        conn.commit()
    meta_set(conn, "sponsorship_redetected", "1")
    conn.commit()
    return changed
