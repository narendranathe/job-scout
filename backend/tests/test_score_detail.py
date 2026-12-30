"""The parts of a score: what each rule added.

The scorer reports them, the scrape saves them next to the score, and the feed
carries them with the list of rules that are switched on, so the dashboard shows
the run's own numbers instead of working them out again.
"""
import json
import logging
import sqlite3

import pytest

from config.profile import PROFILE
from core import scrape_orchestrator, visibility
from core.relevance import RelevanceEngine
from export_data import export
from scrapers import playwright_scraper as pw
from scrapers.utils import FetchResult
from search.service import rescore
from storage import migrations
from storage.db import get_conn, init_db, upsert_job

TOLERANCE = 0.0005
ALL_KEYS = ["core", "secondary", "title", "location", "experience", "salary", "platinum"]
RESUME = "Built Spark and Kafka data pipelines in Python on Azure with Airflow and dbt."

DESC = ("Python SQL Spark Kafka Airflow ETL data pipeline on AWS and Databricks. "
        "Senior role, 5+ years.")


def _job(**extra):
    job = {"title": "Senior Data Engineer", "description": DESC, "location": "Remote",
           "is_remote": True, "tier": "tier1"}
    job.update(extra)
    return job


def _every_skill():
    return " ".join(PROFILE["core_skills"] + PROFILE["secondary_skills"])


def _total(detail):
    return sum(detail["p"].values()) + detail.get("cap", 0)


# --- the scorer --------------------------------------------------------------

_CASES = {
    "platinum": (_job(tier="platinum"), {}, None),
    "not platinum": (_job(), {}, None),
    "salary 320k": (_job(salary_max=320_000), {}, None),
    "salary 250k": (_job(salary_max=250_000), {}, None),
    "salary 180k": (_job(salary_max=180_000), {}, None),
    "salary 120k": (_job(salary_max=120_000), {}, None),
    "salary 80k": (_job(salary_max=80_000), {}, None),
    "salary min only": (_job(salary_min=230_000), {}, None),
    "nothing matches": (_job(title="Office Manager", description="Filing.",
                             location="Oslo", is_remote=False), {}, None),
    "sponsorship plus": (_job(description=DESC + " We offer visa sponsorship."),
                         {"needs_sponsorship": True}, None),
    "sponsorship minus": (_job(description=DESC + " No sponsorship."),
                          {"needs_sponsorship": True}, None),
    "sponsorship off": (_job(description=DESC + " No sponsorship."), {}, None),
    "resume loaded": (_job(), {}, RESUME),
}


@pytest.mark.parametrize("name", sorted(_CASES))
def test_parts_add_up_to_the_score(name, set_profile):
    job, profile, resume = _CASES[name]
    set_profile(**profile)
    engine = RelevanceEngine(resume_text=resume)

    score, matched, detail = engine.score_detailed(job)

    assert (score, matched) == engine.score(job)
    assert abs(_total(detail) - score) <= TOLERANCE
    assert list(detail["p"]) == [rule["key"] for rule in engine.rubric()]
    assert "cap" not in detail


def test_salary_part_follows_the_tier():
    engine = RelevanceEngine()
    parts = [engine.score_detailed(_job(salary_max=s))[2]["p"]["salary"]
             for s in (320_000, 250_000, 180_000, 120_000, 80_000)]
    assert parts == [0.04, 0.03, 0.02, 0.01, 0]


def test_platinum_part():
    engine = RelevanceEngine()
    assert engine.score_detailed(_job(tier="platinum"))[2]["p"]["platinum"] == 0.08
    assert engine.score_detailed(_job())[2]["p"]["platinum"] == 0


def test_a_resume_changes_the_core_part_and_the_parts_still_add_up():
    plain = RelevanceEngine().score_detailed(_job())[2]
    score, _, detail = RelevanceEngine(resume_text=RESUME).score_detailed(_job())
    assert detail["p"]["core"] < plain["p"]["core"]
    assert abs(_total(detail) - score) <= TOLERANCE


def test_upper_limit_is_reported_as_cap(set_profile):
    set_profile(needs_sponsorship=True)
    job = _job(description=_every_skill() + " senior. Visa sponsorship available.",
               salary_max=320_000, tier="platinum")

    score, _, detail = RelevanceEngine().score_detailed(job)

    assert score == 1.0
    assert detail["cap"] == pytest.approx(-0.08, abs=1e-4)
    assert abs(_total(detail) - score) <= TOLERANCE


