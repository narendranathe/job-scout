"""The command line (backend/cli.py).

Every test runs ``main([...])`` in this process on temporary databases, with no
network.
"""
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import cli
import export_data
from core import scrape_orchestrator
from scrapers.utils import FetchResult
from search import service
from search.sample import load_sample_corpus
from storage.db import get_conn, meta_get, upsert_job
from storage.migrations import MIGRATIONS, migrate

SCHEMA_VERSION = MIGRATIONS[-1][0]
RESPONSE_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "search_response.json")
RESULT_LINE = re.compile(r"^ *(\d+)\. (\d\.\d\d)  (.+)$", re.MULTILINE)


@pytest.fixture(autouse=True)
def _own_database(monkeypatch, tmp_path):
    """No test may fall back to a shared or real database."""
    monkeypatch.setenv("DB_PATH", str(tmp_path / "env.db"))
    monkeypatch.setattr(cli, "DEFAULT_DB", str(tmp_path / "default.db"))


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "js.db")


@pytest.fixture
def run(capsys):
    """Run one command. Returns (exit code, stdout, stderr)."""
    def _run(*argv):
        code = cli.main([str(arg) for arg in argv])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _run


def _query(path, sql, params=()):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _query_write(path, sql, params=()):
    conn = sqlite3.connect(path)
    try:
        with conn:
            conn.execute(sql, params)
    finally:
        conn.close()


def _store(path, external_id, title="Data Engineer", company="Acme",
           description="We use Python and SQL.", **extra):
    """Store one made-up posting the way a scrape does, without deriving it."""
    migrate(path)
    conn = get_conn(path)
    try:
        upsert_job(conn, {
            "external_id": external_id, "title": title, "company": company,
            "description": description, "location": "Remote",
            "url": f"https://jobs.test/{external_id}", "ats": "greenhouse", **extra,
        })
        conn.commit()
    finally:
        conn.close()


# --- the database path ------------------------------------------------------

def test_migrating_a_database_writes_nothing_to_stdout(tmp_path, capsys):
    migrate(str(tmp_path / "new.db"))

    assert capsys.readouterr().out == ""


def test_init_prints_the_path_schema_version_and_count(run, db):
    code, out, _err = run("--db", db, "init")

    assert code == 0
    assert out.splitlines() == [
        f"Database: {db}",
        f"Schema version: {SCHEMA_VERSION}",
        "Postings: 0 (0 open)",
    ]
    assert _query(db, "PRAGMA user_version") == [(SCHEMA_VERSION,)]


def test_init_derives_pending_rows(run, db):
    _store(db, "gh-1")

    code, out, err = run("--db", db, "init")

    assert code == 0
    assert "Postings: 1 (1 open)" in out
    assert "Preparing 1 posting" in err
    assert _query(db, "SELECT family FROM job_family") == [("data_engineering",)]


def test_database_parent_directory_is_created(run, tmp_path):
    path = tmp_path / "new" / "dir" / "js.db"

    code, _out, _err = run("--db", path, "init")

    assert code == 0
    assert path.is_file()


def test_db_path_variable_is_used_without_the_flag(run, tmp_path):
    code, out, _err = run("init")

    assert code == 0
    assert f"Database: {tmp_path / 'env.db'}" in out


def test_db_flag_routes_all_writes_to_the_given_path(run, db, tmp_path):
    assert run("--db", db, "demo")[0] == 0

    assert os.path.isfile(db)
    assert not (tmp_path / "env.db").exists()
    assert not (tmp_path / "default.db").exists()


@pytest.mark.parametrize("previous", ["elsewhere.db", None])
def test_main_restores_the_db_path_variable(run, db, monkeypatch, previous):
    if previous is None:
        monkeypatch.delenv("DB_PATH")
    else:
        monkeypatch.setenv("DB_PATH", previous)

    assert run("--db", db, "init")[0] == 0

    assert os.environ.get("DB_PATH") == previous


def test_runtime_error_exits_1_with_one_line(run, tmp_path):
    before = os.environ.get("DB_PATH")

    code, out, err = run("--db", tmp_path, "init")  # a folder, not a file

    assert code == 1
    assert out == ""
    assert len(err.strip().splitlines()) == 1
    assert err.startswith("error: ")
    assert os.environ.get("DB_PATH") == before


