"""Tests for the canonical scrape orchestrator (core/scrape_orchestrator.py).

The orchestrator is the single entry point shared by the CLI, the server and
the scheduled workflow. No test touches a real ATS or a browser: each one runs
against a temporary SQLite DB with the company list, the scrapers and the
Playwright targets replaced by fakes.
"""
import inspect
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import config, scrape_orchestrator
from core.scrape_orchestrator import run_scrape
from scrapers import greenhouse
from scrapers import playwright_scraper as pw
from scrapers import utils as scraper_utils
from scrapers.utils import FetchResult, ScrapeError
from storage.db import mark_stale_jobs, meta_get, upsert_job

DESC = "Python SQL Spark Kafka Airflow ETL. Senior role, 5+ years."


def _raw_job(company, n, title="Senior Data Engineer"):
    return {
        "external_id": f"fake-{company}-{n}", "title": f"{title} {n}",
        "company": company, "location": "Remote", "description": DESC,
        "url": f"https://jobs.test/{company}/{n}", "ats": "greenhouse",
    }


def _hours_ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _seed(conn, company, ids, *, hours_old=0, missing=0):
    """Insert active jobs for `company`, aged and with a miss counter."""
    for n in ids:
        job = _raw_job(company, n)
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


def _day(conn, company):
    return conn.execute("SELECT * FROM company_daily WHERE company = ?", (company,)).fetchone()


class _FakeModule:
    """A scraper module: `outcomes` maps company name to a FetchResult or an
    exception to raise. Records how often each company was fetched."""

    def __init__(self):
        self.outcomes = {}
        self.calls = []

    def fetch(self, company):
        self.calls.append(company["name"])
        outcome = self.outcomes[company["name"]]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """No real company list, no browser, no waiting, default settings."""
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setattr(pw, "PLAYWRIGHT_TARGETS", [])
    monkeypatch.setattr(pw, "fetch_playwright_company",
                        lambda target: pytest.fail("unexpected browser fetch"))
    monkeypatch.setattr(scraper_utils.time, "sleep", lambda s: None)
    monkeypatch.setattr(scrape_orchestrator.time, "sleep", lambda s: None)
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)


@pytest.fixture
def sweep(monkeypatch, db_conn):
    """Run one cycle over fake companies served by a fake scraper."""
    module = _FakeModule()

    def run(outcomes, *, tiers=None, **kwargs):
        module.outcomes = outcomes
        companies = [{"name": name, "ats": "greenhouse", "slug": name.lower(),
                      "tier": (tiers or {}).get(name, 1)} for name in outcomes]
        monkeypatch.setattr(scrape_orchestrator, "COMPANIES", companies)
        monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"greenhouse": module})
        return run_scrape(db_conn, **kwargs)

    run.module = module
    return run, db_conn


def _browser(monkeypatch, outcomes):
    """Turn the browser stage on with fake targets; outcomes as for _FakeModule."""
    monkeypatch.setenv("SCRAPE_BROWSER", "1")
    targets = [{"name": name, "ats": "custom", "tier": "platinum",
                "url": f"https://{name}.test"} for name in outcomes]
    monkeypatch.setattr(pw, "PLAYWRIGHT_TARGETS", targets)
    module = _FakeModule()
    module.outcomes = outcomes
    monkeypatch.setattr(pw, "fetch_playwright_company", module.fetch)
    return module


def _pw_job(company, n):
    return _raw_job(company, n) | {"external_id": f"pw-{company}-{n}", "ats": "custom",
                                   "tier": "platinum"}


class _Broker:
    def __init__(self, running=False):
        self.running = running
        self.starts = []
        self.ticks = []
        self.finished = []

    def is_running(self):
        return self.running

    def start(self, mode, total):
        self.starts.append((mode, total))

    def tick(self, name, **kw):
        self.ticks.append((name, kw.get("error_delta", 0)))

    def finish(self, stats):
        self.finished.append(stats)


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


def test_empty_db(db_conn):
    """With zero companies the cycle returns zeros."""
    stats = run_scrape(db_conn, mode="fast")
    for key in ("companies", "found", "new", "updated", "errors", "skipped",
                "relevant", "unread", "closed", "bad_postings"):
        assert stats[key] == 0, key
    assert stats["cycle"] == 1


def test_broker_integration(db_conn):
    broker = _Broker()
    run_scrape(db_conn, mode="fast", status_broker=broker)
    assert broker.starts == [("fast", 0)]
    assert len(broker.finished) == 1
    assert "cycle" in broker.finished[0]