def test_exactly_one_has_no_cap():
    job = _job(description=_every_skill() + " senior", salary_max=320_000, tier="platinum")
    score, _, detail = RelevanceEngine().score_detailed(job)
    assert score == 1.0
    assert "cap" not in detail


@pytest.mark.parametrize("tier, expected", [("tier1", 0.0), ("platinum", 0.08)])
def test_lower_limit_is_reported_as_cap(tier, expected, set_profile):
    set_profile(needs_sponsorship=True)
    job = _job(title="Office Manager", description="No sponsorship.", location="Oslo",
               is_remote=False, tier=tier)

    score, _, detail = RelevanceEngine().score_detailed(job)

    assert score == expected
    assert detail["p"]["sponsorship"] == -0.08
    assert detail["cap"] == 0.08
    assert abs(_total(detail) - score) <= TOLERANCE


def test_core_n_splits_the_matched_skills():
    _, matched, detail = RelevanceEngine().score_detailed(_job(description="Python, SQL, dbt"))
    assert detail["core_n"] == 2
    assert matched == ["python", "sql", "dbt"]


def test_why_names_the_words_that_matched(set_profile):
    set_profile(preferred_locations=["Remote", "New York"])
    job = _job(location="New York, NY", is_remote=False)
    detail = RelevanceEngine().score_detailed(job)[2]
    assert detail["why"] == {"title": "data engineer", "location": "new york",
                             "experience": "senior"}


def test_why_says_remote_for_a_remote_flag_without_a_matching_place(set_profile):
    set_profile(preferred_locations=["New York"])
    detail = RelevanceEngine().score_detailed(_job(location="Oslo", is_remote=True))[2]
    assert detail["why"]["location"] == "remote"
    assert detail["p"]["location"] == 0.10


@pytest.mark.parametrize("title, word, points", [
    ("Data Platform Lead", "data platform", 0.15),
    ("Machine Learning Scientist", "machine learning", 0.14),
    ("Data Scientist", "data scientist", 0.12),
    ("Quant Developer", "quant developer", 0.13),
    ("Backend Engineer", "backend engineer", 0.08),
    ("Algorithmic Trader", "algorithmic", 0.07),
    ("Data Steward", "data", 0.05),
    ("Sales Engineer", "engineer", 0.05),
])
def test_why_names_the_title_word(title, word, points):
    detail = RelevanceEngine().score_detailed(_job(title=title))[2]
    assert detail["why"]["title"] == word
    assert detail["p"]["title"] == points


def test_why_has_no_entry_for_a_rule_that_matched_nothing():
    job = _job(title="Office Manager", description="Filing.", location="Oslo", is_remote=False)
    assert RelevanceEngine().score_detailed(job)[2]["why"] == {}


def test_rubric_lists_the_rules_that_are_switched_on(set_profile):
    rubric = RelevanceEngine().rubric()
    assert [(r["key"], r["label"], r["max"], r["group"]) for r in rubric] == [
        ("core", "Core skills", 0.36, "skills"),
        ("secondary", "Secondary skills", 0.17, "skills"),
        ("title", "Title relevance", 0.15, "role_fit"),
        ("location", "Location", 0.10, "logistics"),
        ("experience", "Experience level", 0.10, "role_fit"),
        ("salary", "Salary tier", 0.04, "logistics"),
        ("platinum", "Platinum boost", 0.08, "company_tier"),
    ]

    set_profile(needs_sponsorship=True)
    on = RelevanceEngine().rubric()
    assert [r["key"] for r in on] == ALL_KEYS[:5] + ["sponsorship"] + ALL_KEYS[5:]
    assert on[5] == {"key": "sponsorship", "label": "Sponsorship", "max": 0.08,
                     "group": "logistics"}


def test_an_empty_skill_list_switches_its_rule_off(set_profile):
    set_profile(secondary_skills=[])
    engine = RelevanceEngine()
    assert "secondary" not in [r["key"] for r in engine.rubric()]
    assert "secondary" not in engine.score_detailed(_job())[2]["p"]


# --- score() is unchanged ----------------------------------------------------

