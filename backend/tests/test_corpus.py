"""The shareable corpus snapshot (storage/corpus.py).

Everything runs on temporary databases with made-up postings and no network.
"""
import hashlib
import json
import lzma
import os
import sqlite3
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from search.derive import DERIVE_VERSION, derive_pending
from search.sample import load_sample_corpus
from storage import corpus
from storage.db import meta_set, upsert_job

NOW = datetime(2026, 3, 1, 12, 30, 45, tzinfo=timezone.utc)
DESCRIPTION = "Requirements\n- Python and Spark\n- zqlocalwords pipelines"
EXPECTED_TABLES = {"jobs", "job_family", "job_skill", "company_daily", "meta"}


# --- helpers ---------------------------------------------------------------

def _add(conn, n, company="Acme", title="Senior Data Engineer",
         description=DESCRIPTION, **extra):
    """Store one posting and commit. Returns its external_id."""
    external_id = f"gh-{n}"
    upsert_job(conn, {
        "external_id": external_id, "title": title, "company": company,
        "location": "Remote", "department": "Data",
        "url": f"https://jobs.test/{n}", "ats": "greenhouse",
        "description": description, **extra,
    })
    conn.commit()
    return external_id


def _set(conn, external_id, **values):
    assigned = ", ".join(f"{name} = ?" for name in values)
    conn.execute(f"UPDATE jobs SET {assigned} WHERE external_id = ?",
                 (*values.values(), external_id))
    conn.commit()


def _row(conn, external_id):
    row = conn.execute("SELECT * FROM jobs WHERE external_id = ?", (external_id,)).fetchone()
    return None if row is None else dict(row)


def _derived(conn, external_id):
    """The family and skill rows stored under this posting's id."""
    job_id = _row(conn, external_id)["id"]
    families = conn.execute(
        "SELECT family, weight FROM job_family WHERE job_id = ? ORDER BY family", (job_id,))
    skills = conn.execute(
        "SELECT skill, kind FROM job_skill WHERE job_id = ? ORDER BY skill", (job_id,))
    return [tuple(r) for r in families], [tuple(r) for r in skills]