def test_broker_prearmed(db_conn):
    """A broker armed by the caller is not started again."""
    broker = _Broker(running=True)
    run_scrape(db_conn, mode="fast", status_broker=broker)
    assert broker.starts == []
    assert len(broker.finished) == 1


def test_scrape_delay_env(monkeypatch, sweep):
    """SCRAPE_DELAY is read per call and slept between companies only."""
    run, _conn = sweep
    slept = []
    monkeypatch.setattr(scrape_orchestrator.time, "sleep", slept.append)
    monkeypatch.setenv("SCRAPE_DELAY", "2.5")
    run({"A": FetchResult([]), "B": FetchResult([]), "C": FetchResult([])})
    assert slept == [2.5, 2.5]
    monkeypatch.delenv("SCRAPE_DELAY")
    assert config.scrape_delay() == 1.0


def test_run_scrape_stores_every_posting(sweep):
    run, conn = sweep
    jobs = [_raw_job("Acme", n, title) for n, title in enumerate(
        ["Product Designer", "Member of Technical Staff", "Senior Data Engineer"])]

    stats = run({"Acme": FetchResult(jobs)})

    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
    assert (stats["found"], stats["new"], stats["relevant"]) == (3, 3, 3)
    day = _day(conn, "Acme")
    assert (day["fetch_status"], day["postings_seen"], day["new_count"],
            day["active_count"], day["ats"]) == ("ok", 3, 3, 3, "greenhouse")
    assert not conn.in_transaction


def test_the_first_sweep_detects_sponsorship_again_on_every_stored_row(sweep):
    """Also on the rows of a board that cannot be read this time."""
    run, conn = sweep
    upsert_job(conn, {**_raw_job("Down", 1), "sponsorship": 1,
                      "description": "This role does not offer visa sponsorship."})
    conn.commit()

    run({"Down": ScrapeError("boom", status=500)})

    row = conn.execute("SELECT sponsorship FROM jobs").fetchone()
    assert row[0] == -1


def test_failed_fetch_does_not_close_postings(sweep):
    run, conn = sweep
    _seed(conn, "DownCo", [1, 2], hours_old=200, missing=1)

    for _ in range(2):
        stats = run({"DownCo": ScrapeError("HTTP 404", status=404)})

    assert stats["errors"] == 1
    assert stats["failed_companies"] == ["DownCo"]
    assert _state(conn, "DownCo") == {"fake-DownCo-1": (1, 1), "fake-DownCo-2": (1, 1)}
    day = _day(conn, "DownCo")
    assert day["fetch_status"] == "error"
    assert "HTTP 404" in day["error"]


def test_failed_fetch_is_retried_but_a_404_is_not(sweep):
    run, _conn = sweep
    run({"DownCo": ScrapeError("HTTP 503", status=503),
         "GoneCo": ScrapeError("HTTP 404", status=404)})
    assert run.module.calls.count("DownCo") == 3
    assert run.module.calls.count("GoneCo") == 1


def test_unexpected_scraper_exception_is_an_error_not_an_empty_board(sweep):
    run, conn = sweep
    _seed(conn, "BuggyCo", [1], missing=1)

    stats = run({"BuggyCo": RuntimeError("parser blew up"),
                 "GoodCo": FetchResult([_raw_job("GoodCo", 1)])})

    assert stats["errors"] == 1
    assert stats["new"] == 1
    assert _state(conn, "BuggyCo") == {"fake-BuggyCo-1": (1, 1)}
    assert _day(conn, "BuggyCo")["fetch_status"] == "error"


def test_db_error_during_ingest_does_not_close_company(monkeypatch, sweep):
    run, conn = sweep
    _seed(conn, "Acme", [1, 2], missing=1)
    real = scrape_orchestrator.ingest.ingest_posting

    def locked(c, raw, company):
        if raw["external_id"] == "fake-Acme-4":
            raise sqlite3.OperationalError("database is locked")
        return real(c, raw, company)

    monkeypatch.setattr(scrape_orchestrator.ingest, "ingest_posting", locked)
    outcomes = {
        "Acme": FetchResult([_raw_job("Acme", 3), _raw_job("Acme", 4)]),
        "Other": FetchResult([_raw_job("Other", 1)]),
    }

    for _ in range(2):
        stats = run(outcomes)

    # The posting ingested before the error was rolled back with the rest.
    assert _state(conn, "Acme") == {"fake-Acme-1": (1, 1), "fake-Acme-2": (1, 1)}
    assert stats["failed_companies"] == ["Acme"]
    assert stats["errors"] == 1
    assert stats["closed"] == 0
    assert _day(conn, "Acme")["fetch_status"] == "error"
    assert _day(conn, "Other")["fetch_status"] == "ok"