@pytest.mark.parametrize("argv", [[], ["nonsense"], ["init", "--nonsense"]])
def test_usage_error_exits_2_and_touches_nothing(run, tmp_path, argv):
    code, out, err = run(*argv)

    assert code == 2
    assert out == ""
    assert "usage:" in err
    assert not (tmp_path / "env.db").exists()


def test_help_exits_0(run):
    code, out, _err = run("--help")

    assert code == 0
    assert "init" in out and "demo" in out


# --- demo -------------------------------------------------------------------

def test_demo_loads_the_sample_and_labels_it(run, db):
    code, out, _err = run("--db", db, "demo")

    assert code == 0
    total = _query(db, "SELECT COUNT(*) FROM jobs")[0][0]
    assert total > 0
    assert (f"Loaded {total} fictional sample postings. "
            "Results are labelled as sample data.") in out
    conn = get_conn(db)
    try:
        assert meta_get(conn, "corpus_source") == "sample"
    finally:
        conn.close()
    assert _query(db, "SELECT COUNT(*) FROM jobs WHERE derived_version IS NULL") == [(0,)]


def test_demo_can_be_run_again(run, db):
    first = run("--db", db, "demo")

    assert run("--db", db, "demo")[:2] == first[:2]


def test_demo_refuses_without_a_named_database(run, tmp_path, monkeypatch):
    monkeypatch.delenv("DB_PATH")

    code, _out, err = run("demo")

    assert code == 2
    assert "--db" in err
    assert not (tmp_path / "default.db").exists()


def test_demo_refuses_a_database_with_real_postings(run, db):
    _store(db, "gh-1")

    code, out, err = run("--db", db, "demo")

    assert code == 1
    assert out == ""
    assert "not the sample" in err
    assert _query(db, "SELECT external_id FROM jobs") == [("gh-1",)]
    assert _query(db, "SELECT COUNT(*) FROM company_daily") == [(0,)]


def test_demo_refuses_real_postings_added_to_a_demo_database(run, db):
    conn_path = db
    migrate(conn_path)
    conn = get_conn(conn_path)
    try:
        load_sample_corpus(conn)
    finally:
        conn.close()
    _store(db, "gh-1")

    code, _out, err = run("--db", db, "demo")

    assert code == 1
    assert "not the sample" in err


# --- search -----------------------------------------------------------------

def _search_json(run, db, *argv):
    code, out, _err = run("--db", db, "search", "--json", *argv)
    assert code == 0
    return json.loads(out)


def _ids(response):
    return [result["job"]["external_id"] for result in response["results"]]


def test_search_prints_ranked_results_with_score_parts_and_sample_label(run, db):
    run("--db", db, "demo")

    code, out, _err = run("--db", db, "search", "data engineer")

    assert code == 0
    assert "Source: sample data (made-up postings)" in out
    results = _search_json(run, db, "data engineer")["results"]
    rows = RESULT_LINE.findall(out)
    assert len(rows) > 1
    assert [int(rank) for rank, _score, _title in rows] == list(range(1, len(results) + 1))
    scores = [float(score) for _rank, score, _title in rows]
    assert scores == sorted(scores, reverse=True)

    top = results[0]["job"]
    block = out[out.index(" 1. "):out.index(" 2. ")]
    for text in (top["title"], top["company"], top["location"], top["url"],
                 f"id {top['external_id']}"):
        assert text in block
    parts = re.findall(r"(words|field|freshness) (\d\.\d\d)", block)
    assert [name for name, _points in parts] == ["words", "field", "freshness"]
    assert sum(float(points) for _name, points in parts) == pytest.approx(scores[0], abs=0.02)


def test_search_json_matches_the_contract(run, db):
    run("--db", db, "demo")

    data = _search_json(run, db, "data engineer")

    with open(RESPONSE_FIXTURE, encoding="utf-8") as fh:
        fixture = json.load(fh)
    assert data.keys() == fixture.keys()
    for part in ("query", "corpus"):
        assert data[part].keys() == fixture[part].keys()
    result, expected = data["results"][0], fixture["results"][0]
    assert result.keys() == expected.keys()
    for part in ("job", "components"):
        assert result[part].keys() == expected[part].keys()
    assert data["corpus"]["sample"] is True


