import json
import sqlite3
import tempfile
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def _seed_db(db_path):
    from storage.db import init_db, upsert_job, get_conn
    init_db(db_path)
    conn = get_conn(db_path)
    upsert_job(conn, {
        "external_id": "gh-test-1",
        "title": "Senior Data Engineer",
        "company": "Jane Street",
        "location": "Remote",
        "department": "",
        "description": "Python Spark",
        "url": "https://janestreet.com/apply",
        "ats": "playwright",
        "is_remote": True,
        "posted_at": "2026-04-27",
        "salary_min": 220000,
        "salary_max": 350000,
        "relevance_score": 0.91,
        "matched_skills": ["python", "spark"],
        "sponsorship": False,
        "tier": "platinum",
    })
    conn.commit()
    conn.close()


def test_export_includes_tier_in_jobs():
    with tempfile.TemporaryDirectory() as d:
        db_path = os.path.join(d, "test.db")
        out_path = os.path.join(d, "api-data.json")
        _seed_db(db_path)
        from export_data import export
        export(db_path, out_path, cycle_counter=1)
        with open(out_path) as f:
            data = json.load(f)
        assert len(data["jobs"]) == 1
        job = data["jobs"][0]
        assert job.get("tier") == "platinum", f"Expected tier='platinum', got: {job.get('tier')}"
        assert job.get("salary_max") == 350000


# ---------------------------------------------------------------------------
# application_status in the exported feed
#
# The dashboard dims jobs the user already acted on. The export has to report
# the real status for every tracked job, not only "applied" and "saved".
# ---------------------------------------------------------------------------

import pytest


def _job(ext_id, **extra):
    job = {
        "external_id": ext_id,
        "title": f"Data Engineer {ext_id}",
        "company": f"Company {ext_id}",
        "location": "Remote",
        "department": "",
        "description": f"Python SQL role {ext_id}",
        "url": f"https://example.com/{ext_id}",
        "ats": "greenhouse",
        "is_remote": True,
        "posted_at": "2026-04-27",
        "salary_min": 0,
        "salary_max": 0,
        "relevance_score": 0.8,
        "matched_skills": ["python"],
        "sponsorship": False,
    }
    job.update(extra)
    return job


def _track(conn, ext_id, status, applied_at=None, content_hash=None):
    conn.execute(
        "INSERT INTO applications (external_id, title, company, status, saved_at,"
        " applied_at, updated_at, content_hash) VALUES (?,?,?,?,?,?,?,?)",
        (ext_id, "t", "c", status, "2026-05-01T00:00:00+00:00", applied_at,
         "2026-05-01T00:00:00+00:00", content_hash),
    )


def _export_statuses(db_path, tmp_path):
    from export_data import export

    out = str(tmp_path / "api-data.json")
    export(db_path, out, cycle_counter=1)
    with open(out) as f:
        data = json.load(f)
    return {j["external_id"]: j for j in data["jobs"]}


@pytest.mark.parametrize("status", ["saved", "applied", "interview", "offer", "rejected"])
def test_export_reports_each_real_status(tmp_path, status):
    from storage.db import get_conn, init_db, upsert_job

    db_path = str(tmp_path / "t.db")
    init_db(db_path)
    conn = get_conn(db_path)
    upsert_job(conn, _job("job-a"))
    _track(conn, "job-a", status)
    conn.commit()
    conn.close()
    jobs = _export_statuses(db_path, tmp_path)
    assert jobs["job-a"]["application_status"] == status


def test_export_untracked_and_removed_jobs_have_no_status(tmp_path):
    from storage.db import get_conn, init_db, upsert_job

    db_path = str(tmp_path / "t.db")
    init_db(db_path)
    conn = get_conn(db_path)
    upsert_job(conn, _job("job-none"))
    upsert_job(conn, _job("job-removed"))
    _track(conn, "job-removed", "removed")
    conn.commit()
    conn.close()
    jobs = _export_statuses(db_path, tmp_path)
    assert jobs["job-none"]["application_status"] is None
    assert jobs["job-removed"]["application_status"] is None


def test_export_status_priority_across_rows_for_one_job(tmp_path):
    """Two tracker rows can match one job (same external_id history or the
    same content_hash after a repost). The strongest status wins:
    offer > interview > applied > saved > rejected."""
    from storage.db import get_conn, init_db, upsert_job

    db_path = str(tmp_path / "t.db")
    init_db(db_path)
    conn = get_conn(db_path)

    combos = [
        ("offer", ["rejected", "saved", "applied", "interview"]),
        ("interview", ["rejected", "saved", "applied"]),
        ("applied", ["rejected", "saved"]),
        ("saved", ["rejected"]),
    ]
    expected = {}
    for n, (winner, losers) in enumerate(combos):
        ext = f"job-p{n}"
        upsert_job(conn, _job(ext))
        # Older tracker rows reach the job through its content_hash.
        conn.execute("UPDATE jobs SET content_hash = ? WHERE external_id = ?",
                     (f"hash-{n}", ext))
        _track(conn, f"old-{n}-w", winner, content_hash=f"hash-{n}")
        for k, st in enumerate(losers):
            _track(conn, f"old-{n}-{k}", st, content_hash=f"hash-{n}")
        expected[ext] = winner
    conn.commit()
    conn.close()

    jobs = _export_statuses(db_path, tmp_path)
    for ext, winner in expected.items():
        assert jobs[ext]["application_status"] == winner, ext


def test_export_applied_at_follows_the_tracker_row(tmp_path):
    from storage.db import get_conn, init_db, upsert_job

    db_path = str(tmp_path / "t.db")
    init_db(db_path)
    conn = get_conn(db_path)
    upsert_job(conn, _job("job-i"))
    _track(conn, "job-i", "interview", applied_at="2026-05-02T10:00:00+00:00")
    conn.commit()
    conn.close()
    jobs = _export_statuses(db_path, tmp_path)
    assert jobs["job-i"]["application_status"] == "interview"
    assert jobs["job-i"]["application_applied_at"] == "2026-05-02T10:00:00+00:00"