def test_failure_that_cannot_be_recorded_does_not_abort_the_run(monkeypatch, sweep):
    run, conn = sweep
    real = scrape_orchestrator.ingest.record_company_day

    def flaky(c, company, *args, **kwargs):
        if company == "DownCo":
            raise sqlite3.OperationalError("disk I/O error")
        return real(c, company, *args, **kwargs)

    monkeypatch.setattr(scrape_orchestrator.ingest, "record_company_day", flaky)

    stats = run({"DownCo": ScrapeError("HTTP 404", status=404),
                 "GoodCo": FetchResult([_raw_job("GoodCo", 1)])})

    assert stats["failed_companies"] == ["DownCo"]
    assert _day(conn, "GoodCo")["fetch_status"] == "ok"


def test_partial_fetch_does_not_close_postings(sweep):
    run, conn = sweep
    _seed(conn, "BigCo", [1, 2, 3], hours_old=200, missing=1)

    for _ in range(2):
        stats = run({"BigCo": FetchResult([_raw_job("BigCo", 9)], complete=False,
                                          total_reported=4)})

    state = _state(conn, "BigCo")
    assert state["fake-BigCo-9"] == (1, 0)
    assert [state[f"fake-BigCo-{n}"] for n in (1, 2, 3)] == [(1, 1)] * 3
    assert stats["partial_companies"] == ["BigCo"]
    assert (stats["errors"], stats["unread"]) == (0, 1)
    assert _day(conn, "BigCo")["fetch_status"] == "partial"


def test_two_successful_misses_close_posting(sweep):
    run, conn = sweep
    both = [_raw_job("Acme", 1), _raw_job("Acme", 2)]
    run({"Acme": FetchResult(both)})

    assert run({"Acme": FetchResult(both[:1])})["closed"] == 0
    run({"Acme": FetchResult(both)})
    assert _state(conn, "Acme")["fake-Acme-2"] == (1, 0)

    run({"Acme": FetchResult(both[:1])})
    stats = run({"Acme": FetchResult(both[:1])})

    assert stats["closed"] == 1
    assert _state(conn, "Acme")["fake-Acme-2"] == (0, 2)
    closed_at = conn.execute(
        "SELECT closed_at FROM jobs WHERE external_id = 'fake-Acme-2'").fetchone()[0]
    assert closed_at
    assert _day(conn, "Acme")["closed_count"] == 1
    assert _day(conn, "Acme")["active_count"] == 1


def test_bad_posting_does_not_abort_company_and_counts_as_seen(sweep):
    run, conn = sweep
    _seed(conn, "Acme", [1], missing=1)
    bad = _raw_job("Acme", 1) | {"title": ""}

    stats = run({"Acme": FetchResult([bad, _raw_job("Acme", 2)])})

    assert stats["bad_postings"] == 1
    assert stats["skipped"] == 1
    assert stats["errors"] == 0
    assert _state(conn, "Acme") == {"fake-Acme-1": (1, 0), "fake-Acme-2": (1, 0)}
    assert _day(conn, "Acme")["fetch_status"] == "ok"


def test_no_global_stale_sweep(sweep):
    run, conn = sweep
    _seed(conn, "Elsewhere", [1], hours_old=240)

    run({"Acme": FetchResult([_raw_job("Acme", 1)])})

    assert _state(conn, "Elsewhere") == {"fake-Elsewhere-1": (1, 0)}


def test_cycle_counter_persisted_in_meta(db_conn):
    assert run_scrape(db_conn)["cycle"] == 1
    assert run_scrape(db_conn)["cycle"] == 2
    assert meta_get(db_conn, "cycle_counter") == "2"


def test_mode_all_selects_every_enabled_company(sweep):
    run, _conn = sweep
    tiers = {"T0": 0, "T1": 1, "T2": 2, "T3": 3}
    outcomes = {name: FetchResult([]) for name in tiers}

    run(outcomes, tiers=tiers, mode="fast")
    assert run.module.calls == ["T0", "T1"]

    run.module.calls.clear()
    run(outcomes, tiers=tiers, mode="all")
    assert run.module.calls == ["T0", "T1", "T2", "T3"]


