"""Tests for the canonical scrape orchestrator (core/scrape_orchestrator.py).

The orchestrator is the single entry point shared by the CLI, the server and
the scheduled workflow. No test touches a real ATS or a browser: each one runs
against a temporary SQLite DB with the company list, the Playwright scraper and
the cycle counter stubbed out.
"""
import inspect
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import scrape_orchestrator
from core.scrape_orchestrator import run_scrape
from storage.db import init_db, get_conn


@pytest.fixture(autouse=True)
def _no_browser_no_counter_file(monkeypatch):
    """Never launch Chromium or read the committed api-data.json counter."""
    monkeypatch.setattr(
        "scrapers.playwright_scraper.scrape_all_playwright", lambda *a, **k: []
    )
    from scrapers.playwright_scraper import PlaywrightSweep
    monkeypatch.setattr(
        "scrapers.playwright_scraper.fetch_all_playwright",
        lambda *a, **k: PlaywrightSweep(),
    )
    monkeypatch.setattr(scrape_orchestrator, "_load_cycle_counter", lambda: 1)


@pytest.fixture
def empty_db_conn():
    """Fresh on-disk SQLite DB with schema initialised; companies patched to []."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    init_db(path)
    conn = get_conn(path)
    yield conn
    conn.close()
    try:
        os.unlink(path)
    except OSError:
        pass


def test_signature():
    """run_scrape must expose ONLY (conn, mode, status_broker) — no delay arg."""
    sig = inspect.signature(run_scrape)
    params = list(sig.parameters.keys())
    assert params == ["conn", "mode", "status_broker"], (
        f"Unexpected signature: {params}. Wave 2 contract requires delay to be "
        f"read from SCRAPE_DELAY env var, not a function arg."
    )
    # mode and status_broker must be keyword-only
    assert sig.parameters["mode"].kind == inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["status_broker"].kind == inspect.Parameter.KEYWORD_ONLY
    # mode must default to "fast"; status_broker must default to None
    assert sig.parameters["mode"].default == "fast"
    assert sig.parameters["status_broker"].default is None


def test_empty_db(monkeypatch, empty_db_conn):
    """With zero companies and empty scrapers, the cycle returns zeros — no crash."""
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [])
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda _cycle: [])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {})
    # Defang _load_scrapers so it doesn't repopulate SCRAPERS mid-test
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)

    stats = run_scrape(empty_db_conn, mode="fast")
    assert stats["companies"] == 0
    assert stats["found"] == 0
    assert stats["new"] == 0
    assert stats["updated"] == 0
    assert stats["errors"] == 0
    assert stats["relevant"] == 0
    assert "cycle" in stats


def test_no_broker(monkeypatch, empty_db_conn):
    """status_broker=None must not raise — covers the CLI path."""
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [])
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda _cycle: [])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)

    # Should complete without raising AttributeError on broker.tick/etc.
    stats = run_scrape(empty_db_conn, mode="fast", status_broker=None)
    assert stats is not None
    assert isinstance(stats, dict)


def test_broker_integration(monkeypatch, empty_db_conn):
    """A passed broker must receive start/tick/finish — even on an empty cycle
    we expect start() and finish() exactly once (no ticks because no companies)."""
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [])
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda _cycle: [])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)

    calls = {"start": 0, "tick": 0, "finish": 0, "is_running": 0}

    class MockBroker:
        def is_running(self):
            calls["is_running"] += 1
            return False

        def start(self, mode, total):
            calls["start"] += 1
            assert mode == "fast"
            assert total == 0

        def tick(self, *_args, **_kwargs):
            calls["tick"] += 1

        def finish(self, stats):
            calls["finish"] += 1
            assert isinstance(stats, dict)

    broker = MockBroker()
    stats = run_scrape(empty_db_conn, mode="fast", status_broker=broker)
    assert calls["start"] == 1
    assert calls["finish"] == 1
    assert "cycle" in stats


def test_broker_prearmed(monkeypatch, empty_db_conn):
    """If the broker is already armed (e.g. POST /api/scrape did try_start()),
    run_scrape must NOT call start() again — would reset started_at."""
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [])
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda _cycle: [])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)

    calls = {"start": 0, "finish": 0}

    class PreArmedBroker:
        def is_running(self):
            return True

        def start(self, mode, total):
            calls["start"] += 1

        def tick(self, *_args, **_kwargs):
            pass

        def finish(self, stats):
            calls["finish"] += 1

    run_scrape(empty_db_conn, mode="fast", status_broker=PreArmedBroker())
    assert calls["start"] == 0, "Pre-armed broker should not be re-started"
    assert calls["finish"] == 1, "finish() must still be called in the finally block"


def test_scrape_delay_env(monkeypatch, empty_db_conn):
    """SCRAPE_DELAY is read from env per call, not a constant or function arg."""
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [])
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda _cycle: [])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)

    # Set a goofy delay so the test fails fast if the orchestrator caches it
    monkeypatch.setenv("SCRAPE_DELAY", "0.0")
    stats = run_scrape(empty_db_conn, mode="fast")
    assert stats is not None


# ---------------------------------------------------------------------------
# A failed or partial fetch is not an empty board
# ---------------------------------------------------------------------------
from datetime import datetime, timedelta, timezone

from scrapers import utils as scraper_utils
from scrapers.utils import FetchResult, ScrapeError
from storage.db import mark_stale_jobs, upsert_job

DESC = ("Python SQL Spark Kafka Airflow ETL on Azure and AWS with Databricks. "
        "Senior role, 5+ years.")


def _raw_job(company, n, title="Senior Data Engineer"):
    return {
        "external_id": f"fake-{company}-{n}", "title": f"{title} {n}",
        "company": company, "location": "Remote", "description": DESC,
        "url": f"https://jobs.test/{company}/{n}", "ats": "fake",
    }


def _hours_ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _seed(conn, company, ids, *, hours_old=0, missing=0):
    """Insert active jobs for `company`, aged and with a miss counter."""
    for n in ids:
        job = _raw_job(company, n)
        job.update(relevance_score=0.6, matched_skills=["python"], tier="tier1")
        upsert_job(conn, job)
        conn.execute(
            "UPDATE jobs SET last_seen_at = ?, cycles_missing = ? WHERE external_id = ?",
            (_hours_ago(hours_old), missing, job["external_id"]),
        )
    conn.commit()


def _state(conn, company):
    rows = conn.execute(
        "SELECT external_id, is_active, cycles_missing FROM jobs WHERE company = ? "
        "ORDER BY external_id", (company,)).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


class _FakeScraper:
    """A scraper module: `outcomes` maps company name to a FetchResult or an
    exception to raise. Records how often each company was fetched."""

    def __init__(self, outcomes):
        self.outcomes = outcomes
        self.calls = []

    def fetch(self, company):
        self.calls.append(company["name"])
        outcome = self.outcomes[company["name"]]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def sweep(monkeypatch, empty_db_conn):
    """Run one cycle over fake companies served by a fake scraper."""
    monkeypatch.setattr(scraper_utils.time, "sleep", lambda s: None)
    monkeypatch.setenv("SCRAPE_DELAY", "0")

    def run(outcomes, **kwargs):
        scraper = _FakeScraper(outcomes)
        companies = [{"name": name, "ats": "fake", "slug": name.lower(), "tier": 1}
                     for name in outcomes]
        monkeypatch.setattr(scrape_orchestrator, "COMPANIES", companies)
        monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda _c: companies)
        monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"fake": scraper})
        monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
        return run_scrape(empty_db_conn, mode="fast", **kwargs), scraper

    return run, empty_db_conn


def test_failed_fetch_keeps_jobs_active_and_counts_an_error(sweep):
    run, conn = sweep
    _seed(conn, "DownCo", [1, 2, 3], hours_old=200, missing=2)

    stats, _ = run({"DownCo": ScrapeError("HTTP 500", status=500)})

    assert stats["errors"] == 1
    # Old enough for the 96 hour rule and one miss from the 3-miss rule: both
    # would close these jobs if a failed fetch counted as an empty board.
    assert _state(conn, "DownCo") == {
        "fake-DownCo-1": (1, 2), "fake-DownCo-2": (1, 2), "fake-DownCo-3": (1, 2),
    }


def test_rate_limited_company_is_left_alone_and_others_still_scrape(sweep):
    run, conn = sweep
    _seed(conn, "LimitedCo", [1, 2], hours_old=200, missing=2)
    _seed(conn, "GoodCo", [1, 2], hours_old=0, missing=2)

    stats, scraper = run({
        "LimitedCo": ScrapeError("HTTP 429", status=429),
        "GoodCo": FetchResult([_raw_job("GoodCo", 1)], complete=True),
    })

    assert stats["errors"] == 1
    assert _state(conn, "LimitedCo") == {"fake-LimitedCo-1": (1, 2), "fake-LimitedCo-2": (1, 2)}
    # The healthy company is judged on what it returned: job 1 was seen,
    # job 2 vanished for a third time and closes.
    assert _state(conn, "GoodCo") == {"fake-GoodCo-1": (1, 0), "fake-GoodCo-2": (0, 3)}


def test_stats_unread_counts_distinct_companies_not_errors(sweep):
    run, conn = sweep
    stats, _ = run({
        "DownCo": ScrapeError("HTTP 500", status=500),
        "LimitedCo": ScrapeError("HTTP 429", status=429),
        "GoodCo": FetchResult([_raw_job("GoodCo", 1)], complete=True),
    })
    assert stats["unread"] == 2
    assert stats["unread"] <= stats["companies"]


def test_three_failed_cycles_do_not_empty_the_board(sweep):
    run, conn = sweep
    _seed(conn, "FlakyCo", [1, 2, 3, 4, 5], hours_old=100, missing=0)

    for _ in range(3):
        stats, _ = run({"FlakyCo": ScrapeError("HTTP 429", status=429)})
        assert stats["errors"] == 1

    active = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE company = 'FlakyCo' AND is_active = 1").fetchone()[0]
    assert active == 5
    assert all(miss == 0 for _active, miss in _state(conn, "FlakyCo").values())


def test_unexpected_scraper_exception_is_an_error_not_an_empty_board(sweep):
    run, conn = sweep
    _seed(conn, "BuggyCo", [1, 2], hours_old=200, missing=2)

    stats, _ = run({"BuggyCo": RuntimeError("parser blew up")})

    assert stats["errors"] == 1
    assert _state(conn, "BuggyCo") == {"fake-BuggyCo-1": (1, 2), "fake-BuggyCo-2": (1, 2)}


def test_failed_fetch_is_retried_but_a_404_is_not(sweep):
    run, _conn = sweep

    _stats, scraper = run({"DownCo": ScrapeError("HTTP 503", status=503)})
    assert scraper.calls.count("DownCo") == 3

    _stats, scraper = run({"GoneCo": ScrapeError("HTTP 404", status=404)})
    assert scraper.calls.count("GoneCo") == 1


def test_partial_fetch_upserts_what_it_saw_but_skips_absence_and_closing(sweep):
    run, conn = sweep
    _seed(conn, "BigCo", [1, 2, 3], hours_old=200, missing=2)

    stats, _ = run({"BigCo": FetchResult([_raw_job("BigCo", 1)], complete=False,
                                         total_reported=3)})

    assert stats["errors"] == 1
    assert stats["updated"] == 0                    # same content: an unchanged sighting
    state = _state(conn, "BigCo")
    assert state["fake-BigCo-1"] == (1, 0)          # seen: refreshed
    assert state["fake-BigCo-2"] == (1, 2)          # not seen: untouched
    assert state["fake-BigCo-3"] == (1, 2)


def test_partial_fetch_still_adds_new_jobs(sweep):
    run, conn = sweep

    stats, _ = run({"BigCo": FetchResult([_raw_job("BigCo", 9)], complete=False)})

    assert stats["new"] == 1
    assert _state(conn, "BigCo") == {"fake-BigCo-9": (1, 0)}


def test_complete_fetch_counts_absence_and_closes_as_before(sweep):
    run, conn = sweep
    _seed(conn, "OkCo", [1, 2, 3], hours_old=0, missing=0)
    _seed(conn, "OkCo", [4], hours_old=200, missing=0)

    stats, _ = run({"OkCo": FetchResult([_raw_job("OkCo", 1)], complete=True)})

    assert stats["errors"] == 0
    state = _state(conn, "OkCo")
    assert state["fake-OkCo-1"] == (1, 0)
    assert state["fake-OkCo-2"] == (1, 1)   # absent once
    assert state["fake-OkCo-3"] == (1, 1)
    assert state["fake-OkCo-4"][0] == 0     # unseen for over 96 hours: closed


def test_empty_but_complete_board_still_counts_as_empty(sweep):
    """A real empty board (complete=True, no jobs) keeps the old behaviour."""
    run, conn = sweep
    _seed(conn, "EmptyCo", [1], hours_old=0, missing=2)

    stats, _ = run({"EmptyCo": FetchResult([], complete=True, total_reported=0)})

    assert stats["errors"] == 0
    assert _state(conn, "EmptyCo") == {"fake-EmptyCo-1": (0, 3)}


def test_scraper_without_fetch_falls_back_to_scrape(monkeypatch, sweep):
    """Older scraper modules only have scrape(); their result counts as complete."""
    run, conn = sweep
    _seed(conn, "OldCo", [1, 2], hours_old=0, missing=0)

    class OldScraper:
        def scrape(self, company):
            yield _raw_job("OldCo", 1)

    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"fake": OldScraper()})
    companies = [{"name": "OldCo", "ats": "fake", "slug": "oldco", "tier": 1}]
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", companies)
    stats = run_scrape(conn, mode="fast")

    assert stats["errors"] == 0
    assert _state(conn, "OldCo") == {"fake-OldCo-1": (1, 0), "fake-OldCo-2": (1, 1)}


def test_failed_fetch_reports_the_error_to_the_broker(sweep):
    run, _conn = sweep
    ticks = []

    class Broker:
        def is_running(self):
            return False

        def start(self, mode, total):
            pass

        def tick(self, name, **kw):
            ticks.append((name, kw.get("error_delta", 0)))

        def finish(self, stats):
            pass

    run({"DownCo": ScrapeError("HTTP 500", status=500),
         "PartialCo": FetchResult([_raw_job("PartialCo", 1)], complete=False),
         "FineCo": FetchResult([_raw_job("FineCo", 1)], complete=True)},
        status_broker=Broker())

    assert dict(ticks) == {"DownCo": 1, "PartialCo": 1, "FineCo": 0}


# ---------------------------------------------------------------------------
# Playwright targets follow the same rules
# ---------------------------------------------------------------------------
def _pw_sweep(monkeypatch, *, jobs=(), complete=(), incomplete=(), failed=()):
    from scrapers import playwright_scraper as pw

    monkeypatch.setattr(
        pw, "fetch_all_playwright",
        lambda *a, **k: pw.PlaywrightSweep(
            jobs=list(jobs), complete=set(complete),
            incomplete=set(incomplete), failed=set(failed)),
    )


def _pw_job(company, n):
    return _raw_job(company, n) | {"external_id": f"pw-{company}-{n}", "ats": "custom",
                                   "tier": "platinum"}


def test_playwright_page_failure_does_not_close_its_jobs(monkeypatch, sweep):
    run, conn = sweep
    _seed(conn, "Jane Street", [1, 2], hours_old=200, missing=2)
    _pw_sweep(monkeypatch, failed={"Jane Street"})

    stats, _ = run({})

    assert stats["errors"] == 1
    assert _state(conn, "Jane Street") == {
        "fake-Jane Street-1": (1, 2), "fake-Jane Street-2": (1, 2)}


def test_playwright_incomplete_read_keeps_absent_jobs(monkeypatch, sweep):
    run, conn = sweep
    _seed(conn, "Jane Street", [1, 2], hours_old=200, missing=2)
    seen = _pw_job("Jane Street", 7)
    _pw_sweep(monkeypatch, jobs=[seen], incomplete={"Jane Street"})

    stats, _ = run({})

    assert stats["errors"] == 1
    state = _state(conn, "Jane Street")
    assert state["fake-Jane Street-1"] == (1, 2)
    assert state["fake-Jane Street-2"] == (1, 2)
    assert state["pw-Jane Street-7"] == (1, 0)      # what it did see is stored


def test_playwright_complete_read_counts_absence(monkeypatch, sweep):
    run, conn = sweep
    _seed(conn, "Two Sigma", [1, 2], hours_old=0, missing=2)
    _pw_sweep(monkeypatch, jobs=[_pw_job("Two Sigma", 1)], complete={"Two Sigma"})

    stats, _ = run({})

    assert stats["errors"] == 0
    assert _state(conn, "Two Sigma") == {
        "fake-Two Sigma-1": (0, 3), "fake-Two Sigma-2": (0, 3),
        "pw-Two Sigma-1": (1, 0)}


@pytest.mark.parametrize("problem", ["no module", "no browser"])
def test_playwright_that_cannot_run_is_not_an_error(monkeypatch, sweep, problem):
    """Missing package or missing Chromium (the Render image has neither a
    browser nor a reason to error every cycle) skips the stage quietly."""
    run, conn = sweep
    _seed(conn, "Jane Street", [1], hours_old=200, missing=2)
    from scrapers import playwright_scraper as pw

    def cannot_run(*a, **k):
        if problem == "no module":
            raise ImportError("No module named playwright")
        raise pw.BrowserUnavailable("no chromium", company="Jane Street", ats="playwright")

    monkeypatch.setattr(pw, "fetch_all_playwright", cannot_run)

    stats, _ = run({})

    assert stats["errors"] == 0
    assert _state(conn, "Jane Street") == {"fake-Jane Street-1": (1, 2)}


# ---------------------------------------------------------------------------
# mark_stale_jobs can be limited to companies that were really fetched
# ---------------------------------------------------------------------------
def test_mark_stale_jobs_default_closes_every_old_job(empty_db_conn):
    _seed(empty_db_conn, "A", [1], hours_old=200)
    _seed(empty_db_conn, "B", [1], hours_old=200)
    _seed(empty_db_conn, "C", [1], hours_old=1)

    closed = mark_stale_jobs(empty_db_conn, hours=96)
    empty_db_conn.commit()

    assert closed == 2
    assert _state(empty_db_conn, "A") == {"fake-A-1": (0, 0)}
    assert _state(empty_db_conn, "B") == {"fake-B-1": (0, 0)}
    assert _state(empty_db_conn, "C") == {"fake-C-1": (1, 0)}


def test_mark_stale_jobs_only_touches_the_given_companies(empty_db_conn):
    _seed(empty_db_conn, "Fetched", [1], hours_old=200)
    _seed(empty_db_conn, "Failed", [1], hours_old=200)

    closed = mark_stale_jobs(empty_db_conn, hours=96, companies={"Fetched"})
    empty_db_conn.commit()

    assert closed == 1
    assert _state(empty_db_conn, "Fetched") == {"fake-Fetched-1": (0, 0)}
    assert _state(empty_db_conn, "Failed") == {"fake-Failed-1": (1, 0)}


def test_mark_stale_jobs_with_no_companies_closes_nothing(empty_db_conn):
    _seed(empty_db_conn, "Failed", [1], hours_old=200)

    assert mark_stale_jobs(empty_db_conn, hours=96, companies=set()) == 0
    assert _state(empty_db_conn, "Failed") == {"fake-Failed-1": (1, 0)}


def test_mark_stale_jobs_handles_more_companies_than_sqlite_variables(empty_db_conn):
    _seed(empty_db_conn, "Needle", [1], hours_old=200)
    many = {f"Company {i}" for i in range(2500)} | {"Needle"}

    assert mark_stale_jobs(empty_db_conn, hours=96, companies=many) == 1


def test_company_with_two_boards_counts_as_read_only_when_both_are(monkeypatch, sweep):
    """One name can have two boards (or an API board and a browser page). If
    either read fails, the other board's success must not stand in for it."""
    run, conn = sweep
    _seed(conn, "SplitCo", [1, 2], hours_old=200, missing=2)

    class ByBoard:
        def fetch(self, company):
            if company["slug"] == "broken":
                raise ScrapeError("HTTP 500", status=500)
            return FetchResult([_raw_job("SplitCo", 1)], complete=True)

    companies = [{"name": "SplitCo", "ats": "fake", "slug": slug, "tier": 1}
                 for slug in ("good", "broken")]
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", companies)
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"fake": ByBoard()})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)

    stats = run_scrape(conn, mode="fast")

    assert stats["errors"] == 1
    assert _state(conn, "SplitCo") == {"fake-SplitCo-1": (1, 0), "fake-SplitCo-2": (1, 2)}


