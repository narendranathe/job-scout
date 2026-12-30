"""Every posting is stored; users see only those passing the title gate and the
score threshold, applied when the data is read.
"""
import importlib
from datetime import datetime, timezone

import pytest

from config.profile import PROFILE
from core import scrape_orchestrator, visibility
from core.relevance import RelevanceEngine
from core.scrape_orchestrator import run_scrape
from core.state import State
from export_data import FEED_LIMIT, export
from scrapers import playwright_scraper as pw
from scrapers.utils import FetchResult
from storage.db import get_conn, get_stats, init_db, upsert_job


def _notifier():
    # Other tests reload this module, so look it up when it is patched.
    return importlib.import_module("alerts.notifier")

DESC = ("Python SQL Spark Kafka Airflow ETL data pipeline on AWS and Databricks. "
        "Senior role, 5+ years. Salary $200,000 - $240,000.")


def _posting(n, title="Senior Data Engineer", description=DESC, location="Remote"):
    return {"external_id": f"v-{n}", "title": title, "description": description,
            "location": location, "url": f"https://jobs.test/{n}"}


def _board():
    """One posting users see, one failing the title gate, one below the threshold."""
    return [
        _posting("shown"),
        _posting("title", title="Product Designer"),
        _posting("score", title="Data Specialist", description="Filing.", location="Oslo"),
    ]


class _Broker:
    def __init__(self):
        self.ticks, self.final = [], None

    def is_running(self):
        return False

    def start(self, mode, total):
        pass

    def tick(self, name, **kw):
        self.ticks.append(kw)

    def finish(self, stats):
        self.final = stats


@pytest.fixture
def scrape(monkeypatch, db_conn):
    board = []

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

    def run(postings, **kwargs):
        board[:] = postings
        return run_scrape(db_conn, **kwargs)

    return run, db_conn


def _rows(conn):
    return {r["external_id"]: dict(r) for r in conn.execute("SELECT * FROM jobs")}


def test_predicate_needs_both_the_title_and_the_score():
    threshold = PROFILE["min_score_threshold"]
    assert visibility.is_visible("Senior Data Engineer", threshold)
    assert not visibility.is_visible("Senior Data Engineer", threshold - 0.01)
    assert not visibility.is_visible("Senior Data Engineer", None)
    assert not visibility.is_visible("Product Designer", 0.99)
    assert not visibility.is_visible(None, 0.99)


def test_every_posting_is_stored_and_scored_with_tier_and_salary(scrape):
    run, conn = scrape
    run(_board())

    rows = _rows(conn)
    assert set(rows) == {"v-shown", "v-title", "v-score"}
    assert all(r["relevance_score"] is not None for r in rows.values())
    shown = rows["v-shown"]
    assert (shown["tier"], shown["salary_max"]) == ("platinum", 240000)
    score, matched = RelevanceEngine().score(shown)
    assert shown["relevance_score"] == score
    assert "python" in matched and "python" in shown["matched_skills"]
    assert rows["v-score"]["relevance_score"] < PROFILE["min_score_threshold"]


def test_score_follows_the_resume(scrape):
    run, conn = scrape
    run(_board())
    before = _rows(conn)["v-shown"]["relevance_score"]
    conn.execute(
        "INSERT INTO resume_versions (version_key, display_name, resume_text, created_at, "
        "updated_at) VALUES ('r', 'r', 'gardening pottery', 'x', 'x')")
    conn.commit()
    run(_board())
    assert _rows(conn)["v-shown"]["relevance_score"] < before


def test_run_counts_shown_to_users_cover_visible_postings_only(scrape):
    run, conn = scrape
    broker = _Broker()
    stats = run(_board(), status_broker=broker)

    assert (stats["found"], stats["new"]) == (3, 3)
    assert (stats["visible"], stats["visible_new"], stats["visible_updated"]) == (1, 1, 0)
    row = conn.execute("SELECT * FROM scrape_runs").fetchone()
    assert (row["jobs_found"], row["new_jobs"], row["updated_jobs"]) == (3, 1, 0)
    assert [t["new_delta"] for t in broker.ticks] == [1]
    assert (broker.final["new"], broker.final["relevant"], broker.final["skipped"]) == (1, 1, 2)
    state = State()
    state.record_cycle(1.0, stats)
    assert state.total_new == 1


