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
# The public feed carries nothing from the application tracker
#
# The feed is served without a token (GET /api/data) and committed to a public
# repository (frontend/public/api-data.json), so it must not say which jobs the
# owner saved, applied to or is interviewing for. The dashboard works the status
# out for itself from the owner's private sources.
# ---------------------------------------------------------------------------

import pytest

# Values that can only come from a tracker row.
_PRIVATE_VALUES = (
    "2031-01-02T03:04:05+00:00",
    "tracker-note-marker",
    "tracker-resume-marker",
)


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


def _track(conn, ext_id, status, content_hash=None):
    applied_at, notes, resume = _PRIVATE_VALUES
    conn.execute(
        "INSERT INTO applications (external_id, title, company, status, saved_at,"
        " applied_at, updated_at, content_hash, notes, resume_version)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (ext_id, "t", "c", status, applied_at, applied_at, applied_at,
         content_hash, notes, resume),
    )


def _tracked_db(tmp_path, status):
    """Two jobs: one the tracker names by id, one only by its content_hash."""
    from storage.db import get_conn, init_db, upsert_job

    db_path = str(tmp_path / "t.db")
    init_db(db_path)
    conn = get_conn(db_path)
    upsert_job(conn, _job("job-by-id"))
    upsert_job(conn, _job("job-by-hash"))
    _track(conn, "job-by-id", status)
    content_hash = conn.execute(
        "SELECT content_hash FROM jobs WHERE external_id = 'job-by-hash'"
    ).fetchone()[0]
    _track(conn, "an-older-posting-id", status, content_hash=content_hash)
    conn.commit()
    conn.close()
    return db_path


def _keys(value):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def _assert_no_tracker_data(data):
    derived = sorted({k for k in _keys(data) if "appli" in k.lower()})
    assert derived == [], f"tracker fields in the public feed: {derived}"
    text = json.dumps(data, default=str)
    for value in _PRIVATE_VALUES:
        assert value not in text


_STATUSES = ["saved", "applied", "interview", "offer", "rejected", "removed"]


@pytest.mark.parametrize("status", _STATUSES)
def test_exported_file_carries_nothing_from_the_tracker(tmp_path, status):
    from export_data import export

    db_path = _tracked_db(tmp_path, status)
    out = tmp_path / "api-data.json"
    returned = export(db_path, str(out), cycle_counter=1)
    written = json.loads(out.read_text())

    for data in (returned, written):
        assert sorted(j["external_id"] for j in data["jobs"]) == ["job-by-hash", "job-by-id"]
        _assert_no_tracker_data(data)


def test_api_data_carries_nothing_from_the_tracker(tmp_path, monkeypatch):
    import server
    from core import scrape_loop
    from core.state import state

    db_path = _tracked_db(tmp_path, "interview")
    monkeypatch.setattr(scrape_loop, "DB_PATH", db_path)
    monkeypatch.setattr(state, "_cached_json", None)
    server.app.config["TESTING"] = True

    resp = server.app.test_client().get("/api/data")

    assert resp.status_code == 200
    data = resp.get_json()
    assert sorted(j["external_id"] for j in data["jobs"]) == ["job-by-hash", "job-by-id"]
    _assert_no_tracker_data(data)


def test_each_job_keeps_its_content_hash(tmp_path):
    """The dashboard uses it to recognise a republished posting."""
    from export_data import export

    db_path = _tracked_db(tmp_path, "applied")
    jobs = export(db_path)["jobs"]

    assert all(len(j["content_hash"]) == 64 for j in jobs)
    assert len({j["content_hash"] for j in jobs}) == 2


def test_feed_lists_up_to_a_thousand_jobs_highest_scores_first(tmp_path):
    from export_data import export
    from storage.db import get_conn, init_db, upsert_job

    db = str(tmp_path / "cap.db")
    init_db(db)
    conn = get_conn(db)
    # 1005 active jobs; job 0 to job 4 score lowest and are the ones left out.
    for n in range(1005):
        upsert_job(conn, _job(f"cap-{n}", relevance_score=round(0.30 + n * 0.0005, 4)))
    conn.commit()
    conn.close()

    out = tmp_path / "out.json"
    export(db, str(out))
    data = json.loads(out.read_text())

    ids = {j["external_id"] for j in data["jobs"]}
    assert len(data["jobs"]) == 1000
    assert data["total_active"] == 1005
    assert not ids & {f"cap-{n}" for n in range(5)}
    assert "cap-1004" in ids


# ---------------------------------------------------------------------------
# What a posting says about visa sponsorship is a fact about the posting
# ---------------------------------------------------------------------------

def test_the_feed_carries_every_value_and_counts_only_offers(tmp_path):
    from export_data import export
    from storage.db import get_conn, init_db, upsert_job

    db_path = str(tmp_path / "t.db")
    init_db(db_path)
    conn = get_conn(db_path)
    upsert_job(conn, _job("not-provided", sponsorship=-1))
    upsert_job(conn, _job("silent", sponsorship=0))
    upsert_job(conn, _job("offered", sponsorship=1))
    conn.commit()
    conn.close()

    data = export(db_path, str(tmp_path / "out.json"))

    # The posting that refuses is listed like any other, with its value.
    assert {j["external_id"]: j["sponsorship"] for j in data["jobs"]} == {
        "not-provided": -1, "silent": 0, "offered": 1}
    assert data["stats"]["h1b_pct"] == 33