def test_api_board_success_does_not_cover_a_failed_playwright_page(monkeypatch, sweep):
    run, conn = sweep
    _seed(conn, "Dual Co", [1, 2], hours_old=200, missing=2)
    _pw_sweep(monkeypatch, failed={"Dual Co"})

    stats, _ = run({"Dual Co": FetchResult([_raw_job("Dual Co", 1)], complete=True)})

    assert stats["errors"] == 1
    assert _state(conn, "Dual Co") == {"fake-Dual Co-1": (1, 0), "fake-Dual Co-2": (1, 2)}


# ---------------------------------------------------------------------------
# A company that moved from the browser to a job-board API
# ---------------------------------------------------------------------------
# Old rows carry browser ids, which the API never returns. They must close by
# the normal absence rule once the API board is read in full, and an
# application saved against an old id must stay.

_MOVED = [
    ("OpenAI", "OpenAI"),
    ("Jane Street", "Jane Street"),
    ("AQR Capital", "AQR"),  # the browser target stored a shorter name
]


def _seed_browser_row(conn, stored_name, *, hours_old):
    ext_id = f"pw-{stored_name}-old"
    upsert_job(conn, {
        "external_id": ext_id, "title": "Data Engineer", "company": stored_name,
        "description": "Data Engineer", "url": "https://old.example.test/1",
        "ats": "custom", "tier": "platinum",
        "relevance_score": 0.6, "matched_skills": ["python"],
    })
    conn.execute("UPDATE jobs SET last_seen_at = ? WHERE external_id = ?",
                 (_hours_ago(hours_old), ext_id))
    conn.execute(
        "INSERT INTO applications (external_id, title, company, status, saved_at, updated_at) "
        "VALUES (?, 'Data Engineer', ?, 'applied', ?, ?)",
        (ext_id, stored_name, _hours_ago(1), _hours_ago(1)))
    conn.commit()
    return ext_id


