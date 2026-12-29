"""upsert_job change detection, get_conn path/pragma handling, and meta helpers."""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from storage import db, migrations  # noqa: E402


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(migrations, "LEGACY_API_DATA_PATH", str(tmp_path / "missing.json"))
    path = str(tmp_path / "jobs.db")
    db.init_db(path)
    c = db.get_conn(path)
    yield c
    c.close()


def make_job(**over):
    job = {
        "external_id": "ext-1",
        "title": "Data Engineer",
        "company": "Acme",
        "location": "Remote",
        "department": "Data",
        "description": "python and spark",
        "url": "https://example.com/1",
        "ats": "greenhouse",
        "is_remote": True,
        "salary_min": 100,
        "salary_max": 200,
        "sponsorship": False,
        "tier": "tier1",
    }
    job.update(over)
    return job


def _row(conn, ext="ext-1"):
    return conn.execute("SELECT * FROM jobs WHERE external_id = ?", (ext,)).fetchone()


def test_upsert_returns_new_unchanged_updated(conn):
    job = make_job()
    assert db.upsert_job(conn, job) == "new"
    assert db.upsert_job(conn, job) == "unchanged"
    job["description"] = "python, spark and kafka"
    assert db.upsert_job(conn, job) == "updated"
    assert db.upsert_job(conn, job) == "unchanged"
    assert _row(conn)["description"] == "python, spark and kafka"


def test_unchanged_sighting_does_not_touch_fts(conn):
    job = make_job()
    db.upsert_job(conn, job)
    conn.commit()
    before = conn.total_changes
    assert db.upsert_job(conn, job) == "unchanged"
    assert conn.total_changes - before == 1


def test_content_change_nulls_derived_version_and_score(conn):
    job = make_job(relevance_score=0.8)
    db.upsert_job(conn, job)
    conn.execute("UPDATE jobs SET derived_version = 5 WHERE external_id = 'ext-1'")
    job2 = make_job(title="Staff Data Engineer")
    assert db.upsert_job(conn, job2) == "updated"
    row = _row(conn)
    assert row["derived_version"] is None
    assert row["relevance_score"] is None
    assert row["title"] == "Staff Data Engineer"


def test_content_change_with_score_keeps_the_given_score(conn):
    db.upsert_job(conn, make_job(relevance_score=0.8))
    assert db.upsert_job(conn, make_job(title="Staff", relevance_score=0.6)) == "updated"
    assert _row(conn)["relevance_score"] == pytest.approx(0.6)


def test_sighting_reactivates_and_clears_closed_at(conn):
    job = make_job()
    db.upsert_job(conn, job)
    conn.execute(
        "UPDATE jobs SET is_active = 0, closed_at = '2026-01-01', cycles_missing = 3 "
        "WHERE external_id = 'ext-1'"
    )
    assert db.upsert_job(conn, job) == "unchanged"
    row = _row(conn)
    assert row["is_active"] == 1
    assert row["closed_at"] is None
    assert row["cycles_missing"] == 0


def test_score_written_only_when_provided(conn):
    db.upsert_job(conn, make_job(external_id="a"))
    assert _row(conn, "a")["relevance_score"] is None
    assert _row(conn, "a")["matched_skills"] is None
    db.upsert_job(conn, make_job(external_id="b", relevance_score=0.7, matched_skills=["python"]))
    row = _row(conn, "b")
    assert row["relevance_score"] == pytest.approx(0.7)
    assert row["matched_skills"] == '["python"]'


def test_upsert_persists_norm_title_and_ats_published_at(conn):
    db.upsert_job(conn, make_job(norm_title="data engineer", ats_published_at="2026-02-01T00:00:00Z"))
    row = _row(conn)
    assert row["norm_title"] == "data engineer"
    assert row["ats_published_at"] == "2026-02-01T00:00:00Z"
    db.upsert_job(conn, make_job(external_id="ext-2"))
    assert _row(conn, "ext-2")["norm_title"] == ""
    # norm_title is not a content field.
    assert db.upsert_job(conn, make_job(norm_title="something else",
                                        ats_published_at="2026-02-01T00:00:00Z")) == "unchanged"


def test_upsert_stores_hashes(conn):
    db.upsert_job(conn, make_job())
    row = _row(conn)
    import hashlib
    assert row["description_hash"] == hashlib.sha256(b"python and spark").hexdigest()
    assert row["content_hash"]


@pytest.mark.parametrize("missing", ["external_id", "title", "company"])
def test_upsert_requires_identity_fields(conn, missing):
    job = make_job()
    del job[missing]
    with pytest.raises(ValueError):
        db.upsert_job(conn, job)
    job[missing] = ""
    with pytest.raises(ValueError):
        db.upsert_job(conn, job)


def test_get_conn_resolves_db_path_env_at_call_time(tmp_path, monkeypatch):
    first = str(tmp_path / "first.db")
    second = str(tmp_path / "second.db")
    monkeypatch.setenv("DB_PATH", first)
    c1 = db.get_conn()
    c1.execute("CREATE TABLE t (x)")
    c1.commit()
    c1.close()
    monkeypatch.setenv("DB_PATH", second)
    c2 = db.get_conn()
    c2.execute("CREATE TABLE u (x)")
    c2.commit()
    c2.close()
    with sqlite3.connect(first) as a, sqlite3.connect(second) as b:
        assert [r[0] for r in a.execute("SELECT name FROM sqlite_master")] == ["t"]
        assert [r[0] for r in b.execute("SELECT name FROM sqlite_master")] == ["u"]


def test_get_conn_sets_busy_timeout_and_synchronous(tmp_path):
    c = db.get_conn(str(tmp_path / "p.db"))
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert c.execute("PRAGMA synchronous").fetchone()[0] == 1
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()


def test_meta_get_set_round_trip(conn):
    assert db.meta_get(conn, "nope") is None
    assert db.meta_get(conn, "nope", "dflt") == "dflt"
    db.meta_set(conn, "k", "v1")
    assert db.meta_get(conn, "k") == "v1"
    db.meta_set(conn, "k", "v2")
    assert db.meta_get(conn, "k") == "v2"


def test_unchanged_sighting_refreshes_score(tmp_path, monkeypatch):
    monkeypatch.setattr(migrations, "LEGACY_API_DATA_PATH", str(tmp_path / "none.json"))
    path = str(tmp_path / "score.db")
    db.init_db(path)
    conn = db.get_conn(path)
    job = {"external_id": "s1", "title": "Data Engineer", "company": "Acme",
           "relevance_score": 0.5, "matched_skills": ["sql"]}
    db.upsert_job(conn, job)
    result = db.upsert_job(conn, {**job, "relevance_score": 0.9, "matched_skills": ["sql", "python"]})
    row = conn.execute("SELECT relevance_score, matched_skills FROM jobs").fetchone()
    conn.close()
    assert result == "unchanged"
    assert row[0] == 0.9
    assert "python" in row[1]