def _day(conn, company, day, ats="greenhouse", active=1, seen=1, error=None):
    conn.execute(
        "INSERT OR REPLACE INTO company_daily (company, day, ats, fetch_status, "
        "postings_seen, active_count, error) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (company, day, ats, "error" if error else "ok", seen, active, error))
    conn.commit()


def _export(src, out_dir, **kwargs):
    """Export `src`. Returns (manifest, asset path)."""
    kwargs.setdefault("now", NOW)
    manifest = corpus.export_corpus(src, str(out_dir), **kwargs)
    return manifest, os.path.join(str(out_dir), manifest.asset)


def _bytes(asset):
    with lzma.open(asset, "rb") as fh:
        return fh.read()


def _unpack(asset, tmp_path, name="unpacked.db"):
    path = str(tmp_path / name)
    with open(path, "wb") as out:
        out.write(_bytes(asset))
    return path


def _query(path, sql, params=()):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _run(path, *statements):
    conn = sqlite3.connect(path)
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def _columns(path, table):
    return [r[1] for r in _query(path, f"PRAGMA table_info({table})")]


def _tables(path):
    return {r[0] for r in _query(
        path, "SELECT name FROM sqlite_master WHERE type = 'table'")}


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


# --- export ----------------------------------------------------------------

def test_export_drops_fts_personal_tables_and_skill_df(db_conn, tmp_db, out, tmp_path):
    _add(db_conn, 1)
    derive_pending(db_conn)
    path = _unpack(_export(tmp_db, out)[1], tmp_path)

    tables = _tables(path)
    for name in (*corpus.PERSONAL_TABLES, *corpus.DERIVED_TABLES, "scrape_runs", "jobs_fts"):
        assert name not in tables
    assert not [n for n in tables if n.startswith("jobs_fts")]
    assert not _query(path, "SELECT name FROM sqlite_master WHERE type IN ('trigger', 'view')")


def test_export_with_foreign_keys_on_drops_cleanly(db_conn, tmp_db, out, tmp_path):
    assert db_conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    _add(db_conn, 1)
    for node in ("a", "b"):
        db_conn.execute(
            "INSERT INTO resume_node (user_id, id, kind, label, canonical) "
            "VALUES ('legacy', ?, 'skill', 'x', 'x')", (node,))
    db_conn.execute(
        "INSERT INTO resume_edge (user_id, src, dst, kind) "
        "VALUES ('legacy', 'a', 'b', 'used_skill')")
    db_conn.commit()

    path = _unpack(_export(tmp_db, out)[1], tmp_path)

    assert _tables(path) == EXPECTED_TABLES
    assert _query(path, "PRAGMA foreign_key_check") == []
    assert _query(path, "PRAGMA integrity_check") == [("ok",)]


def test_export_keeps_only_allowlisted_tables_and_meta(db_conn, tmp_db, out, tmp_path):
    _add(db_conn, 1)
    db_conn.execute("CREATE TABLE scratch_notes (body TEXT)")
    db_conn.execute("INSERT INTO scratch_notes VALUES ('something')")
    meta_set(db_conn, "home_address", "somewhere")
    meta_set(db_conn, "corpus_generated_at", "2020-01-01T00:00:00+00:00")
    db_conn.commit()

    path = _unpack(_export(tmp_db, out)[1], tmp_path)

    named = {r[0] for r in _query(
        path, "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    assert named == EXPECTED_TABLES
    meta = dict(_query(path, "SELECT key, value FROM meta"))
    assert set(meta) == {"corpus_generated_at", "taxonomy_version"}
    assert meta["corpus_generated_at"] == NOW.isoformat()


def test_export_jobs_has_only_published_columns(db_conn, tmp_db, out, tmp_path):
    _add(db_conn, 1)
    path = _unpack(_export(tmp_db, out)[1], tmp_path)

    assert _columns(path, "jobs") == list(corpus.PUBLISHED_JOB_COLUMNS)
    for name in ("description", "description_hash", "content_hash", "relevance_score",
                 "matched_skills", "sponsorship", "tier"):
        assert name not in _columns(path, "jobs")


def test_export_contains_no_description_text_or_column(db_conn, tmp_db, out, tmp_path):
    # One plain token, so that a leftover search index would show it too.
    sentinel = f"zqsentinel{uuid.uuid4().hex}9"
    _add(db_conn, 1, description=f"Requirements\n- Python\n{sentinel}")
    _manifest, asset = _export(tmp_db, out)
    path = _unpack(asset, tmp_path)

    for table in _tables(path):
        assert "description" not in _columns(path, table)
    assert sentinel.encode() not in _bytes(asset).lower()
    assert sentinel not in (out / "manifest.json").read_text(encoding="utf-8")


def _plant_everywhere(path):
    """Put a distinct marker everywhere that must never be published.

    Returns {marker: where it was put}.
    """
    marks = {}

    def mark(where):
        value = f"zqsentinel{uuid.uuid4().hex}9"
        marks[value] = where
        return value

    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("PRAGMA ignore_check_constraints=ON")
    # Columns a later version might add, including to the published tables.
    for table in ("jobs", "job_family", "job_skill", "company_daily", "meta"):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN private_note TEXT")
    for table in ("job_family", "job_skill", "company_daily", "meta"):
        conn.execute(f"UPDATE {table} SET private_note = ?", (mark(f"{table}.private_note"),))

    for table in (*corpus.PERSONAL_TABLES, *corpus.DERIVED_TABLES, "scrape_runs"):
        conn.execute(f"DELETE FROM {table}")
        names = []
        for _cid, name, declared, _notnull, _default, pk in conn.execute(
                f"PRAGMA table_info({table})").fetchall():
            if pk and declared.upper() == "INTEGER":  # a rowid holds integers only
                continue
            names.append(name)
        assert names, table
        conn.execute(
            f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
            [mark(f"{table}.{name}") for name in names])

    unpublished = [r[1] for r in conn.execute("PRAGMA table_info(jobs)")
                   if r[1] not in corpus.PUBLISHED_JOB_COLUMNS]
    assert {"description", "description_hash", "content_hash", "relevance_score",
            "matched_skills", "sponsorship", "tier", "private_note"} <= set(unpublished)
    for name in unpublished:
        conn.execute(f"UPDATE jobs SET {name} = ?", (mark(f"jobs.{name}"),))

    conn.execute("UPDATE company_daily SET error = ?", (mark("company_daily.error"),))
    for key in ("cycle_counter", "corpus_source", "descriptions_cleaned"):
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                     (key, mark(f"meta.{key}")))
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)",
                 (mark("meta key"), mark("meta value")))

    table = mark("unknown table name")
    conn.execute(f"CREATE TABLE {table} (body TEXT DEFAULT '{mark('column default')}')")
    conn.execute(f"INSERT INTO {table} VALUES (?)", (mark("unknown table row"),))
    conn.execute(f"CREATE VIEW private_view AS SELECT '{mark('view')}' AS body")
    conn.execute("CREATE TRIGGER private_trigger AFTER DELETE ON jobs BEGIN "
                 f"SELECT '{mark('trigger')}'; END")
    conn.execute(f"CREATE INDEX {mark('index name')} ON jobs(title)")
    conn.commit()

    everything = "\n".join(conn.iterdump())
    conn.close()
    missing = [where for value, where in marks.items() if value not in everything]
    assert not missing, f"not planted: {missing}"
    return marks