def test_updates_are_counted_for_visible_postings_only(scrape):
    run, conn = scrape
    run(_board())
    changed = [p | {"url": p["url"] + "/2"} for p in _board()]
    stats = run(changed)
    assert (stats["updated"], stats["visible_updated"], stats["visible_new"]) == (3, 1, 0)


def test_posting_is_new_to_users_when_it_first_becomes_visible(scrape):
    run, conn = scrape
    weak = _posting("later", description="Filing.", location="Oslo", title="Data Specialist")
    assert run([weak], status_broker=_Broker())["visible_new"] == 0
    stats = run([weak | {"description": DESC}], status_broker=_Broker())
    assert (stats["new"], stats["visible_new"], stats["visible_updated"]) == (0, 1, 0)


@pytest.fixture
def posts(monkeypatch):
    """Every HTTP post the notifier makes, with each channel it knows configured."""
    notifier = _notifier()
    sent = []
    monkeypatch.setattr(notifier, "DISCORD_WEBHOOK", "https://discord.example.test/hook")
    monkeypatch.setattr(notifier, "TELEGRAM_TOKEN", "token")
    monkeypatch.setattr(notifier, "TELEGRAM_CHAT_ID", "chat")
    monkeypatch.setattr(notifier.requests, "post", lambda *a, **k: sent.append((a, k)))
    return sent


def test_a_server_scrape_sends_no_per_posting_alert(scrape, posts):
    run, conn = scrape

    # A platinum-tier "Senior Data Engineer" is a dream job by any setting.
    run(_board(), status_broker=_Broker())
    run(_board() + [_posting("later")], status_broker=_Broker())

    assert posts == []


def test_the_scrape_does_not_ask_the_notifier_about_postings(scrape, monkeypatch):
    run, conn = scrape
    asked = []

    def boom(job):
        asked.append(job)
        raise RuntimeError("channel down")

    monkeypatch.setattr(_notifier(), "notify_dream_job", boom)
    stats = run(_board(), status_broker=_Broker())
    assert (stats["errors"], stats["visible_new"]) == (0, 1)
    assert asked == []


def _store(conn, ext_id, title, score, **extra):
    upsert_job(conn, {
        "external_id": ext_id, "title": title, "company": "Stripe",
        "location": "Remote", "relevance_score": score,
        "posted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), **extra,
    })


@pytest.fixture
def mixed_db(tmp_path):
    """More hidden rows than the feed holds, all outranking the 2 visible ones."""
    path = str(tmp_path / "mixed.db")
    init_db(path)
    conn = get_conn(path)
    for n in range(FEED_LIMIT + 100):
        _store(conn, f"hidden-{n}", "Product Designer", 0.99, salary_max=900000,
               location="Atlantis", company="HiddenCo")
    _store(conn, "low", "Data Engineer", 0.1, location="Atlantis")
    _store(conn, "a", "Data Engineer", 0.8, salary_max=200000, location="Denver")
    _store(conn, "b", "Data Engineer", 0.4, salary_max=100000, location="Denver")
    conn.commit()
    conn.close()
    return path


def test_export_filters_before_the_row_limit(mixed_db):
    data = export(mixed_db)
    assert [j["external_id"] for j in data["jobs"]] == ["a", "b"]
    assert data["total_active"] == 2
    assert data["stats"]["total_jobs"] == 2
    assert data["stats"]["avg_salary"] == 150000
    assert data["stats"]["companies_tracked"] == 1


def test_stats_count_visible_postings_only(mixed_db):
    stats = get_stats(mixed_db)
    assert (stats["total"], stats["high_match"], stats["companies"]) == (2, 1, 1)
    assert stats["avg_salary"] == 150000


def test_rosters_count_visible_postings_only(mixed_db, monkeypatch):
    from flask import Flask

    from core import config
    from routes import roster_routes

    monkeypatch.setattr(config, "DB_PATH", mixed_db)
    monkeypatch.setattr(roster_routes, "_cache", {})
    app = Flask(__name__)
    app.register_blueprint(roster_routes.roster_bp)
    client = app.test_client()

    companies = client.get("/api/companies-roster").get_json()["companies"]
    assert {c["name"]: c["job_count_30d"] for c in companies}["Stripe"] == 2
    locations = client.get("/api/locations-roster").get_json()["locations"]
    assert locations == [{"location": "Denver", "job_count": 2}]