_FIXED = {
    "full": {"title": "Senior Data Engineer", "location": "Remote", "is_remote": True,
             "tier": "platinum", "salary_max": 320_000,
             "description": "Python, SQL, Spark, Kafka, Airflow, ETL, data pipeline, data lake, "
                            "data warehouse, Azure, AWS, Databricks, dbt, Snowflake, Docker."},
    "ml": {"title": "ML Engineer", "location": "New York, NY", "salary_min": 230_000,
           "description": "PyTorch and Kubernetes. We offer visa sponsorship. 5+ years."},
    "analytics": {"title": "Analytics Engineer", "location": "Oslo", "tier": "tier2",
                  "description": "dbt, Snowflake and Looker on Redshift."},
    "quant": {"title": "Quant Developer", "location": "Chicago", "salary_max": 170_000,
              "description": "C++ low latency systems. No sponsorship."},
    "platform": {"title": "Platform Engineer", "location": "Austin, TX", "salary_max": 120_000,
                 "description": "Linux, Bash, Terraform, CI/CD."},
    "fallback": {"title": "Software Engineer", "location": "", "tier": "platinum",
                 "description": ""},
    "nothing": {"title": "Office Manager", "location": "Oslo",
                "description": "Filing. US citizen only."},
}

_FULL_SKILLS = ["python", "sql", "spark", "kafka", "airflow", "etl", "data pipeline", "data lake",
                "data warehouse", "azure", "aws", "databricks", "docker", "dbt", "snowflake"]
_SKILLS = {
    "full": _FULL_SKILLS,
    "ml": ["kubernetes", "pytorch"],
    "analytics": ["dbt", "snowflake", "redshift", "looker"],
    "quant": ["low latency", "c++"],
    "platform": ["terraform", "ci/cd", "linux", "bash"],
    "fallback": [],
    "nothing": [],
}
_DEFAULT_SCORES = {"full": 0.7693, "ml": 0.2776, "analytics": 0.1351, "quant": 0.1576,
                   "platform": 0.1051, "fallback": 0.13, "nothing": 0.0}


@pytest.mark.parametrize("profile, resume, changed", [
    ({}, None, {}),
    ({"needs_sponsorship": True}, None, {"ml": 0.3576, "quant": 0.0776}),
    ({"preferred_locations": ["Remote", "new york", "austin"]}, None,
     {"ml": 0.3776, "platform": 0.2051}),
    ({}, RESUME, {"full": 0.7459}),
], ids=["default", "sponsorship", "places", "resume"])
def test_score_gives_the_same_result_as_before(profile, resume, changed, set_profile):
    set_profile(**profile)
    engine = RelevanceEngine(resume_text=resume)
    expected = {**_DEFAULT_SCORES, **changed}
    for name, job in _FIXED.items():
        assert engine.score(job) == (expected[name], _SKILLS[name]), name


# --- storage -----------------------------------------------------------------

def _posting(ext_id="p-1", **extra):
    job = {"external_id": ext_id, "title": "Senior Data Engineer", "company": "Acme",
           "location": "Remote", "description": DESC, "url": f"https://jobs.test/{ext_id}",
           "ats": "greenhouse", "is_remote": True, "salary_min": 0, "salary_max": 0,
           "tier": "tier1"}
    job.update(extra)
    return job


def _stored(conn, ext_id="p-1"):
    return conn.execute("SELECT * FROM jobs WHERE external_id = ?", (ext_id,)).fetchone()


def _scored(conn, **extra):
    """A posting stored and scored the way a scrape does it."""
    job = _posting(**extra)
    upsert_job(conn, job)
    visibility.score_posting(conn, RelevanceEngine(), job["external_id"])
    conn.commit()
    return job


def test_scoring_saves_the_detail_with_the_score(db_conn):
    _scored(db_conn)
    row = _stored(db_conn)
    detail = json.loads(row["score_detail"])
    assert abs(_total(detail) - row["relevance_score"]) <= TOLERANCE


def test_detail_is_written_when_only_the_detail_is_missing(db_conn):
    job = _scored(db_conn)
    before = dict(_stored(db_conn))
    db_conn.execute("UPDATE jobs SET score_detail = NULL")

    visibility.score_posting(db_conn, RelevanceEngine(), job["external_id"])

    assert dict(_stored(db_conn)) == before


def test_scoring_an_unchanged_posting_writes_nothing(db_conn):
    job = _scored(db_conn)
    changes = db_conn.total_changes
    visibility.score_posting(db_conn, RelevanceEngine(), job["external_id"])
    assert db_conn.total_changes == changes


def test_a_content_change_clears_the_old_detail(db_conn):
    _scored(db_conn)
    assert upsert_job(db_conn, _posting(description="Rewritten.")) == "updated"
    assert _stored(db_conn)["score_detail"] is None


@pytest.mark.parametrize("description", ["Rewritten.", DESC], ids=["changed", "same"])
def test_a_score_replaced_without_detail_clears_it(db_conn, description):
    _scored(db_conn)
    upsert_job(db_conn, _posting(description=description, relevance_score=0.5,
                                 matched_skills=["sql"]))
    row = _stored(db_conn)
    assert (row["relevance_score"], row["score_detail"]) == (0.5, None)


