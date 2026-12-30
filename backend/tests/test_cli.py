"""The command line (backend/cli.py).

Every test runs ``main([...])`` in this process on temporary databases, with no
network.
"""
import json
import os
import re
import sqlite3

import pytest

import cli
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