def test_smartrecruiters_disabled_by_default(monkeypatch, db_conn):
    assert "smartrecruiters" not in config.ENABLED_ATS
    assert set(config.ENABLED_ATS) == {"greenhouse", "lever", "ashby", "workday", "bamboohr",
                                       "careers_page", "eightfold"}
    module = _FakeModule()
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES",
                        [{"name": "SR", "ats": "smartrecruiters", "slug": "sr", "tier": 1}])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"smartrecruiters": module})

    stats = run_scrape(db_conn, mode="all")

    assert module.calls == []
    assert (stats["companies"], stats["errors"]) == (0, 0)


def test_scrape_only_filters_companies(monkeypatch, sweep):
    run, _conn = sweep
    monkeypatch.setenv("SCRAPE_ONLY", "B, Jane Street")
    browser = _browser(monkeypatch, {"Jane Street": FetchResult([], complete=False),
                                     "Two Sigma": FetchResult([], complete=False)})

    stats = run({"A": FetchResult([]), "B": FetchResult([])}, mode="all")

    assert run.module.calls == ["B"]
    assert browser.calls == ["Jane Street"]
    assert stats["companies"] == 2


def test_playwright_skipped_without_scrape_browser(monkeypatch, db_conn):
    browser = _browser(monkeypatch, {"Jane Street": FetchResult([])})
    for value in (None, "0"):
        if value is None:
            monkeypatch.delenv("SCRAPE_BROWSER")
        else:
            monkeypatch.setenv("SCRAPE_BROWSER", value)
        run_scrape(db_conn)
    assert browser.calls == []


def test_playwright_target_success_closes_missing_postings(monkeypatch, db_conn):
    two = [_pw_job("Two Sigma", 1), _pw_job("Two Sigma", 2)]
    browser = _browser(monkeypatch, {"Two Sigma": FetchResult(two)})
    run_scrape(db_conn)
    rows = db_conn.execute("SELECT tier, ats FROM jobs").fetchall()
    assert [tuple(r) for r in rows] == [("platinum", "playwright")] * 2

    browser.outcomes["Two Sigma"] = FetchResult(two[:1])
    run_scrape(db_conn)
    stats = run_scrape(db_conn)

    assert stats["closed"] == 1
    assert _state(db_conn, "Two Sigma") == {
        "pw-Two Sigma-1": (1, 0), "pw-Two Sigma-2": (0, 2)}
    assert _day(db_conn, "Two Sigma")["ats"] == "playwright"
    assert "playwright" in stats["elapsed_by_ats"]


def test_playwright_zero_result_target_is_partial(monkeypatch, db_conn):
    _seed(db_conn, "Jane Street", [1], missing=1)
    _browser(monkeypatch, {"Jane Street": FetchResult([], complete=False)})

    stats = run_scrape(db_conn)

    assert stats["partial_companies"] == ["Jane Street"]
    assert _state(db_conn, "Jane Street") == {"fake-Jane Street-1": (1, 1)}
    assert _day(db_conn, "Jane Street")["fetch_status"] == "partial"


def test_playwright_page_failure_does_not_close_its_jobs(monkeypatch, db_conn):
    _seed(db_conn, "Jane Street", [1], missing=1)
    _browser(monkeypatch, {"Jane Street": ScrapeError("timeout", status=404)})

    stats = run_scrape(db_conn)

    assert stats["failed_companies"] == ["Jane Street"]
    assert _state(db_conn, "Jane Street") == {"fake-Jane Street-1": (1, 1)}


@pytest.mark.parametrize("error", [
    ImportError("No module named playwright"),
    pw.BrowserUnavailable("no chromium", company="Jane Street", ats="playwright"),
])
def test_playwright_that_cannot_run_is_not_an_error(monkeypatch, db_conn, error):
    """No package or no browser says nothing about any board: the stage stops."""
    _seed(db_conn, "Jane Street", [1], missing=1)
    browser = _browser(monkeypatch, {"Jane Street": error, "Two Sigma": error})

    stats = run_scrape(db_conn)

    assert (stats["errors"], stats["companies"]) == (0, 0)
    assert set(browser.calls) == {"Jane Street"}
    assert _state(db_conn, "Jane Street") == {"fake-Jane Street-1": (1, 1)}
    assert _day(db_conn, "Jane Street") is None


