"""Ranking quality guard on the hand-graded sample corpus.

Grades run from 0 to 3 and were assigned by reading each posting. nDCG@10 uses
the gain ``2 ** grade - 1`` and the discount ``log2(position + 1)``.
"""
import json
import math
import os
from datetime import date

from search.models import SearchRequest
from search.sample import load_sample_corpus
from search.service import search
from search.taxonomy import classify, load_taxonomy
from storage.db import get_conn, init_db

TODAY = date(2026, 1, 15)
HERE = os.path.dirname(__file__)
GRADES = os.path.join(HERE, "fixtures", "search_quality_grades.json")
SAMPLE = os.path.join(HERE, "..", "config", "sample_corpus.json")


def _load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _dcg(grades):
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(grades[:10]))


def _sample_db(path):
    init_db(path)
    conn = get_conn(path)
    load_sample_corpus(conn, today=TODAY)
    taxonomy = load_taxonomy()
    for row in conn.execute("SELECT id, title, department FROM jobs").fetchall():
        conn.executemany(
            "INSERT INTO job_family (job_id, family, weight) VALUES (?, ?, ?)",
            [(row["id"], f, w)
             for f, w in classify(row["title"], row["department"], taxonomy)],
        )
    conn.commit()
    return conn


def test_ndcg_at_10_query_only_not_below_baseline(tmp_path):
    fixture = _load(GRADES)
    conn = _sample_db(str(tmp_path / "quality.db"))
    try:
        scores = []
        for entry in fixture["queries"]:
            response = search(conn, SearchRequest(text=entry["query"], limit=10), today=TODAY)
            grades = entry["grades"]
            got = [grades.get(r.job.external_id, 0) for r in response.results]
            scores.append(_dcg(got) / _dcg(sorted(grades.values(), reverse=True)))
    finally:
        conn.close()
    mean = sum(scores) / len(scores)
    baseline = fixture["baseline"]["query_only"]
    assert mean >= 0.6, mean
    assert mean >= baseline - 0.02, (mean, baseline)


def test_grades_reference_existing_sample_ids():
    fixture = _load(GRADES)
    known = {p["external_id"] for p in _load(SAMPLE)["postings"]}
    assert 28 <= len(fixture["queries"]) <= 35
    assert len({e["query"] for e in fixture["queries"]}) == len(fixture["queries"])
    for entry in fixture["queries"]:
        assert entry["grades"], entry["query"]
        assert set(entry["grades"]) <= known, entry["query"]
        assert set(entry["grades"].values()) <= {0, 1, 2, 3}, entry["query"]
        assert max(entry["grades"].values()) > 0, entry["query"]
