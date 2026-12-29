"""export_data.py reports the true active-job count next to the capped feed."""

from __future__ import annotations

import sqlite3

import export_data


def _make_db(path, n_active, n_inactive=0):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, external_id TEXT, title TEXT, company TEXT, "
        "location TEXT, description TEXT, url TEXT, ats TEXT, is_remote INTEGER, posted_at TEXT, "
        "salary_min INTEGER, salary_max INTEGER, relevance_score REAL, matched_skills TEXT, "
        "sponsorship INTEGER, first_seen_at TEXT, last_seen_at TEXT, is_active INTEGER, content_hash TEXT)"
    )
    conn.execute(
        "CREATE TABLE applications (id INTEGER PRIMARY KEY, external_id TEXT, status TEXT, "
        "applied_at TEXT, content_hash TEXT)"
    )
    for i in range(n_active):
        conn.execute(
            "INSERT INTO jobs (external_id, title, company, is_active, relevance_score) VALUES (?, 'Data Engineer', 'c', 1, 0.5)",
            (f"a{i}",),
        )
    for i in range(n_inactive):
        conn.execute(
            "INSERT INTO jobs (external_id, title, company, is_active, relevance_score) VALUES (?, 'Data Engineer', 'c', 0, 0.5)",
            (f"i{i}",),
        )
    conn.commit()
    conn.close()


def test_total_active_counts_beyond_the_500_row_cap(tmp_path):
    db = str(tmp_path / "jobs.db")
    _make_db(db, 520, n_inactive=7)
    data = export_data.export(db)
    assert len(data["jobs"]) == 500  # the cap is unchanged
    assert data["total_active"] == 520  # inactive rows are not counted
    assert data["stats"]["total_jobs"] == 500  # existing fields keep their meaning


def test_total_active_equals_feed_size_below_the_cap(tmp_path):
    db = str(tmp_path / "jobs.db")
    _make_db(db, 12)
    assert export_data.export(db)["total_active"] == 12


def test_empty_export_has_total_active_zero(tmp_path):
    assert export_data.export(str(tmp_path / "missing.db"))["total_active"] == 0