def test_seeing_the_same_score_again_keeps_the_detail(db_conn):
    _scored(db_conn)
    row = _stored(db_conn)
    upsert_job(db_conn, _posting(relevance_score=row["relevance_score"],
                                 matched_skills=row["matched_skills"]))
    assert _stored(db_conn)["score_detail"] == row["score_detail"]


def test_rescore_clears_the_detail(db_conn):
    _scored(db_conn)
    assert rescore(db_conn, only_pending=False) == 1
    row = _stored(db_conn)
    assert (row["relevance_score"], row["score_detail"]) == (0, None)


# --- upgrading a version 3 database ------------------------------------------

def _version_3_db(path, monkeypatch):
    """A database as the previous release left it, with scored postings."""
    monkeypatch.setattr(migrations, "LEGACY_API_DATA_PATH", path + ".missing")
    with monkeypatch.context() as m:
        m.setattr(migrations, "MIGRATIONS",
                  [(n, step) for n, step in migrations.MIGRATIONS if n <= 3])
        assert migrations.migrate(path) == 3
    engine = RelevanceEngine()
    conn = get_conn(path)
    for i in range(3):
        # Plain SQL: the current upsert writes a column this database lacks.
        job = _posting(f"old-{i}")
        score, matched = engine.score(job)
        row = {**job, "is_remote": 1, "relevance_score": score,
               "matched_skills": json.dumps(matched), "first_seen_at": "2026-12-01T00:00:00",
               "last_seen_at": "2026-12-01T00:00:00", "is_active": 1}
        conn.execute(f"INSERT INTO jobs ({', '.join(row)}) "
                     f"VALUES ({', '.join('?' * len(row))})", list(row.values()))
    conn.commit()
    rows = [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY id")]
    conn.close()
    return rows


def test_a_version_3_database_upgrades_with_every_row_kept(tmp_path, monkeypatch):
    path = str(tmp_path / "v3.db")
    before = _version_3_db(path, monkeypatch)
    assert "score_detail" not in before[0]

    assert init_db(path) == 4

    conn = get_conn(path)
    after = [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY id")]
    conn.close()
    assert after == [{**row, "score_detail": None} for row in before]


def test_the_next_scrape_fills_the_detail_of_unchanged_jobs(tmp_path, monkeypatch):
    path = str(tmp_path / "v3.db")
    monkeypatch.setattr(migrations, "LEGACY_API_DATA_PATH", path + ".missing")
    board = [{k: v for k, v in _posting(f"s-{i}").items() if k not in ("company", "ats", "tier")}
             for i in range(3)]

    class Board:
        @staticmethod
        def fetch(company):
            return FetchResult(list(board))

    monkeypatch.setattr(scrape_orchestrator, "COMPANIES",
                        [{"name": "Acme", "ats": "greenhouse", "slug": "acme", "tier": 0}])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"greenhouse": Board})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setattr(pw, "PLAYWRIGHT_TARGETS", [])
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)

    init_db(path)
    conn = get_conn(path)
    scrape_orchestrator.run_scrape(conn)
    scored = {r["external_id"]: r["relevance_score"] for r in conn.execute("SELECT * FROM jobs")}
    conn.execute("UPDATE jobs SET score_detail = NULL")
    conn.commit()

    stats = scrape_orchestrator.run_scrape(conn)

    assert stats["updated"] == 0
    rows = conn.execute("SELECT * FROM jobs").fetchall()
    assert {r["external_id"]: r["relevance_score"] for r in rows} == scored
    assert all(json.loads(r["score_detail"])["p"] for r in rows)
    conn.close()


# --- the feed ----------------------------------------------------------------

def _feed(path, tmp_path):
    out = tmp_path / "feed.json"
    export(path, str(out))
    return json.loads(out.read_text())


def _by_id(data):
    return {j["external_id"]: j for j in data["jobs"]}


def test_the_feed_carries_the_rubric_and_each_jobs_detail(tmp_db, tmp_path):
    conn = get_conn(tmp_db)
    _scored(conn)
    conn.close()

    data = _feed(tmp_db, tmp_path)

    assert data["score_rubric"] == RelevanceEngine().rubric()
    job = data["jobs"][0]
    assert job["score_detail"]["why"]["title"] == "data engineer"
    assert abs(_total(job["score_detail"]) - job["relevance_score"]) <= TOLERANCE


