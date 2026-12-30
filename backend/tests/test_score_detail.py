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
    job = _job(description=_every_skill() + " senior, visa sponsorship",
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
    job = _job(title="Office Manager", description="US citizen only.", location="Oslo",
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