def test_stats_include_elapsed_by_ats_and_company_lists(monkeypatch, sweep):
    run, _conn = sweep
    broker = _Broker()
    _browser(monkeypatch, {"Jane Street": FetchResult([], complete=False)})

    stats = run({"DownCo": ScrapeError("HTTP 404", status=404),
                 "PartialCo": FetchResult([_raw_job("PartialCo", 1)], complete=False),
                 "FineCo": FetchResult([_raw_job("FineCo", 1)])},
                status_broker=broker)

    assert stats["failed_companies"] == ["DownCo"]
    assert stats["partial_companies"] == ["PartialCo", "Jane Street"]
    assert set(stats["elapsed_by_ats"]) == {"greenhouse", "playwright"}
    for seconds in stats["elapsed_by_ats"].values():
        assert seconds == round(seconds, 1) and seconds >= 0
    assert stats["unread"] == 3
    assert stats["companies"] == 4
    assert broker.starts == [("fast", 4)]
    assert dict(broker.ticks) == {"DownCo": 1, "PartialCo": 0, "FineCo": 0, "Jane Street": 0}


def _seed_ats(conn, company, ats, hours_old):
    job = _raw_job(company, 1) | {"ats": ats}
    upsert_job(conn, job)
    conn.execute("UPDATE jobs SET last_seen_at = ? WHERE external_id = ?",
                 (_hours_ago(hours_old), job["external_id"]))
    conn.commit()


def test_postings_of_a_switched_off_board_type_close_by_age(monkeypatch, sweep):
    run, conn = sweep
    _seed_ats(conn, "Visa", "smartrecruiters", 97)
    _seed_ats(conn, "Bosch", "smartrecruiters", 95)
    _seed_ats(conn, "Rotated", "greenhouse", 240)

    stats = run({"Acme": FetchResult([])})

    assert stats["closed"] == 1
    assert _state(conn, "Visa") == {"fake-Visa-1": (0, 0)}
    assert conn.execute(
        "SELECT closed_at FROM jobs WHERE company = 'Visa'").fetchone()[0]
    assert _state(conn, "Bosch") == {"fake-Bosch-1": (1, 0)}
    assert _state(conn, "Rotated") == {"fake-Rotated-1": (1, 0)}

    monkeypatch.setattr(config, "ENABLED_ATS", ("greenhouse", "smartrecruiters"))
    _seed_ats(conn, "KPMG", "smartrecruiters", 240)
    assert run({"Acme": FetchResult([])})["closed"] == 0
    assert _state(conn, "KPMG") == {"fake-KPMG-1": (1, 0)}


def _outside_write(conn):
    """Another writer that does not wait: fails while the scrape holds the lock."""
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    other = sqlite3.connect(path, timeout=0)
    try:
        other.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('probe', '1')")
        other.commit()
    finally:
        other.close()


def test_other_writers_get_in_while_a_large_board_is_stored(monkeypatch, sweep):
    run, conn = sweep
    monkeypatch.setattr(scrape_orchestrator, "MAX_WRITE_SECONDS", 0)
    written = []

    def pause(seconds):
        if seconds == scrape_orchestrator.WRITER_PAUSE_SECONDS:
            _outside_write(conn)
            written.append(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])

    monkeypatch.setattr(scrape_orchestrator.time, "sleep", pause)

    stats = run({"Big": FetchResult([_raw_job("Big", n) for n in range(3)])})

    assert written == [1, 2]
    assert (stats["new"], stats["relevant"], stats["errors"]) == (3, 3, 0)
    assert _day(conn, "Big")["new_count"] == 3


def test_db_error_after_a_committed_batch_keeps_its_counts(monkeypatch, sweep):
    run, conn = sweep
    monkeypatch.setattr(scrape_orchestrator, "MAX_WRITE_SECONDS", 0)
    _seed(conn, "Acme", [1], missing=1)
    real = scrape_orchestrator.ingest.ingest_posting

    def locked(c, raw, company):
        if raw["external_id"] == "fake-Acme-4":
            raise sqlite3.OperationalError("database is locked")
        return real(c, raw, company)

    monkeypatch.setattr(scrape_orchestrator.ingest, "ingest_posting", locked)

    stats = run({"Acme": FetchResult([_raw_job("Acme", 3), _raw_job("Acme", 4)])},
                status_broker=_Broker())

    assert _state(conn, "Acme") == {"fake-Acme-1": (1, 1), "fake-Acme-3": (1, 0)}
    assert (stats["new"], stats["visible_new"], stats["closed"]) == (1, 1, 0)
    day = _day(conn, "Acme")
    assert (day["fetch_status"], day["new_count"]) == ("error", 1)