def test_search_json_stdout_is_clean_on_a_new_database(run, tmp_path):
    path = tmp_path / "not" / "there" / "yet.db"

    code, out, _err = run("--db", path, "search", "--json", "data engineer")

    assert code == 0
    assert json.loads(out)["results"] == []
    assert path.is_file()


def test_search_text_on_a_new_database_says_how_to_get_postings(run, db):
    code, out, _err = run("--db", db, "search", "data engineer")

    assert code == 0
    assert "No postings match." in out
    assert "cli.py scrape" in out


def test_search_derives_pending_rows(run, db):
    _store(db, "gh-1", title="Data Engineer")

    code, out, err = run("--db", db, "search", "--json", "data engineer")

    assert code == 0
    assert json.loads(out)["results"][0]["components"]["domain"] == 1.0
    assert "Preparing 1 posting" in err
    assert "Preparing" not in run("--db", db, "search", "data engineer")[2]


def test_search_filters_and_limit(run, db):
    _store(db, "gh-remote", location="Anywhere", is_remote=True)
    _store(db, "gh-berlin", location="Berlin", company="Globex")
    _store(db, "gh-old", location="Lisbon", company="Initech",
           ats_published_at="2020-01-01T00:00:00+00:00")

    assert _ids(_search_json(run, db, "data engineer", "--location", "berlin")) == ["gh-berlin"]
    assert _ids(_search_json(run, db, "data engineer", "--remote")) == ["gh-remote"]
    recent = _search_json(run, db, "data engineer", "--posted-within", "30")
    assert sorted(_ids(recent)) == ["gh-berlin", "gh-remote"]
    limited = _search_json(run, db, "data engineer", "--limit", "1")
    assert len(limited["results"]) == 1
    assert limited["total_candidates"] == 3


@pytest.mark.parametrize("argv", [
    ["search"],
    ["search", "x", "--limit", "0"],
    ["search", "x", "--limit", "ten"],
    ["search", "x", "--posted-within", "-1"],
])
def test_search_usage_errors_exit_2(run, argv):
    code, out, err = run(*argv)

    assert code == 2
    assert out == ""
    assert "usage:" in err


def test_search_text_notes_results_without_description(run, db):
    _store(db, "gh-1", description="We use Python and SQL.")
    _store(db, "gh-2", description="", company="Globex")

    _code, out, _err = run("--db", db, "search", "data engineer")

    assert "Source: local database, 2 open postings from 2 companies" in out
    assert "1 of these postings have no description text yet" in out


def test_search_text_keeps_board_text_on_one_clean_line(run, db):
    _store(db, "gh-1", title="Data Engineer\x1b[2J\nSenior", location="Berlin\r\x07")

    _code, out, _err = run("--db", db, "search", "data engineer")

    assert "Data Engineer[2J Senior" in out
    assert "Acme | Berlin\n" in out
    assert not set(out) & {"\x1b", "\r", "\x07"}


def test_search_text_has_no_description_note_when_all_have_one(run, db):
    _store(db, "gh-1")

    _code, out, _err = run("--db", db, "search", "data engineer")

    assert "no description text" not in out


# --- scrape -----------------------------------------------------------------

@pytest.fixture
def boards(monkeypatch):
    """Two made-up companies behind a fake scraper. Returns the names fetched."""
    companies = [{"name": name, "slug": name.split()[0].lower(), "ats": "greenhouse",
                  "tier": 1} for name in ("Northwind Test", "Contoso Test")]
    fetched = []

    class _Board:
        @staticmethod
        def fetch(company):
            fetched.append(company["name"])
            return FetchResult(jobs=[{
                "external_id": f"fake-{company['slug']}",
                "title": "Senior Data Engineer", "location": "Remote",
                "description": "Python SQL Spark Kafka Airflow ETL. 5+ years.",
                "url": f"https://jobs.test/{company['slug']}"}])

    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", companies)
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda cycle: companies)
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"greenhouse": _Board})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)
    return fetched


