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
from datetime import date, datetime, timedelta, timezone

import pytest

from core import ingest, visibility
from search.derive import DERIVE_VERSION, derive_pending
from search.models import SearchRequest
from search.sample import load_sample_corpus
from search.service import search
from storage import corpus
from storage.db import get_conn, init_db, meta_get, meta_set, upsert_job

NOW = datetime(2026, 3, 1, 12, 30, 45, tzinfo=timezone.utc)
DESCRIPTION = "Requirements\n- Python and Spark\n- zqlocalwords pipelines"
EMPTY_HASH = hashlib.sha256(b"").hexdigest()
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


def _repack(db_path, asset):
    with open(db_path, "rb") as fh, lzma.open(asset, "wb") as out:
        out.write(fh.read())
    return asset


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


def _attached(conn):
    return [r[1] for r in conn.execute("PRAGMA database_list")]


@pytest.fixture
def new_db(tmp_path):
    """Make further migrated databases. Returns (path, connection)."""
    opened = []

    def make(name="user.db"):
        path = str(tmp_path / name)
        init_db(path)
        conn = get_conn(path)
        opened.append(conn)
        return path, conn

    yield make
    for conn in opened:
        conn.close()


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


# --- import ----------------------------------------------------------------

def test_import_into_empty_db_round_trip(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1, salary_min=100000, salary_max=150000)
    _add(db_conn, 2, company="Globex", is_remote=True)
    derive_pending(db_conn)
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()

    stats = corpus.import_corpus(user, asset)

    assert stats == corpus.SyncStats(inserted=2, updated=0, unchanged=0, company_days=0)
    for external_id in ("gh-1", "gh-2"):
        theirs, mine = _row(db_conn, external_id), _row(user, external_id)
        for name in corpus.PUBLISHED_JOB_COLUMNS:
            if name != "id":
                assert mine[name] == theirs[name], name
    assert meta_get(user, "corpus_n") == "2"
    assert "src" not in _attached(user)
    assert not user.in_transaction
    assert corpus.import_corpus(user, asset) == corpus.SyncStats(0, 0, 2, 0)


def test_import_makes_postings_searchable(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1, title="Zymurgy Data Engineer")
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()

    corpus.import_corpus(user, asset)

    hits = user.execute(
        "SELECT COUNT(*) FROM jobs_fts WHERE jobs_fts MATCH 'zymurgy'").fetchone()[0]
    assert hits == 1
    found = search(user, SearchRequest(text="zymurgy"))
    assert [r.job.external_id for r in found.results] == ["gh-1"]
    assert found.corpus.source == "sync"
    assert found.corpus.generated_at == NOW.isoformat()


def test_imported_rows_are_not_scored(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1, relevance_score=0.9, matched_skills=["python"])
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()

    corpus.import_corpus(user, asset)

    visibility.register(user)
    assert _row(user, "gh-1")["relevance_score"] is None
    assert visibility.visible_posting(user, "gh-1") is None