# ---------------------------------------------------------------------------
# mark_stale_jobs can be limited to companies that were really fetched
# ---------------------------------------------------------------------------
def test_mark_stale_jobs_default_closes_every_old_job(db_conn):
    _seed(db_conn, "A", [1], hours_old=200)
    _seed(db_conn, "B", [1], hours_old=200)
    _seed(db_conn, "C", [1], hours_old=1)

    closed = mark_stale_jobs(db_conn, hours=96)
    db_conn.commit()

    assert closed == 2
    assert _state(db_conn, "A") == {"fake-A-1": (0, 0)}
    assert _state(db_conn, "B") == {"fake-B-1": (0, 0)}
    assert _state(db_conn, "C") == {"fake-C-1": (1, 0)}


def test_mark_stale_jobs_only_touches_the_given_companies(db_conn):
    _seed(db_conn, "Fetched", [1], hours_old=200)
    _seed(db_conn, "Failed", [1], hours_old=200)

    closed = mark_stale_jobs(db_conn, hours=96, companies={"Fetched"})
    db_conn.commit()

    assert closed == 1
    assert _state(db_conn, "Fetched") == {"fake-Fetched-1": (0, 0)}
    assert _state(db_conn, "Failed") == {"fake-Failed-1": (1, 0)}


def test_mark_stale_jobs_with_no_companies_closes_nothing(db_conn):
    _seed(db_conn, "Failed", [1], hours_old=200)

    assert mark_stale_jobs(db_conn, hours=96, companies=set()) == 0
    assert _state(db_conn, "Failed") == {"fake-Failed-1": (1, 0)}


def test_mark_stale_jobs_handles_more_companies_than_sqlite_variables(db_conn):
    _seed(db_conn, "Needle", [1], hours_old=200)
    many = {f"Company {i}" for i in range(2500)} | {"Needle"}

    assert mark_stale_jobs(db_conn, hours=96, companies=many) == 1


def test_company_with_two_boards_closes_only_when_both_are_read(monkeypatch, db_conn):
    """One name can have two boards. Neither board alone says what is gone."""
    _seed(db_conn, "SplitCo", [1, 2, 3], missing=1)

    class ByBoard:
        broken = True

        def fetch(self, company):
            if company["slug"] == "second" and self.broken:
                raise ScrapeError("HTTP 404", status=404)
            n = 1 if company["slug"] == "first" else 2
            return FetchResult([_raw_job("SplitCo", n)])

    board = ByBoard()
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [
        {"name": "SplitCo", "ats": "greenhouse", "slug": slug, "tier": 1}
        for slug in ("first", "second")])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"greenhouse": board})

    run_scrape(db_conn)
    assert _state(db_conn, "SplitCo")["fake-SplitCo-3"] == (1, 1)

    board.broken = False
    stats = run_scrape(db_conn)
    assert stats["closed"] == 1
    assert _state(db_conn, "SplitCo") == {
        "fake-SplitCo-1": (1, 0), "fake-SplitCo-2": (1, 0), "fake-SplitCo-3": (0, 2)}


def test_api_board_success_does_not_cover_a_failed_playwright_page(monkeypatch, sweep):
    run, conn = sweep
    _seed(conn, "Dual Co", [1, 2], missing=1)
    _browser(monkeypatch, {"Dual Co": ScrapeError("page", status=404)})

    stats = run({"Dual Co": FetchResult([_raw_job("Dual Co", 1)])})

    assert stats["errors"] == 1
    assert _state(conn, "Dual Co") == {"fake-Dual Co-1": (1, 0), "fake-Dual Co-2": (1, 1)}


@pytest.mark.parametrize("second_body, status", [
    ({"error": "temporarily unavailable"}, "error"),
    ({"jobs": [{"id": 1, "title": "Kept"},
               {"id": 2, "title": "Unreadable", "departments": [None]}]}, "partial"),
])
def test_bad_greenhouse_body_never_closes(monkeypatch, db_conn, second_body, status):
    bodies = [{"jobs": [{"id": 1, "title": "Kept"}, {"id": 2, "title": "Unreadable"}]},
              second_body, second_body]

    class Response:
        status_code = 200
        headers: dict = {}

        def json(self):
            return bodies.pop(0)

    monkeypatch.setattr(scraper_utils.requests, "request",
                        lambda method, url, **kwargs: Response())
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [
        {"name": "Acme", "ats": "greenhouse", "slug": "acme", "tier": 1}])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"greenhouse": greenhouse})

    for _ in range(3):
        run_scrape(db_conn)

    assert _state(db_conn, "Acme") == {"gh-acme-1": (1, 0), "gh-acme-2": (1, 0)}
    row = db_conn.execute("SELECT fetch_status FROM company_daily").fetchone()
    assert row[0] == status