def test_the_feed_can_be_exported_from_a_version_3_database(tmp_path, monkeypatch):
    path = str(tmp_path / "v3.db")
    _version_3_db(path, monkeypatch)

    data = export(path)

    assert len(data["jobs"]) == 3
    assert all(abs(_total(j["score_detail"]) - j["relevance_score"]) <= TOLERANCE
               for j in data["jobs"])


def test_a_missing_detail_is_filled_in_at_export(tmp_db, tmp_path):
    conn = get_conn(tmp_db)
    _scored(conn)
    saved = json.loads(_stored(conn)["score_detail"])
    conn.execute("UPDATE jobs SET score_detail = NULL")
    conn.commit()
    conn.close()

    assert _feed(tmp_db, tmp_path)["jobs"][0]["score_detail"] == saved


def test_export_uses_the_resume_the_scrape_scored_with(tmp_db, tmp_path):
    conn = get_conn(tmp_db)
    conn.execute("INSERT INTO resume_versions (version_key, display_name, resume_text) "
                 "VALUES ('main', 'Main', ?)", (RESUME,))
    job = _posting()
    upsert_job(conn, job)
    with_resume = RelevanceEngine(resume_text=RESUME)
    assert with_resume.score(job)[0] != RelevanceEngine().score(job)[0]
    visibility.score_posting(conn, with_resume, job["external_id"])
    conn.execute("UPDATE jobs SET score_detail = NULL")
    conn.commit()
    conn.close()

    exported = _feed(tmp_db, tmp_path)["jobs"][0]

    assert exported["score_detail"] == with_resume.score_detailed(job)[2]


@pytest.mark.parametrize("damage", [
    "UPDATE jobs SET score_detail = NULL, relevance_score = 0.91",
    "UPDATE jobs SET relevance_score = 0.91",
    "UPDATE jobs SET score_detail = 'not json', relevance_score = 0.91",
    "UPDATE jobs SET score_detail = NULL, matched_skills = '[\"python\"]'",
], ids=["no detail", "stale detail", "unreadable detail", "other skills"])
def test_a_detail_that_does_not_fit_the_score_is_left_out(tmp_db, tmp_path, caplog, damage):
    conn = get_conn(tmp_db)
    _scored(conn)
    _scored(conn, ext_id="p-2")
    conn.execute(damage + " WHERE external_id = 'p-2'")
    conn.commit()
    conn.close()

    with caplog.at_level(logging.WARNING, logger="export_data"):
        jobs = _by_id(_feed(tmp_db, tmp_path))

    assert "score_detail" in jobs["p-1"]
    assert "score_detail" not in jobs["p-2"]
    assert "1 job" in caplog.text


def test_sponsorship_appears_only_while_its_rule_is_on(tmp_db, tmp_path, set_profile):
    set_profile(needs_sponsorship=True)
    conn = get_conn(tmp_db)
    # upsert_job stores what it is given; ingest is what reads the description.
    job = _posting(description=DESC + " We offer visa sponsorship.", sponsorship=1)
    upsert_job(conn, job)
    visibility.score_posting(conn, RelevanceEngine(), job["external_id"])
    conn.commit()
    conn.close()

    on = _feed(tmp_db, tmp_path)
    assert "sponsorship" in [r["key"] for r in on["score_rubric"]]
    assert on["jobs"][0]["score_detail"]["p"]["sponsorship"] == 0.08

    # Switched off again, before the posting is scored anew.
    set_profile(needs_sponsorship=False)
    off = _feed(tmp_db, tmp_path)
    assert "sponsorship" not in [r["key"] for r in off["score_rubric"]]
    assert "score_detail" not in off["jobs"][0]


def test_the_raw_column_never_reaches_the_feed(tmp_db, tmp_path):
    conn = get_conn(tmp_db)
    _scored(conn)
    conn.close()
    assert isinstance(_feed(tmp_db, tmp_path)["jobs"][0]["score_detail"], dict)


def test_an_export_with_no_database_has_an_empty_rubric(tmp_path):
    assert export(str(tmp_path / "none.db"))["score_rubric"] == []


def test_export_reads_the_database_without_writing_to_it(tmp_db, tmp_path):
    conn = get_conn(tmp_db)
    _scored(conn)
    conn.execute("UPDATE jobs SET score_detail = NULL")
    conn.commit()
    conn.close()

    _feed(tmp_db, tmp_path)

    check = sqlite3.connect(tmp_db)
    assert check.execute("SELECT score_detail FROM jobs").fetchone() == (None,)
    check.close()