def test_scrape_reads_only_the_named_company_and_derives(run, db, boards):
    code, out, err = run("--db", db, "scrape", "--company", "Northwind Test")

    assert code == 0
    assert boards == ["Northwind Test"]
    assert "companies: 1\n" in out
    assert "new: 1\n" in out
    assert "failed_companies: none\n" in out
    assert re.search(r"^elapsed_by_ats: greenhouse \d", out, re.MULTILINE)
    assert "OK Northwind Test" in err
    assert _query(db, "SELECT family FROM job_family") == [("data_engineering",)]
    assert _query(db, "SELECT COUNT(*) FROM jobs WHERE derived_version IS NULL") == [(0,)]
    assert run("--db", db, "scrape")[2].count("OK Northwind Test") == 1


def test_scrape_reads_a_named_company_even_when_its_tier_is_not_due(
        run, db, boards, monkeypatch):
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda cycle: [])

    assert run("--db", db, "scrape", "--company", "Contoso Test")[0] == 0
    assert boards == ["Contoso Test"]
    run("--db", db, "scrape", "--company", "Contoso Test", "--mode", "full")
    assert boards == ["Contoso Test"]


@pytest.mark.parametrize("name", ["", "  "])
def test_scrape_rejects_an_empty_company_name(run, db, boards, name):
    code, _out, err = run("--db", db, "scrape", "--company", name)

    assert code == 2
    assert "usage:" in err
    assert boards == []


def test_scrape_json_output_includes_elapsed_by_ats(run, db, boards):
    code, out, _err = run("--db", db, "scrape", "--json")

    assert code == 0
    stats = json.loads(out)
    assert stats["companies"] == 2
    assert stats["new"] == 2
    assert list(stats["elapsed_by_ats"]) == ["greenhouse"]


def test_scrape_does_not_rescore_or_write_the_feed(run, db, boards, monkeypatch):
    _store(db, "gh-elsewhere", company="Initech")
    _query_write(db, "UPDATE jobs SET relevance_score = NULL")
    monkeypatch.setattr(service, "rescore", lambda *a, **kw: pytest.fail("rescored"))
    monkeypatch.setattr(export_data, "export", lambda *a, **kw: pytest.fail("exported"))

    assert run("--db", db, "scrape")[0] == 0

    scores = dict(_query(db, "SELECT external_id, relevance_score FROM jobs"))
    assert scores.pop("gh-elsewhere") is None
    assert len(scores) == 2 and all(score > 0 for score in scores.values())


@pytest.mark.parametrize("before", [None, "kept"])
def test_scrape_sets_its_variables_only_for_the_call(run, db, monkeypatch, before):
    for name in ("SCRAPE_BROWSER", "SCRAPE_ONLY"):
        if before is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, before)
    seen = []

    def fake(conn, mode):
        seen.append((mode, os.environ.get("SCRAPE_BROWSER"), os.environ.get("SCRAPE_ONLY"),
                     os.environ["DB_PATH"]))
        return {"companies": 0}

    monkeypatch.setattr(scrape_orchestrator, "run_scrape", fake)

    run("--db", db, "scrape", "--browser", "--company", "Acme", "Globex",
        "--company", "Initech", "--mode", "fast")
    run("--db", db, "scrape")

    assert seen == [("fast", "1", "Acme,Globex,Initech", db), ("full", before, before, db)]
    assert os.environ.get("SCRAPE_BROWSER") == before
    assert os.environ.get("SCRAPE_ONLY") == before


def test_scrape_restores_its_variables_when_it_fails(run, db, monkeypatch):
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)

    def broken(conn, mode):
        raise RuntimeError("the board\nfell over")

    monkeypatch.setattr(scrape_orchestrator, "run_scrape", broken)

    code, out, err = run("--db", db, "scrape", "--browser", "--company", "Acme")

    assert (code, out) == (1, "")
    assert "error: the board fell over" in err
    assert "SCRAPE_BROWSER" not in os.environ
    assert "SCRAPE_ONLY" not in os.environ


def test_scrape_refuses_a_sample_database(run, db, boards):
    run("--db", db, "demo")

    code, out, err = run("--db", db, "scrape")

    assert (code, out) == (1, "")
    assert "sample" in err
    assert boards == []


def test_scrape_rejects_an_unknown_mode(run):
    assert run("scrape", "--mode", "slow")[0] == 2


# --- feedback ---------------------------------------------------------------

def _feedback_rows(path):
    return _query(path, "SELECT user_id, action, target_kind, target FROM user_feedback")