def test_scheduled_workflow_turns_the_browser_stage_on():
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/scrape-and-deploy.yml"
    text = workflow.read_text(encoding="utf-8")
    step = text.split("Scrape all boards", 1)[1].split("- name:", 1)[0]
    assert "SCRAPE_BROWSER: '1'" in step


@pytest.mark.parametrize("partial, alerted", [(2, True), (1, False)])
def test_partly_read_boards_raise_the_error_rate_alert(monkeypatch, sweep, partial, alerted):
    """A partial read is not a failed fetch, but the company was not read."""
    from alerts import notifier

    run, _conn = sweep
    sent = []
    monkeypatch.setattr(notifier, "_send_discord_message", sent.append)

    stats = run({f"Co{i}": FetchResult([], complete=i >= partial) for i in range(10)})

    assert (stats["errors"], stats["unread"]) == (0, partial)
    assert bool(sent) is alerted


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
    ("Fivetran", "dbt Labs"),  # joined: one board, read once
    ("Prefect", "Dagster"),
    ("Salesforce", "Salesforce"),
    ("Snowflake", "Snowflake"),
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


def _read_company(monkeypatch, conn, company):
    """The pass that reads `company`: the normal cycle, or for a private company
    (core/private.py) the private read, switched on."""
    if company.get("private"):
        monkeypatch.setenv("COLLECT_PRIVATE", "1")
        return scrape_orchestrator.run_private_scrape(conn)
    return run_scrape(conn, mode="all")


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
    scraper = _FakeModule()
    scraper.outcomes = {name: outcome}
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS",
                        {"greenhouse": scraper, "ashby": scraper, "workday": scraper})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    return _read_company(monkeypatch, conn, company)


def _is_active(conn, ext_id):
    return conn.execute("SELECT is_active FROM jobs WHERE external_id = ?",
                        (ext_id,)).fetchone()[0]


def _application_status(conn, ext_id):
    row = conn.execute("SELECT status FROM applications WHERE external_id = ?",
                       (ext_id,)).fetchone()
    return row[0] if row else None


@pytest.mark.parametrize("name,stored_name", _MOVED)
def test_old_browser_rows_close_after_two_complete_api_reads(
        monkeypatch, db_conn, name, stored_name):
    conn = db_conn
    old = _seed_browser_row(conn, stored_name, hours_old=1)
    board = FetchResult([_raw_job(name, 1)], complete=True)

    active = []
    for _ in range(3):
        _run_configured_company(monkeypatch, conn, name, board)
        active.append(_is_active(conn, old))

    assert active == [1, 0, 0]
    assert _is_active(conn, f"fake-{name}-1") == 1
    assert _application_status(conn, old) == "applied"


@pytest.mark.parametrize("name,stored_name", _MOVED)
def test_old_browser_rows_unseen_for_days_still_need_two_complete_reads(
        monkeypatch, db_conn, name, stored_name):
    conn = db_conn
    old = _seed_browser_row(conn, stored_name, hours_old=200)

    board = FetchResult([_raw_job(name, 1)], complete=True)

    _run_configured_company(monkeypatch, conn, name, board)
    assert _is_active(conn, old) == 1
    stats = _run_configured_company(monkeypatch, conn, name, board)

    assert stats["closed"] == 1
    assert _is_active(conn, old) == 0
    assert _application_status(conn, old) == "applied"


@pytest.mark.parametrize("outcome", [
    ScrapeError("HTTP 500", status=500),
    FetchResult([], complete=False),
], ids=["failed", "partial"])
@pytest.mark.parametrize("name,stored_name", _MOVED)
def test_old_browser_rows_stay_while_the_api_board_cannot_be_read(
        monkeypatch, db_conn, name, stored_name, outcome):
    conn = db_conn
    old = _seed_browser_row(conn, stored_name, hours_old=200)

    for _ in range(3):
        _run_configured_company(monkeypatch, conn, name, outcome)

    assert _is_active(conn, old) == 1


# ---------------------------------------------------------------------------
# Salesforce's Workday board, read by the real scraper
# ---------------------------------------------------------------------------

SALESFORCE_SEARCH = ("https://salesforce.wd12.myworkdayjobs.com"
                     "/wday/cxs/salesforce/External_Career_Site/jobs")


