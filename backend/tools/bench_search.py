"""Measure query-only search latency on synthetic postings.

Run from the backend directory:

    python tools/bench_search.py [--rows 50000]

The postings are written to a temporary database that is deleted afterwards.
"""
from __future__ import annotations

import argparse
import os
import random
import statistics
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))

from search.models import SearchRequest  # noqa: E402
from search.service import search  # noqa: E402
from search.skills import load_skills  # noqa: E402
from search.taxonomy import classify, load_taxonomy, normalise_title  # noqa: E402
from storage.db import get_conn, init_db, upsert_job  # noqa: E402

LOCATIONS = ("Remote, US", "New York, NY", "San Francisco, CA", "London, UK",
             "Berlin, Germany", "Austin, TX", "Toronto, Canada", "Bangalore, India")
LEVELS = ("", "", "Senior ", "Staff ", "Junior ", "Lead ")
FILLER = ("team", "build", "customers", "plan", "work", "own", "improve", "product",
          "systems", "report", "clear", "support", "design", "review", "ship", "measure")
QUERIES = ("data engineer", "AI", "software engineer", "product manager", "designer",
           "machine learning", "nurse", "accountant", "sales", "site reliability",
           "python", "kubernetes", "recruiter", "marketing", "security engineer",
           "quant", "frontend developer", "legal counsel", "customer success",
           "research engineer", "analyst", "firmware", "senior data engineer streaming",
           "operations manager", "team")
RUNS = 50


def _build(conn, rows: int, today: date) -> None:
    rng = random.Random(7)
    taxonomy = load_taxonomy()
    skills = [s.label for s in load_skills().skills.values()]
    titles = [p for fam in taxonomy.families.values() for p in fam.title_phrases]
    for i in range(rows):
        title = rng.choice(LEVELS) + rng.choice(titles).title()
        words = rng.choices(FILLER, k=150) + rng.sample(skills, 8)
        rng.shuffle(words)
        location = rng.choice(LOCATIONS)
        upsert_job(conn, {
            "external_id": "bench-%d" % i,
            "title": title,
            "company": "Company %d" % rng.randrange(600),
            "location": location,
            "is_remote": location.startswith("Remote"),
            "description": " ".join(words),
        })
        published = datetime.combine(
            today - timedelta(days=rng.randrange(90)), datetime.min.time(), timezone.utc
        ).isoformat()
        job_id = conn.execute(
            "SELECT id FROM jobs WHERE external_id = ?", ("bench-%d" % i,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE jobs SET norm_title = ?, ats_published_at = ?, first_seen_at = ? "
            "WHERE id = ?",
            (normalise_title(title), published, published, job_id),
        )
        conn.executemany(
            "INSERT INTO job_family (job_id, family, weight) VALUES (?, ?, ?)",
            [(job_id, f, w) for f, w in classify(title, "", taxonomy)],
        )
    conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=50000)
    args = parser.parse_args()
    today = datetime.now(timezone.utc).date()

    with tempfile.TemporaryDirectory(prefix="jobscout-bench-") as tmp:
        path = os.path.join(tmp, "bench.db")
        init_db(path)
        conn = get_conn(path)
        try:
            started = time.perf_counter()
            _build(conn, args.rows, today)
            print("built %d postings in %.0f s" % (args.rows, time.perf_counter() - started))
            timings = []
            for i in range(RUNS):
                location = LOCATIONS[i % len(LOCATIONS)] if i % 3 == 0 else None
                request = SearchRequest(text=QUERIES[i % len(QUERIES)], location=location)
                started = time.perf_counter()
                search(conn, request, today=today)
                timings.append((time.perf_counter() - started) * 1000)
        finally:
            conn.close()

    timings.sort()
    p95 = timings[min(len(timings) - 1, int(len(timings) * 0.95))]
    print("%d queries: p50 %.1f ms, p95 %.1f ms, max %.1f ms"
          % (len(timings), statistics.median(timings), p95, timings[-1]))


if __name__ == "__main__":
    main()
