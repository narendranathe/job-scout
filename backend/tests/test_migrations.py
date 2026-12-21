"""Schema migrations: versioning, corpus tables, full-text index, profile graph."""
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from storage import migrations  # noqa: E402


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    # Never read the real api-data.json: point it at a path that does not exist.
    monkeypatch.setattr(migrations, "LEGACY_API_DATA_PATH", str(tmp_path / "missing-api-data.json"))
    return str(tmp_path / "test.db")


def _conn(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _master(path):
    with sqlite3.connect(path) as conn:
        return sorted(conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master"
        ).fetchall(), key=lambda r: (r[0], r[1]))


def _cols(path, table):
    with sqlite3.connect(path) as conn:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


LEGACY_DDL = """
CREATE TABLE jobs (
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
    is_active INTEGER DEFAULT 1
);
CREATE TABLE scrape_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    companies_scraped INTEGER DEFAULT 0,
    jobs_found INTEGER DEFAULT 0,
    new_jobs INTEGER DEFAULT 0,
    updated_jobs INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0,
    status TEXT DEFAULT 'running'
);
"""


def _make_legacy(path, jobs=3, runs=0):
    conn = sqlite3.connect(path)
    for stmt in LEGACY_DDL.split(";"):
        if stmt.strip():
            conn.execute(stmt)
    for i in range(jobs):
        conn.execute(
            "INSERT INTO jobs (external_id, title, company, description, first_seen_at, last_seen_at) "
            "VALUES (?, ?, ?, ?, 'now', 'now')",
            (f"ext-{i}", f"Senior Engineer {i}", "Acme", "builds pipelines"),
        )
    for _ in range(runs):
        conn.execute("INSERT INTO scrape_runs (started_at) VALUES ('now')")
    conn.commit()
    conn.close()


def _add_job(conn, ext="j1", title="Data Engineer", description="python spark"):
    cur = conn.execute(
        "INSERT INTO jobs (external_id, title, company, location, department, description, "
        "first_seen_at, last_seen_at) VALUES (?, ?, 'Acme', 'Remote', 'Data', ?, 'now', 'now')",
        (ext, title, description),
    )
    return cur.lastrowid


def test_migrate_fresh_db_reaches_version_3(db_path):
    assert migrations.migrate(db_path) == 3
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


def test_migrate_is_idempotent(db_path):
    assert migrations.migrate(db_path) == 3
    before = _master(db_path)
    assert migrations.migrate(db_path) == 3
    assert _master(db_path) == before


def test_second_run_executes_no_numbered_step(db_path, monkeypatch):
    migrations.migrate(db_path)
    calls = []

    def spy(conn):
        calls.append(1)

    monkeypatch.setattr(migrations, "MIGRATIONS", [(n, spy) for n, _ in migrations.MIGRATIONS])
    assert migrations.migrate(db_path) == 3
    assert calls == []


def test_fresh_db_has_user_id_on_applications_and_resume_versions(db_path):
    migrations.migrate(db_path)
    assert "user_id" in _cols(db_path, "applications")
    assert "user_id" in _cols(db_path, "resume_versions")
    with sqlite3.connect(db_path) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_applications_user_id" in names
    assert "idx_resume_versions_user_id" in names


def test_jobs_fts_column_order(db_path):
    migrations.migrate(db_path)
    assert _cols(db_path, "jobs_fts") == ["title", "company", "department", "location", "description"]


def test_migrate_upgrades_legacy_db_with_rows(db_path):
    _make_legacy(db_path, jobs=3)
    assert migrations.migrate(db_path) == 3
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
        found = conn.execute(
            "SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH '\"engineer\"'"
        ).fetchall()
    assert len(found) == 3
    cols = _cols(db_path, "jobs")
    for name in (
        "tier", "content_hash", "cycles_missing", "description_hash", "ats_published_at",
        "closed_at", "norm_title", "seniority", "is_manager", "derived_version",
    ):
        assert name in cols


def test_fts_update_trigger_ignores_non_text_columns(db_path):
    migrations.migrate(db_path)
    conn = _conn(db_path)
    _add_job(conn)
    conn.commit()
    before = conn.total_changes
    conn.execute("UPDATE jobs SET last_seen_at = 'later' WHERE external_id = 'j1'")
    assert conn.total_changes - before == 1
    conn.close()