def test_export_leaves_no_personal_or_error_sentinel_anywhere(db_conn, tmp_db, out):
    _add(db_conn, 1, title="Senior Data Engineer")
    derive_pending(db_conn)
    _day(db_conn, "Acme", "2026-03-01", error="boom")
    db_conn.close()
    marks = _plant_everywhere(tmp_db)

    _manifest, asset = _export(tmp_db, out)

    data = _bytes(asset).lower()
    assert b"senior data engineer" in data  # the search below can find things
    assert sorted(where for value, where in marks.items() if value.encode() in data) == []
    text = (out / "manifest.json").read_text(encoding="utf-8").lower()
    assert "zqsentinel" not in text
    assert sorted(os.listdir(out)) == sorted([os.path.basename(asset), "manifest.json"])


def test_export_leaves_no_working_copy_behind(db_conn, tmp_db, out, tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    _add(db_conn, 1)

    _export(tmp_db, out)
    assert os.listdir(scratch) == []

    meta_set(db_conn, "corpus_source", "sample")
    db_conn.commit()
    with pytest.raises(ValueError):
        _export(tmp_db, out)
    assert os.listdir(scratch) == []


def test_export_keeps_job_family_and_job_skill(db_conn, tmp_db, out, tmp_path):
    _add(db_conn, 9)
    db_conn.execute("DELETE FROM jobs")  # so that ids do not start at 1
    _add(db_conn, 1)
    _add(db_conn, 2, title="Product Designer", description="Figma and Python")
    derive_pending(db_conn)
    path = _unpack(_export(tmp_db, out)[1], tmp_path)

    ids = dict(_query(path, "SELECT external_id, id FROM jobs"))
    for external_id in ("gh-1", "gh-2"):
        assert ids[external_id] == _row(db_conn, external_id)["id"]
        families, skills = _derived(db_conn, external_id)
        assert skills
        assert _query(path, "SELECT family, weight FROM job_family WHERE job_id = ? "
                            "ORDER BY family", (ids[external_id],)) == families
        assert _query(path, "SELECT skill, kind FROM job_skill WHERE job_id = ? "
                            "ORDER BY skill", (ids[external_id],)) == skills


def test_export_derives_before_dropping_descriptions(db_conn, tmp_db, out, tmp_path):
    _add(db_conn, 1)
    assert _row(db_conn, "gh-1")["derived_version"] is None

    path = _unpack(_export(tmp_db, out)[1], tmp_path)

    skills = dict(_query(path, "SELECT skill, kind FROM job_skill"))
    assert skills["python"] == "required" and skills["spark"] == "required"
    assert "data_engineering" in {r[0] for r in _query(path, "SELECT family FROM job_family")}
    assert _query(path, "SELECT derived_version FROM jobs") == [(DERIVE_VERSION,)]
    # The source is only read.
    assert _row(db_conn, "gh-1")["derived_version"] is None
    assert db_conn.execute("SELECT COUNT(*) FROM job_skill").fetchone()[0] == 0


def test_export_blanks_company_daily_error(db_conn, tmp_db, out, tmp_path):
    _add(db_conn, 1)
    _day(db_conn, "Acme", "2026-03-01", active=3, error="zqerrortext: token was refused")

    _manifest, asset = _export(tmp_db, out)
    path = _unpack(asset, tmp_path)

    assert _query(path, "SELECT company, day, fetch_status, active_count, error "
                        "FROM company_daily") == [("Acme", "2026-03-01", "error", 3, None)]
    assert b"zqerrortext" not in _bytes(asset)


def test_export_refuses_sample_data(db_conn, tmp_db, out):
    load_sample_corpus(db_conn)

    with pytest.raises(ValueError, match="sample"):
        _export(tmp_db, out)

    assert not out.exists() or os.listdir(out) == []


def test_export_needs_an_existing_job_database(tmp_path, out):
    with pytest.raises(FileNotFoundError):
        _export(str(tmp_path / "nothing.db"), out)
    assert not (tmp_path / "nothing.db").exists()

    other = str(tmp_path / "other.db")
    _run(other, "CREATE TABLE something (x)")
    with pytest.raises(ValueError):
        _export(other, out)


def test_export_upgrades_an_older_database_in_the_copy_only(tmp_path, out):
    old = str(tmp_path / "old.db")
    _run(old,
         "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, "
         "external_id TEXT UNIQUE NOT NULL, title TEXT NOT NULL, company TEXT NOT NULL, "
         "location TEXT DEFAULT '', department TEXT DEFAULT '', description TEXT DEFAULT '', "
         "url TEXT DEFAULT '', ats TEXT DEFAULT '', is_remote INTEGER DEFAULT 0, "
         "posted_at TEXT DEFAULT '', salary_min INTEGER DEFAULT 0, "
         "salary_max INTEGER DEFAULT 0, relevance_score REAL DEFAULT 0.0, "
         "matched_skills TEXT DEFAULT '', sponsorship INTEGER DEFAULT 0, "
         "first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, "
         "is_active INTEGER DEFAULT 1)",
         "INSERT INTO jobs (external_id, title, company, description, first_seen_at, "
         "last_seen_at) VALUES ('gh-1', 'Data Engineer', 'Acme', 'Python', "
         "'2026-01-01', '2026-01-02')")

    manifest, asset = _export(old, out)

    assert manifest.postings_total == 1
    assert _query(_unpack(asset, tmp_path), "SELECT skill FROM job_skill") == [("python",)]
    assert _query(old, "PRAGMA user_version") == [(0,)]
    assert "derived_version" not in _columns(old, "jobs")


def _exclusions(tmp_path, text):
    path = tmp_path / "exclusions.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_export_honours_exclusions(db_conn, tmp_db, out, tmp_path):
    _add(db_conn, 1, company="Acme")
    _add(db_conn, "takenout", company="Initech", title="Data Scientist")
    _add(db_conn, 3, company="  Globex Corp ")
    for company in ("Acme", "  Globex Corp "):
        _day(db_conn, company, "2026-03-01")
    listed = _exclusions(tmp_path, 'external_ids = ["gh-takenout"]\ncompanies = ["GLOBEX corp"]\n')

    manifest, asset = _export(tmp_db, out, exclusions_path=listed)
    path = _unpack(asset, tmp_path)

    kept = _query(path, "SELECT id, external_id FROM jobs")
    assert [r[1] for r in kept] == ["gh-1"]
    for table in ("job_family", "job_skill"):
        assert {r[0] for r in _query(path, f"SELECT job_id FROM {table}")} == {kept[0][0]}
    assert _query(path, "SELECT company FROM company_daily") == [("Acme",)]
    data = _bytes(asset).lower()
    assert b"globex" not in data and b"gh-takenout" not in data
    assert (manifest.postings_total, manifest.companies) == (1, 1)


def test_exclusions_file_missing_is_empty(db_conn, tmp_db, out, tmp_path):
    missing = str(tmp_path / "no-such-file.toml")
    assert corpus.load_exclusions(missing) == (set(), set())
    assert corpus.load_exclusions(corpus.EXCLUSIONS_PATH) == (set(), set())
    assert corpus.load_exclusions() == (set(), set())
    assert os.path.isfile(corpus.EXCLUSIONS_PATH)

    _add(db_conn, 1)
    manifest, _asset = _export(tmp_db, out, exclusions_path=missing)
    assert manifest.postings_total == 1


def test_load_exclusions_lowers_companies_and_keeps_ids(tmp_path):
    listed = _exclusions(tmp_path, 'external_ids = ["GH-7"]\ncompanies = [" Acme Labs "]\n')
    assert corpus.load_exclusions(listed) == ({"GH-7"}, {"acme labs"})


@pytest.mark.parametrize("text", [
    'company = ["Acme"]\n',            # a mistyped key would exclude nothing
    'companies = "Acme"\n',
    'external_ids = [1, 2]\n',
    'companies = [\n',
])
def test_a_mistake_in_the_exclusions_file_stops_the_export(db_conn, tmp_db, out, tmp_path, text):
    _add(db_conn, 1)
    with pytest.raises(ValueError):
        _export(tmp_db, out, exclusions_path=_exclusions(tmp_path, text))
    assert not out.exists() or os.listdir(out) == []


def test_export_manifest_fields_and_sha256(db_conn, tmp_db, out, tmp_path):
    _add(db_conn, 1, company="Acme")
    _add(db_conn, 2, company="Globex")
    _add(db_conn, 3, company="Initech")
    _set(db_conn, "gh-3", is_active=0)

    manifest, asset = _export(tmp_db, out)

    with open(asset, "rb") as fh:
        packed = fh.read()
    assert manifest.format == "jobscout-corpus"
    assert manifest.schema_version == db_conn.execute("PRAGMA user_version").fetchone()[0]
    assert manifest.generated_at == NOW.isoformat()
    assert manifest.asset == "jobscout-corpus-20260301T123045Z.db.xz"
    assert manifest.sha256 == hashlib.sha256(packed).hexdigest()
    assert manifest.bytes == len(packed)
    assert (manifest.postings_total, manifest.postings_active, manifest.companies) == (3, 2, 2)
    assert manifest.taxonomy_version == 1
    assert "belong to their employers" in manifest.notice
    assert "issue" in manifest.notice and "repository" in manifest.notice
    with open(out / "manifest.json", encoding="utf-8") as fh:
        assert corpus.Manifest(**json.load(fh)) == manifest
    unpacked = _unpack(asset, tmp_path)
    assert _query(unpacked, "PRAGMA user_version") == [(manifest.schema_version,)]


def test_export_states_the_time_in_utc(db_conn, tmp_db, out):
    _add(db_conn, 1)
    ahead = datetime(2026, 3, 1, 18, 0, 45, tzinfo=timezone(timedelta(hours=5, minutes=30)))

    manifest, _asset = _export(tmp_db, out, now=ahead)

    assert manifest.generated_at == "2026-03-01T12:30:45+00:00"
    assert manifest.asset == "jobscout-corpus-20260301T123045Z.db.xz"