def _read_salesforce(monkeypatch, conn, answer):
    """One cycle over the configured Salesforce entry with the real Workday
    scraper. `answer` maps an offset to (status, body). Returns the requests."""
    from config.companies import COMPANIES
    from scrapers import workday

    company = next(c for c in COMPANIES if c["name"] == "Salesforce")
    asked = []

    def request(method, url, **kwargs):
        asked.append((method, url))
        status, body = answer(kwargs["json"]["offset"])
        return SimpleNamespace(status_code=status, headers={}, json=lambda: body)

    monkeypatch.setattr(scraper_utils.requests, "request", request)
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [company])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"workday": workday})
    _read_company(monkeypatch, conn, company)
    return asked


def _workday_page(numbers, total):
    return {"total": total, "jobPostings": [
        {"title": f"Senior Data Engineer {n}", "locationsText": "Remote",
         "externalPath": f"/job/Remote/Data-Engineer_R{n}", "postedOn": "Posted Today"}
        for n in numbers]}


@pytest.mark.parametrize("status, attempts", [(401, 1), (403, 1), (429, 3)])
def test_a_refused_salesforce_read_is_recorded_and_closes_nothing(
        monkeypatch, db_conn, status, attempts):
    """A refusal is asked again only as the retry rule allows (429), always at
    the same address, and the company counts as not read."""
    old = _seed_browser_row(db_conn, "Salesforce", hours_old=200)

    for _ in range(2):
        asked = _read_salesforce(monkeypatch, db_conn, lambda offset: (status, {}))
        assert asked == [("POST", SALESFORCE_SEARCH)] * attempts

    assert _is_active(db_conn, old) == 1
    assert _day(db_conn, "Salesforce")["fetch_status"] == "error"


def test_a_salesforce_read_that_stops_short_closes_nothing(monkeypatch, db_conn):
    old = _seed_browser_row(db_conn, "Salesforce", hours_old=200)
    pages = {0: _workday_page(range(20), 40), 20: _workday_page([], 0)}

    for _ in range(3):
        _read_salesforce(monkeypatch, db_conn, lambda offset: (200, pages[offset]))

    assert _is_active(db_conn, old) == 1
    assert _day(db_conn, "Salesforce")["fetch_status"] == "partial"


def test_salesforce_postings_are_stored_under_the_public_board_address(monkeypatch, db_conn):
    pages = {0: _workday_page(range(20), 21), 20: _workday_page([20], 0)}

    _read_salesforce(monkeypatch, db_conn, lambda offset: (200, pages[offset]))

    rows = db_conn.execute("SELECT url FROM jobs WHERE company = 'Salesforce'").fetchall()
    assert len(rows) == 21
    assert all(row["url"].startswith(
        "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site/job/")
        for row in rows)
    assert _day(db_conn, "Salesforce")["fetch_status"] == "ok"


@pytest.mark.parametrize("named, read", [
    ("dbt Labs", ["Fivetran"]),
    ("Dagster", ["Prefect"]),
    ("Fivetran,dbt Labs", ["Fivetran"]),
])
def test_a_former_name_asks_for_the_company_that_has_the_postings_now(
        monkeypatch, db_conn, named, read):
    from config.companies import COMPANIES

    module = _FakeModule()
    module.outcomes = {c["name"]: FetchResult([]) for c in COMPANIES}
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", COMPANIES)
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS",
                        {ats: module for ats in config.ENABLED_ATS})
    monkeypatch.setenv("SCRAPE_ONLY", named)

    run_scrape(db_conn, mode="all")

    assert module.calls == read


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_snowflake_read_asks_once_and_closes_nothing(monkeypatch, db_conn, status):
    from config.companies import COMPANIES
    from scrapers import ashby

    company = next(c for c in COMPANIES if c["name"] == "Snowflake")
    old = _seed_browser_row(db_conn, "Snowflake", hours_old=200)
    asked = []

    def request(method, url, **kwargs):
        asked.append((method, url))
        return SimpleNamespace(status_code=status, headers={})

    monkeypatch.setattr(scraper_utils.requests, "request", request)
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [company])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"ashby": ashby})

    _read_company(monkeypatch, db_conn, company)

    assert asked == [("GET", "https://api.ashbyhq.com/posting-api/job-board/snowflake")]
    assert _is_active(db_conn, old) == 1
    assert _day(db_conn, "Snowflake")["fetch_status"] == "error"
