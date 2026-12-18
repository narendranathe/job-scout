"""Resume vs job fit score: one formula, one place.

The dashboard shows a per-card Resume Match chip from /api/vault/job-fit and a
ranked list from /api/vault/best-match. Both must report the same combined
score (60% skill match + 40% TF-IDF similarity), and the tokenizer must not
keep sentence punctuation on words.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

RESUME = (
    "Senior data engineer. Built Python and SQL pipelines on AWS with Spark "
    "and Airflow. Led Kafka streaming work and Docker deployments."
)
JOB = (
    "We need a data engineer who knows Python, SQL, Spark, Kafka and AWS. "
    "Experience with Terraform is a plus. You will run pipelines on AWS."
)


@pytest.fixture
def vault_db(tmp_path):
    from storage.db import get_conn, init_db, upsert_resume_version
    from storage.profile_manager import extract_skills_from_resume

    path = str(tmp_path / "fit.db")
    init_db(path)
    conn = get_conn(path)
    upsert_resume_version(
        conn,
        version_key="de_main",
        display_name="Data Engineer",
        resume_text=RESUME,
        skills=extract_skills_from_resume(RESUME),
    )
    conn.commit()
    conn.close()
    return path


# --- tokenizer ---------------------------------------------------------


def test_tokenizer_strips_trailing_period_and_hyphen():
    from storage.resume_vault import _tokenize

    tokens = _tokenize("We run everything on aws. Also spark- and kafka.")
    assert "aws" in tokens
    assert "spark" in tokens
    assert "kafka" in tokens
    assert "aws." not in tokens
    assert "spark-" not in tokens
    assert "kafka." not in tokens


def test_tokenizer_keeps_inner_punctuation():
    from storage.resume_vault import _tokenize

    tokens = _tokenize("Node.js, c++ and c# and scikit-learn.")
    assert "node.js" in tokens
    assert "c++" in tokens
    assert "c#" in tokens
    assert "scikit-learn" in tokens


def test_tokenizer_drops_stopwords_that_end_a_sentence():
    from storage.resume_vault import _tokenize

    assert _tokenize("This is what we use.") == ["what"]


def test_sentence_final_word_matches_in_similarity():
    from storage.resume_vault import _build_tfidf, _cosine_sim, _tokenize

    resume = _tokenize("python sql spark aws")
    with_period = _tokenize("python sql spark aws.")
    vecs = _build_tfidf([resume, with_period])
    assert _cosine_sim(vecs[0], vecs[1]) == pytest.approx(1.0)


# --- formula -----------------------------------------------------------


def test_combined_fit_score_is_sixty_forty():
    from storage.resume_vault import combined_fit_score

    assert combined_fit_score(1.0, 0.0) == pytest.approx(0.6)
    assert combined_fit_score(0.0, 1.0) == pytest.approx(0.4)
    assert combined_fit_score(0.5, 0.25) == pytest.approx(0.4)
    assert combined_fit_score(1.0, 1.0) == pytest.approx(1.0)
    assert combined_fit_score(0.0, 0.0) == 0.0


# --- compare_resume_to_job ---------------------------------------------


def test_compare_resume_to_job_returns_combined_score(vault_db):
    from storage.resume_vault import compare_resume_to_job

    result = compare_resume_to_job("de_main", JOB, db_path=vault_db)
    assert "error" not in result
    assert isinstance(result["combined_score"], float)
    assert 0.0 < result["combined_score"] <= 1.0
    # The old keys are still there.
    for key in ("tfidf_similarity", "skill_match_pct", "fit", "resume_version",
                "matched_skills", "missing_skills", "extra_skills",
                "keyword_gaps", "recommendation"):
        assert key in result


def test_compare_and_best_match_agree_on_the_same_resume(vault_db):
    from storage.resume_vault import compare_resume_to_job, find_best_resume_for_job

    single = compare_resume_to_job("de_main", JOB, db_path=vault_db)
    ranked = find_best_resume_for_job(JOB, db_path=vault_db)
    assert len(ranked) == 1
    assert single["combined_score"] == ranked[0]["combined_score"]
    assert single["tfidf_similarity"] == ranked[0]["tfidf_similarity"]


def test_compare_combined_score_uses_the_formula(vault_db):
    from storage.resume_vault import combined_fit_score, compare_resume_to_job
    from storage.profile_manager import extract_skills_from_resume

    result = compare_resume_to_job("de_main", JOB, db_path=vault_db)
    job_skills = set(extract_skills_from_resume(JOB))
    matched = set(result["matched_skills"])
    assert matched and matched <= job_skills
    expected = combined_fit_score(len(matched) / len(job_skills),
                                  result["tfidf_similarity"])
    assert result["combined_score"] == pytest.approx(expected)


def test_compare_combined_score_with_no_job_skills_is_still_in_range(vault_db):
    from storage.resume_vault import compare_resume_to_job

    result = compare_resume_to_job(
        "de_main", "Looking for a friendly person to join our team.", db_path=vault_db
    )
    assert 0.0 <= result["combined_score"] <= 1.0


def test_compare_unknown_version_still_returns_error(vault_db):
    from storage.resume_vault import compare_resume_to_job

    result = compare_resume_to_job("nope", JOB, db_path=vault_db)
    assert "error" in result
    assert "combined_score" not in result