def test_feedback_hide_removes_a_job_from_search_and_undo_restores_it(run, db):
    run("--db", db, "demo")
    job = _ids(_search_json(run, db, "data engineer"))[0]

    assert run("--db", db, "feedback", "hide", job)[:2] == (0, f"Hidden job {job}\n")
    assert job not in _ids(_search_json(run, db, "data engineer"))

    undone = run("--db", db, "feedback", "hide", "--undo", job)
    assert undone[:2] == (0, f"Unhidden job {job}\n")
    assert job in _ids(_search_json(run, db, "data engineer"))


def test_feedback_hide_company_hides_all_its_postings(run, db):
    _store(db, "gh-1")
    _store(db, "gh-2", company="Globex")

    code, out, _err = run("--db", db, "feedback", "hide", "--company", "Acme")

    assert (code, out) == (0, "Hidden company Acme\n")
    assert _ids(_search_json(run, db, "data engineer")) == ["gh-2"]


@pytest.mark.parametrize("flags", [[], ["--company"]])
def test_feedback_pin_writes_and_undo_deletes_the_row(run, db, flags):
    code, out, _err = run("--db", db, "feedback", "pin", *flags, "Acme Labs")

    assert (code, out) == (0, "Pinned company Acme Labs\n")
    assert run("--db", db, "feedback", "pin", "Acme Labs")[0] == 0
    assert _feedback_rows(db) == [("legacy", "pin", "company", "Acme Labs")]

    code, out, _err = run("--db", db, "feedback", "pin", "--undo", "Acme Labs")

    assert (code, out) == (0, "Unpinned company Acme Labs\n")
    assert _feedback_rows(db) == []


def test_feedback_undo_of_nothing_says_so(run, db):
    code, out, _err = run("--db", db, "feedback", "hide", "--undo", "gh-404")

    assert (code, out) == (0, "Job gh-404 was not hidden\n")


@pytest.mark.parametrize("argv", [
    ["hide", ""], ["pin", "   "], ["hide", "x" * 301], ["block", "gh-1"], ["hide"]])
def test_feedback_usage_errors_exit_2_and_store_nothing(run, tmp_path, argv):
    code, out, err = run("feedback", *argv)

    assert (code, out) == (2, "")
    assert "usage:" in err
    assert not (tmp_path / "env.db").exists()


def test_feedback_accepts_a_target_of_300_characters(run, db):
    assert run("--db", db, "feedback", "hide", "x" * 300)[0] == 0
    assert len(_feedback_rows(db)) == 1


# --- corpus export and sync -------------------------------------------------

NO_DESCRIPTIONS = ("The public corpus has no job descriptions; run "
                   "`python backend/cli.py scrape` to fetch them for the postings "
                   "you care about.")


@pytest.fixture
def published(run, tmp_path):
    """A snapshot of three made-up postings, one of them closed, made by the CLI."""
    source = str(tmp_path / "publisher.db")
    _store(source, "gh-1")
    _store(source, "gh-2", company="Globex")
    _store(source, "gh-3", company="Initech")
    _query_write(source, "UPDATE jobs SET is_active = 0 WHERE external_id = 'gh-3'")
    out_dir = tmp_path / "not" / "yet"

    code, out, _err = run("--db", source, "corpus", "export", "--out", out_dir)

    assert code == 0
    with open(out_dir / "manifest.json", encoding="utf-8") as fh:
        manifest = json.load(fh)
    return {"asset": str(out_dir / manifest["asset"]), "manifest": manifest,
            "out": out, "source": source}


def test_corpus_export_writes_a_snapshot_and_says_what_is_in_it(published):
    manifest = published["manifest"]

    assert os.path.isfile(published["asset"])
    assert published["out"].splitlines() == [
        f"Wrote {published['asset']} and manifest.json",
        "3 postings (2 open) from 2 companies, without descriptions or personal data.",
        f"sha256: {manifest['sha256']}",
    ]


def test_corpus_export_refuses_the_sample(run, db, tmp_path):
    run("--db", db, "demo")

    code, out, err = run("--db", db, "corpus", "export", "--out", tmp_path / "out")

    assert (code, out) == (1, "")
    assert "sample" in err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("action", [["export", "--out", "out"], ["check"]])
