"""Load the fictional sample corpus used by the tests and the demo.

Every date in the file is an offset in days, so the corpus never ages out.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, time, timedelta, timezone

from search.taxonomy import normalise_title
from storage.db import meta_set, upsert_job

DEFAULT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir, "config", "sample_corpus.json")

_DAILY_COUNTS = ("postings_seen", "new_count", "closed_count", "active_count")


def _timestamp(day: date) -> str:
    return datetime.combine(day, time(), tzinfo=timezone.utc).isoformat()


def load_sample_corpus(conn: sqlite3.Connection, path: str | None = None,
                       today: date | None = None) -> int:
    """Write the sample postings and company history. Returns postings inserted.

    Loading again moves the dates forward to ``today`` and inserts no postings.
    The history of the companies in the file is replaced, not added to. Commits.
    """
    today = today or datetime.now(timezone.utc).date()
    with open(path or DEFAULT_PATH, encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("format") != "jobscout-sample" or data.get("version") != 1:
        raise ValueError("not a jobscout-sample version 1 file")

    inserted = 0
    with conn:
        for posting in data["postings"]:
            if upsert_job(conn, posting) == "new":
                inserted += 1
            published = _timestamp(today - timedelta(days=posting["age_days"]))
            conn.execute(
                "UPDATE jobs SET norm_title = ?, ats_published_at = ?, first_seen_at = ?, "
                "last_seen_at = ? WHERE external_id = ?",
                (normalise_title(posting["title"]), published, published,
                 _timestamp(today), posting["external_id"]),
            )
        # Rows are keyed by day, so an earlier load would otherwise stay behind.
        conn.executemany(
            "DELETE FROM company_daily WHERE company = ?",
            [(company,) for company in {row["company"] for row in data["company_daily"]}])
        for row in data["company_daily"]:
            conn.execute(
                "INSERT OR REPLACE INTO company_daily "
                "(company, day, ats, fetch_status, %s) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                % ", ".join(_DAILY_COUNTS),
                (row["company"], (today - timedelta(days=row["days_ago"])).isoformat(),
                 row["ats"], row["fetch_status"], *(row[name] for name in _DAILY_COUNTS)),
            )
        meta_set(conn, "corpus_source", "sample")
    return inserted