def test_imported_row_description_is_empty_with_empty_hash(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()

    corpus.import_corpus(user, asset)

    row = _row(user, "gh-1")
    assert row["description"] == ""
    assert row["description_hash"] == EMPTY_HASH == corpus.EMPTY_DESCRIPTION_HASH
    assert row["relevance_score"] is None
    assert row["content_hash"] is None


def test_local_scrape_fills_description_after_import(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    corpus.import_corpus(user, asset)

    outcome = upsert_job(user, {
        "external_id": "gh-1", "title": "Senior Data Engineer", "company": "Acme",
        "description": "Fetched here: Kafka."})
    user.commit()

    assert outcome == "updated"
    assert _row(user, "gh-1")["description"] == "Fetched here: Kafka."


def test_import_keeps_local_description(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1, title="Lead Data Engineer")
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    _add(user, 1, description="My own copy: Kafka and Airflow.")
    derive_pending(user)
    _set(user, "gh-1", last_seen_at="2000-01-01T00:00:00+00:00")
    before, derived_before = _row(user, "gh-1"), _derived(user, "gh-1")

    stats = corpus.import_corpus(user, asset)

    row = _row(user, "gh-1")
    assert stats.updated == 1
    assert row["title"] == "Lead Data Engineer"
    for name in ("description", "description_hash", "content_hash"):
        assert row[name] == before[name]
    assert _derived(user, "gh-1") == derived_before


def test_import_marks_updated_rows_for_derive_and_rescore(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    _add(db_conn, 2)
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    _add(user, 1, relevance_score=0.9)
    _add(user, 2, description="", relevance_score=0.9)
    derive_pending(user)
    for external_id in ("gh-1", "gh-2"):
        _set(user, external_id, last_seen_at="2000-01-01T00:00:00+00:00")

    corpus.import_corpus(user, asset)

    with_text, without_text = _row(user, "gh-1"), _row(user, "gh-2")
    assert with_text["relevance_score"] is None and without_text["relevance_score"] is None
    assert with_text["derived_version"] is None
    assert without_text["derived_version"] == DERIVE_VERSION


def test_import_carries_families_and_skills_for_rows_without_description(
        db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    _add(db_conn, 2, title="Data Scientist", description="Requirements\n- SQL and pandas")
    derive_pending(db_conn)
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    for n in range(100, 105):  # so that local ids differ from snapshot ids
        _add(user, n, company="Globex", description="Figma")
    derive_pending(user)

    corpus.import_corpus(user, asset)

    for external_id in ("gh-1", "gh-2"):
        assert _row(user, external_id)["id"] != _row(db_conn, external_id)["id"]
        assert _derived(user, external_id) == _derived(db_conn, external_id)
        assert _row(user, external_id)["derived_version"] == DERIVE_VERSION
    assert derive_pending(user) == 0


def test_import_keeps_newer_last_seen_at(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1, title="Old Title")
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    _add(user, 1, title="New Title", description="")
    _set(user, "gh-1", last_seen_at="2999-01-01T00:00:00+00:00",
         first_seen_at="2000-01-01T00:00:00+00:00")
    before = _row(user, "gh-1")

    stats = corpus.import_corpus(user, asset)

    assert _row(user, "gh-1") == before
    assert stats == corpus.SyncStats(inserted=0, updated=0, unchanged=1, company_days=0)


def test_import_keeps_earliest_first_seen_at(db_conn, tmp_db, out, new_db):
    for n, first in ((1, "2026-01-10"), (2, "2026-01-01"), (3, "2026-01-01")):
        _add(db_conn, n)
        _set(db_conn, f"gh-{n}", first_seen_at=f"{first}T00:00:00+00:00",
             last_seen_at="2026-02-01T00:00:00+00:00")
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    for n, last in ((1, "2026-01-20"), (2, "2026-01-20"), (3, "2026-02-20")):
        _add(user, n)
        _set(user, f"gh-{n}", first_seen_at="2026-01-05T00:00:00+00:00",
             last_seen_at=f"{last}T00:00:00+00:00")

    stats = corpus.import_corpus(user, asset)

    first = {n: _row(user, f"gh-{n}")["first_seen_at"][:10] for n in (1, 2, 3)}
    # 1: the local date is earlier and stays. 2 and 3: the snapshot's is earlier,
    # whether or not the rest of the snapshot row is newer.
    assert first == {1: "2026-01-05", 2: "2026-01-01", 3: "2026-01-01"}
    assert _row(user, "gh-3")["last_seen_at"][:10] == "2026-02-20"
    assert (stats.inserted, stats.updated, stats.unchanged) == (0, 3, 0)


def _miss(conn, seen):
    closed = ingest.close_missing(conn, "Acme", set(seen))
    conn.commit()
    return closed


def test_import_closes_an_already_synced_posting(db_conn, tmp_db, tmp_path, new_db):
    _add(db_conn, 1)
    _add(db_conn, 2)
    _path, user = new_db()
    corpus.import_corpus(user, _export(tmp_db, tmp_path / "open")[1])

    _miss(db_conn, {"gh-1"})
    stats = corpus.import_corpus(user, _export(tmp_db, tmp_path / "missed")[1])
    assert (stats.updated, stats.unchanged) == (1, 1)
    assert (_row(user, "gh-2")["cycles_missing"], _row(user, "gh-2")["is_active"]) == (1, 1)

    assert _miss(db_conn, {"gh-1"}) == 1
    stats = corpus.import_corpus(user, _export(tmp_db, tmp_path / "closed")[1])
    assert (stats.updated, stats.unchanged) == (1, 1)
    mine, theirs = _row(user, "gh-2"), _row(db_conn, "gh-2")
    assert (mine["is_active"], mine["cycles_missing"]) == (0, 2)
    assert mine["closed_at"] == theirs["closed_at"] is not None
    assert _row(user, "gh-1")["is_active"] == 1
    assert meta_get(user, "corpus_n") == "1"


def test_import_closes_a_posting_closed_without_a_miss(db_conn, tmp_db, tmp_path, new_db):
    _add(db_conn, 1)
    _path, user = new_db()
    corpus.import_corpus(user, _export(tmp_db, tmp_path / "open")[1])
    # A switched-off board closes by age, which counts no miss.
    _set(db_conn, "gh-1", is_active=0, closed_at="2026-02-02T00:00:00+00:00")

    stats = corpus.import_corpus(user, _export(tmp_db, tmp_path / "closed")[1])

    assert stats.updated == 1
    assert _row(user, "gh-1")["is_active"] == 0
    assert _row(user, "gh-1")["closed_at"] == "2026-02-02T00:00:00+00:00"


def test_import_does_not_reopen_a_closed_posting(db_conn, tmp_db, tmp_path, new_db):
    _add(db_conn, 1)
    _add(db_conn, 2)
    _manifest, older = _export(tmp_db, tmp_path / "open")
    _miss(db_conn, {"gh-1"})
    _miss(db_conn, {"gh-1"})
    _path, user = new_db()
    corpus.import_corpus(user, older)
    corpus.import_corpus(user, _export(tmp_db, tmp_path / "closed")[1])
    closed = _row(user, "gh-2")
    assert closed["is_active"] == 0

    stats = corpus.import_corpus(user, older)

    assert _row(user, "gh-2") == closed
    assert (stats.updated, stats.unchanged) == (0, 2)


def test_import_reopens_a_posting_seen_again(db_conn, tmp_db, tmp_path, new_db):
    _add(db_conn, 1)
    _miss(db_conn, set())
    _miss(db_conn, set())
    _path, user = new_db()
    corpus.import_corpus(user, _export(tmp_db, tmp_path / "closed")[1])
    assert _row(user, "gh-1")["is_active"] == 0

    _add(db_conn, 1)  # listed again, which moves last_seen_at on
    stats = corpus.import_corpus(user, _export(tmp_db, tmp_path / "back")[1])

    row = _row(user, "gh-1")
    assert stats.updated == 1
    assert (row["is_active"], row["closed_at"], row["cycles_missing"]) == (1, None, 0)


def test_posting_closes_across_two_snapshot_round_trips(db_conn, tmp_db, tmp_path, new_db):
    _add(db_conn, 1)
    _add(db_conn, 2)
    second_path, second = new_db("second.db")
    corpus.import_corpus(second, _export(tmp_db, tmp_path / "first")[1])
    assert _miss(second, {"gh-1"}) == 0

    _third_path, third = new_db("third.db")
    corpus.import_corpus(third, _export(second_path, tmp_path / "again")[1])
    assert _miss(third, {"gh-1"}) == 1

    assert _row(third, "gh-2")["is_active"] == 0
    assert _row(third, "gh-2")["closed_at"]
    assert _row(third, "gh-1")["is_active"] == 1


def test_import_accepts_snapshot_missing_newer_columns(db_conn, tmp_db, out, tmp_path, new_db):
    _add(db_conn, 1)
    _manifest, asset = _export(tmp_db, out)
    path = _unpack(asset, tmp_path)
    missing = ("ats_published_at", "cycles_missing", "closed_at", "is_active",
               "derived_version", "seniority")
    _run(path, *(f"ALTER TABLE jobs DROP COLUMN {name}" for name in missing),
         # An older export might still carry text; it is not copied.
         "ALTER TABLE jobs ADD COLUMN description TEXT DEFAULT 'zqsnapshottext'",
         "DROP TABLE job_family", "DROP TABLE job_skill",
         "DROP TABLE company_daily", "DROP TABLE meta")
    old = _repack(path, str(tmp_path / "old.db.xz"))
    _path, user = new_db()

    assert corpus.import_corpus(user, old).inserted == 1
    assert corpus.import_corpus(user, old).unchanged == 1

    row = _row(user, "gh-1")
    assert (row["title"], row["description"], row["is_active"]) == ("Senior Data Engineer", "", 1)
    assert row["derived_version"] is None
    assert meta_get(user, "corpus_source") == "sync"


def test_import_recomputes_skill_df(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    _add(db_conn, 2, description="Requirements\n- Python")
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    _add(user, 50, company="Globex", description="Requirements\n- Python and Kafka")
    derive_pending(user)
    user.execute("INSERT INTO skill_df VALUES ('cobol', 40)")
    user.commit()

    corpus.import_corpus(user, asset)

    df = dict(tuple(r) for r in user.execute("SELECT skill, df FROM skill_df"))
    assert df == {"python": 3, "spark": 1, "kafka": 1}
    assert meta_get(user, "corpus_n") == "3"


def _plant_personal(conn):
    # A migrated database already has this row.
    conn.execute("UPDATE user_profile SET resume_text = 'resume words' WHERE user_id = 'legacy'")
    conn.execute(
        "INSERT INTO applications (external_id, title, company, notes, saved_at, updated_at) "
        "VALUES ('gh-1', 'Senior Data Engineer', 'Acme', 'call back', '2026-01-01', '2026-01-01')")
    conn.execute(
        "INSERT INTO resume_versions (version_key, display_name, resume_text) "
        "VALUES ('v1', 'First', 'resume words')")
    for node in ("a", "b"):
        conn.execute(
            "INSERT INTO resume_node (user_id, id, kind, label, canonical) "
            "VALUES ('legacy', ?, 'skill', 'Python', 'python')", (node,))
    conn.execute(
        "INSERT INTO resume_edge (user_id, src, dst, kind) VALUES ('legacy', 'a', 'b', 'used_skill')")
    conn.execute(
        "INSERT INTO user_feedback (user_id, action, target_kind, target, created_at) "
        "VALUES ('legacy', 'hide', 'job', 'gh-1', '2026-01-01')")
    conn.commit()


def _personal_rows(conn):
    return {table: [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in corpus.PERSONAL_TABLES}


def test_import_never_touches_personal_tables(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    _plant_personal(user)
    before = _personal_rows(user)
    assert all(before.values())
    touched = set()

    def watch(action, first, second, database, trigger):
        if first in corpus.PERSONAL_TABLES:
            touched.add((action, first))
        return sqlite3.SQLITE_OK

    user.set_authorizer(watch)
    corpus.import_corpus(user, asset)
    user.set_authorizer(None)

    assert touched == set()
    assert _personal_rows(user) == before


def test_import_rejects_sha_mismatch(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    manifest, asset = _export(tmp_db, out)
    _path, user = new_db()

    with pytest.raises(ValueError, match="sha256"):
        corpus.import_corpus(user, asset, expected_sha256="0" * 64)
    assert user.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0

    stats = corpus.import_corpus(user, asset, expected_sha256=manifest.sha256.upper())
    assert stats.inserted == 1


def test_import_rejects_newer_schema(db_conn, tmp_db, out, tmp_path, new_db):
    _add(db_conn, 1)
    manifest, asset = _export(tmp_db, out)
    path = _unpack(asset, tmp_path)
    _run(path, f"PRAGMA user_version = {manifest.schema_version + 1}")
    newer = _repack(path, str(tmp_path / "newer.db.xz"))
    _path, user = new_db()

    with pytest.raises(ValueError, match="newer"):
        corpus.import_corpus(user, newer)

    assert user.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert meta_get(user, "corpus_source") is None
    assert "src" not in _attached(user)


@pytest.mark.parametrize("content", ["plain text", "xz of text", "xz of another database",
                                     "cut short"])
def test_import_refuses_a_file_that_is_not_a_snapshot(tmp_path, new_db, content):
    bad = str(tmp_path / "bad.db.xz")
    if content == "plain text":
        with open(bad, "wb") as fh:
            fh.write(b"not compressed")
    elif content == "xz of text":
        with lzma.open(bad, "wb") as fh:
            fh.write(b"not a database " * 100)
    elif content == "cut short":
        with open(bad, "wb") as fh:
            fh.write(lzma.compress(os.urandom(4096))[:100])
    else:
        other = str(tmp_path / "other.db")
        _run(other, "CREATE TABLE something (x)")
        _repack(other, bad)
    _path, user = new_db()

    with pytest.raises(ValueError):
        corpus.import_corpus(user, bad)
    assert "src" not in _attached(user)


def test_import_stores_nothing_when_a_row_is_refused(db_conn, tmp_db, out, tmp_path, new_db):
    _add(db_conn, 1)
    _day(db_conn, "Acme", "2026-03-01")
    _manifest, asset = _export(tmp_db, out)
    path = _unpack(asset, tmp_path)
    _run(path, "UPDATE job_skill SET kind = 'made-up'")
    bad = _repack(path, str(tmp_path / "bad.db.xz"))
    _path, user = new_db()

    with pytest.raises(sqlite3.IntegrityError):
        corpus.import_corpus(user, bad)

    for table in ("jobs", "job_family", "job_skill", "company_daily"):
        assert user.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert not user.in_transaction
    assert "src" not in _attached(user)
    assert corpus.import_corpus(user, asset).inserted == 1


def test_import_commits_the_callers_open_work_first(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    meta_set(user, "note", "kept")
    assert user.in_transaction

    corpus.import_corpus(user, asset)

    assert meta_get(user, "note") == "kept"


def test_import_merges_company_daily(db_conn, tmp_db, out, new_db):
    _day(db_conn, "Acme", "2026-02-28", active=10, seen=11)
    _day(db_conn, "Acme", "2026-03-01", active=12, seen=13)
    _manifest, asset = _export(tmp_db, out)
    _path, user = new_db()
    _day(user, "Acme", "2026-02-28", active=1, seen=1, error="local failure")
    _day(user, "Globex", "2026-02-28", active=5, seen=5)

    stats = corpus.import_corpus(user, asset)

    rows = [tuple(r) for r in user.execute(
        "SELECT company, day, active_count, postings_seen, fetch_status, error "
        "FROM company_daily ORDER BY company, day")]
    assert rows == [
        ("Acme", "2026-02-28", 10, 11, "ok", None),
        ("Acme", "2026-03-01", 12, 13, "ok", None),
        ("Globex", "2026-02-28", 5, 5, "ok", None),
    ]
    assert stats.company_days == 2


def test_import_sets_corpus_generated_at_from_snapshot(db_conn, tmp_db, out, tmp_path, new_db):
    _add(db_conn, 1)
    meta_set(db_conn, "corpus_generated_at", "2020-01-01T00:00:00+00:00")
    db_conn.commit()
    manifest, asset = _export(tmp_db, out)
    _path, user = new_db()

    corpus.import_corpus(user, asset)

    path = _unpack(asset, tmp_path)
    assert dict(_query(path, "SELECT key, value FROM meta"))["corpus_generated_at"] \
        == manifest.generated_at == NOW.isoformat()
    assert meta_get(user, "corpus_generated_at") == NOW.isoformat()
    assert meta_get(user, "corpus_source") == "sync"


def test_import_into_sample_data_keeps_it_marked_as_sample(db_conn, tmp_db, out, new_db):
    _add(db_conn, 1)
    _manifest, asset = _export(tmp_db, out)
    user_path, user = new_db()
    load_sample_corpus(user)

    corpus.import_corpus(user, asset)

    # The made-up postings are still there, so the database must not be published.
    assert meta_get(user, "corpus_source") == "sample"
    with pytest.raises(ValueError, match="sample"):
        _export(user_path, str(out) + "-again")


# --- check ------------------------------------------------------------------

def test_check_corpus_warns_on_ats_drop(db_conn):
    today = date(2026, 3, 8)
    for back, active in zip(range(1, 8), (100, 90, 110, 100, 95, 105, 100)):
        day = (today - timedelta(days=back)).isoformat()
        _day(db_conn, "Acme", day, ats="greenhouse", active=active - 40)
        _day(db_conn, "Globex", day, ats="greenhouse", active=40)
        _day(db_conn, "Initech", day, ats="lever", active=20)
        _day(db_conn, "Umbrella", day, ats="ashby", active=20)
    # greenhouse: 49 against a median of 100. lever: exactly half. ashby: gone.
    _day(db_conn, "Acme", today.isoformat(), ats="greenhouse", active=9)
    _day(db_conn, "Globex", today.isoformat(), ats="greenhouse", active=40)
    _day(db_conn, "Initech", today.isoformat(), ats="lever", active=10)

    warnings = corpus.check_corpus(db_conn, today=today)

    assert len(warnings) == 2
    assert warnings[0].startswith("ashby: 0 ")
    assert warnings[1].startswith("greenhouse: 49 ") and "100" in warnings[1]


def test_check_corpus_is_quiet_without_history_or_a_drop(db_conn):
    today = date(2026, 3, 8)
    assert corpus.check_corpus(db_conn, today=today) == []
    _day(db_conn, "Acme", today.isoformat(), active=5)
    assert corpus.check_corpus(db_conn, today=today) == []
    # Days older than a week are not part of the comparison.
    _day(db_conn, "Acme", (today - timedelta(days=8)).isoformat(), active=500)
    assert corpus.check_corpus(db_conn, today=today) == []