def test_corpus_commands_do_not_create_a_missing_database(run, tmp_path, monkeypatch, action):
    monkeypatch.chdir(tmp_path)

    code, out, err = run("--db", tmp_path / "typo" / "js.db", "corpus", *action)

    assert (code, out) == (1, "")
    assert "no database" in err
    assert os.listdir(tmp_path) == []


def test_corpus_check_prints_a_drop_and_exits_0(run, db):
    migrate(db)
    today = datetime.now(timezone.utc).date()
    for days_ago, active in ((3, 100), (2, 100), (1, 100), (0, 10)):
        _query_write(
            db, "INSERT INTO company_daily (company, day, ats, fetch_status, active_count) "
                "VALUES ('Acme', ?, 'greenhouse', 'ok', ?)",
            ((today - timedelta(days=days_ago)).isoformat(), active))

    code, out, _err = run("--db", db, "corpus", "check")

    assert code == 0
    assert out.startswith("Warning: greenhouse: 10 active postings today, under half")


def test_corpus_check_with_nothing_to_report(run, db):
    migrate(db)

    assert run("--db", db, "corpus", "check")[:2] == (0, "No warnings.\n")


def test_sync_on_a_new_database_imports_every_posting(run, tmp_path, published):
    path = tmp_path / "fresh" / "user.db"

    code, out, _err = run("--db", path, "sync", "--from-file", published["asset"])

    assert code == 0
    assert out.splitlines() == [
        "Synced: 3 new, 0 updated, 0 unchanged.",
        f"Corpus date: {published['manifest']['generated_at']}",
        NO_DESCRIPTIONS,
    ]
    assert _query(path, "SELECT external_id FROM jobs ORDER BY 1") == [
        ("gh-1",), ("gh-2",), ("gh-3",)]
    assert f"Schema version: {_query(path, 'PRAGMA user_version')[0][0]}" in run(
        "--db", path, "init")[1]
    found = _search_json(run, path, "data engineer")
    assert sorted(_ids(found)) == ["gh-1", "gh-2"]
    assert found["corpus"]["source"] == "sync"
    assert "synced corpus dated" in run("--db", path, "search", "data engineer")[1]


def test_sync_derives_and_leaves_postings_unscored(run, db, published):
    run("--db", db, "sync", "--from-file", published["asset"])

    assert _query(db, "SELECT COUNT(*) FROM jobs WHERE derived_version IS NULL") == [(0,)]
    assert _query(db, "SELECT COUNT(*) FROM job_family") == [(3,)]
    assert _query(db, "SELECT DISTINCT relevance_score FROM jobs") == [(None,)]


def test_sync_again_changes_nothing(run, db, published):
    run("--db", db, "sync", "--from-file", published["asset"])

    code, out, _err = run("--db", db, "sync", "--from-file", published["asset"])

    assert code == 0
    assert "Synced: 0 new, 0 updated, 3 unchanged." in out


def test_sync_checks_the_sha256(run, db, published):
    wrong = run("--db", db, "sync", "--from-file", published["asset"], "--sha256", "0" * 64)
    assert wrong[:2] == (1, "")
    assert "sha256" in wrong[2]
    assert _query(db, "SELECT COUNT(*) FROM jobs") == [(0,)]

    right = run("--db", db, "sync", "--from-file", published["asset"],
                "--sha256", published["manifest"]["sha256"])
    assert right[0] == 0


@pytest.mark.parametrize("content", [None, b"not a snapshot"])
def test_sync_of_a_missing_or_broken_file_exits_1(run, db, tmp_path, content):
    path = tmp_path / "broken.db.xz"
    if content is not None:
        path.write_bytes(content)

    code, out, err = run("--db", db, "sync", "--from-file", path)

    assert (code, out) == (1, "")
    assert len(err.strip().splitlines()) == 1
    assert str(path) in err


def test_sync_refuses_a_sample_database(run, db, published):
    run("--db", db, "demo")
    before = _query(db, "SELECT COUNT(*) FROM jobs")

    code, out, err = run("--db", db, "sync", "--from-file", published["asset"])

    assert (code, out) == (1, "")
    assert "sample" in err
    assert _query(db, "SELECT COUNT(*) FROM jobs") == before


def test_sync_needs_a_file(run):
    code, _out, err = run("sync")

    assert code == 2
    assert "--from-file" in err