def _run_configured_company(monkeypatch, conn, name, outcome):
    """One cycle over the real config entry of `name`, its board stubbed."""
    from config.companies import COMPANIES

    company = next(c for c in COMPANIES if c["name"] == name)
    monkeypatch.setattr(scraper_utils.time, "sleep", lambda s: None)
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [company])
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda _c: [company])
    # Registered under the API names only, as in a real run: a company still
    # marked for the browser would be skipped here.
    scraper = _FakeScraper({name: outcome})
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS",
                        {"greenhouse": scraper, "ashby": scraper})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    return run_scrape(conn, mode="fast")


def _is_active(conn, ext_id):
    return conn.execute("SELECT is_active FROM jobs WHERE external_id = ?",
                        (ext_id,)).fetchone()[0]


def _application_status(conn, ext_id):
    row = conn.execute("SELECT status FROM applications WHERE external_id = ?",
                       (ext_id,)).fetchone()
    return row[0] if row else None


@pytest.mark.parametrize("name,stored_name", _MOVED)
def test_old_browser_rows_close_after_three_complete_api_reads(
        monkeypatch, empty_db_conn, name, stored_name):
    conn = empty_db_conn
    old = _seed_browser_row(conn, stored_name, hours_old=1)
    board = FetchResult([_raw_job(name, 1)], complete=True)

    active = []
    for _ in range(3):
        _run_configured_company(monkeypatch, conn, name, board)
        active.append(_is_active(conn, old))

    assert active == [1, 1, 0]
    assert _is_active(conn, f"fake-{name}-1") == 1
    assert _application_status(conn, old) == "applied"


@pytest.mark.parametrize("name,stored_name", _MOVED)
def test_old_browser_rows_unseen_for_days_close_on_the_first_complete_read(
        monkeypatch, empty_db_conn, name, stored_name):
    conn = empty_db_conn
    old = _seed_browser_row(conn, stored_name, hours_old=200)

    _run_configured_company(monkeypatch, conn, name,
                            FetchResult([_raw_job(name, 1)], complete=True))

    assert _is_active(conn, old) == 0
    assert _application_status(conn, old) == "applied"


@pytest.mark.parametrize("outcome", [
    ScrapeError("HTTP 500", status=500),
    FetchResult([], complete=False),
], ids=["failed", "partial"])
@pytest.mark.parametrize("name,stored_name", _MOVED)
def test_old_browser_rows_stay_while_the_api_board_cannot_be_read(
        monkeypatch, empty_db_conn, name, stored_name, outcome):
    conn = empty_db_conn
    old = _seed_browser_row(conn, stored_name, hours_old=200)

    for _ in range(3):
        _run_configured_company(monkeypatch, conn, name, outcome)

    assert _is_active(conn, old) == 1