def test_fts_update_trigger_reindexes_text_change(db_path):
    migrations.migrate(db_path)
    conn = _conn(db_path)
    job_id = _add_job(conn, title="Data Engineer")
    conn.commit()
    before = conn.total_changes
    conn.execute("UPDATE jobs SET title = 'Platform Architect' WHERE id = ?", (job_id,))
    assert conn.total_changes - before > 1
    new = conn.execute("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH '\"architect\"'").fetchall()
    old = conn.execute(
        "SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH 'title : \"engineer\"'"
    ).fetchall()
    assert [r[0] for r in new] == [job_id]
    assert old == []
    conn.close()


def test_job_delete_cascades_to_family_and_skill(db_path):
    migrations.migrate(db_path)
    conn = _conn(db_path)
    job_id = _add_job(conn)
    conn.execute("INSERT INTO job_family (job_id, family, weight) VALUES (?, 'data', 1.0)", (job_id,))
    conn.execute("INSERT INTO job_skill (job_id, skill, kind) VALUES (?, 'python', 'required')", (job_id,))
    conn.commit()
    conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM job_family").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM job_skill").fetchone()[0] == 0
    conn.close()


def test_failed_step_rolls_back_and_keeps_version(db_path, monkeypatch):
    migrations.migrate(db_path)

    def boom(conn):
        conn.execute("CREATE TABLE half_done (x INTEGER)")
        raise ValueError("step 4 failed")

    monkeypatch.setattr(migrations, "MIGRATIONS", [*migrations.MIGRATIONS, (4, boom)])
    with pytest.raises(ValueError):
        migrations.migrate(db_path)
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'half_done'"
        ).fetchone() is None


def test_missing_fts5_raises_runtime_error(db_path, monkeypatch):
    monkeypatch.setattr(migrations, "fts5_available", lambda conn: False)
    with pytest.raises(RuntimeError, match="FTS5"):
        migrations.migrate(db_path)


def _cycle_counter(path):
    with sqlite3.connect(path) as conn:
        return conn.execute("SELECT value FROM meta WHERE key = 'cycle_counter'").fetchone()[0]


def test_cycle_counter_seeded_from_scrape_runs(db_path):
    _make_legacy(db_path, jobs=0, runs=7)
    migrations.migrate(db_path)
    assert _cycle_counter(db_path) == "7"


def test_cycle_counter_seeded_from_api_data_json(db_path, tmp_path, monkeypatch):
    api = tmp_path / "api-data.json"
    api.write_text(json.dumps({"metadata": {"cycle_counter": 336}}))
    monkeypatch.setattr(migrations, "LEGACY_API_DATA_PATH", str(api))
    _make_legacy(db_path, jobs=0, runs=2)
    migrations.migrate(db_path)
    assert _cycle_counter(db_path) == "336"


def test_cycle_counter_falls_back_when_api_data_is_not_json(db_path, tmp_path, monkeypatch):
    api = tmp_path / "api-data.json"
    api.write_text("not json")
    monkeypatch.setattr(migrations, "LEGACY_API_DATA_PATH", str(api))
    _make_legacy(db_path, jobs=0, runs=4)
    migrations.migrate(db_path)
    assert _cycle_counter(db_path) == "4"


def test_fresh_db_does_not_read_legacy_api_data(db_path, tmp_path, monkeypatch):
    api = tmp_path / "api-data.json"
    api.write_text(json.dumps({"metadata": {"cycle_counter": 336}}))
    monkeypatch.setattr(migrations, "LEGACY_API_DATA_PATH", str(api))
    opened = []
    real_open = open

    def spy_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", spy_open)
    migrations.migrate(db_path)
    monkeypatch.undo()
    assert str(api) not in opened
    assert _cycle_counter(db_path) == "0"


def test_company_daily_accepts_partial_status(db_path):
    migrations.migrate(db_path)
    conn = _conn(db_path)
    conn.execute(
        "INSERT INTO company_daily (company, day, fetch_status) VALUES ('Acme', '2026-01-01', 'partial')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO company_daily (company, day, fetch_status) VALUES ('Acme', '2026-01-02', 'bogus')"
        )
    conn.close()


def test_profile_graph_tables_exist(db_path):
    migrations.migrate(db_path)
    with sqlite3.connect(db_path) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"resume_node", "resume_edge", "user_feedback"} <= names
    assert "graph_updated_at" in _cols(db_path, "user_profile")


def test_add_column_if_missing_reports_whether_it_added(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t (a INTEGER)")
    assert migrations.add_column_if_missing(conn, "t", "b", "TEXT DEFAULT 'x'") is True
    assert migrations.add_column_if_missing(conn, "t", "b", "TEXT DEFAULT 'x'") is False
    conn.close()
