"""
Canonical scrape orchestrator.

Single source of truth for one scrape cycle, shared by:
  - backend/main.py        CLI and scheduled workflow (status_broker=None)
  - backend/server.py      Flask background thread (status_broker=broker)

Every posting a board returns is stored (core/ingest.py) and scored as it
arrives. Users see a subset, chosen when the data is read (core/visibility.py).
Derived data (search.derive) is the caller's step. Live progress is reported through the
optional status broker (start/tick/finish).

A failed fetch is not an empty board. Postings close only for a company whose
board was fetched successfully and in full. A fetch that raised, or a database
error while storing, records an error for the company; a partial fetch stores
what it saw. Neither closes anything.

Connection lifecycle: the caller owns `conn` (open + close). SQLite
connections are not thread-safe, so server.py creates the connection
*inside* the background thread that calls this function.
"""

import logging
import time
from collections import Counter

from config.companies import COMPANIES, get_batch, TOTAL_COMPANIES
from core import config, ingest, visibility
from core.relevance import RelevanceEngine
from storage.db import finish_run, list_resume_versions, meta_get, meta_set, start_run
from scrapers.utils import ScrapeError, fetch_with_retry

log = logging.getLogger(__name__)


# --- Scraper registry ------------------------------------------------------
SCRAPERS: dict = {}


def _load_scrapers() -> None:
    global SCRAPERS
    if SCRAPERS:
        return
    from scrapers import greenhouse, lever, ashby, smartrecruiters, bamboohr
    SCRAPERS = {
        "greenhouse":      greenhouse,
        "lever":           lever,
        "ashby":           ashby,
        "smartrecruiters": smartrecruiters,
        "bamboohr":        bamboohr,
    }
    try:
        from scrapers import workday
        SCRAPERS["workday"] = workday
        log.info("Workday scraper loaded")
    except ImportError:
        log.warning("Workday scraper not found - skipping Workday companies")


# --- Helpers ---------------------------------------------------------------
def _next_cycle(conn) -> int:
    """Increment the cycle counter kept in the database and return it."""
    cycle = int(meta_get(conn, "cycle_counter", "0")) + 1
    meta_set(conn, "cycle_counter", str(cycle))
    conn.commit()
    return cycle


def _select_companies(mode: str, cycle: int) -> list[dict]:
    if mode == "all":
        companies = COMPANIES
    elif mode == "fast":
        companies = [c for c in COMPANIES if c.get("tier", 3) in (0, 1)]
    else:
        companies = get_batch(cycle)
    only = set(config.scrape_only())
    # Browser-only entries are read from PLAYWRIGHT_TARGETS, not from this list.
    return [c for c in companies
            if c.get("ats") in config.ENABLED_ATS and c.get("ats") != "playwright"
            and (not only or c["name"] in only)]


def _browser_targets() -> list[dict]:
    if not config.scrape_browser_enabled():
        return []
    from scrapers import playwright_scraper
    only = set(config.scrape_only())
    return [t for t in playwright_scraper.PLAYWRIGHT_TARGETS
            if not only or t["name"] in only]


def _load_resume_text(conn) -> str | None:
    """The newest resume's text for the scorer, or None to score on keywords only."""
    try:
        versions = list_resume_versions(conn)
        return (versions[0].get("resume_text") or None) if versions else None
    except Exception as e:
        log.debug("Resume load skipped: %s", e)
        return None


def _as_shown(stats: dict) -> dict:
    """The run stats as users see them: counts cover visible postings only."""
    return {**stats,
            "new": stats["visible_new"],
            "updated": stats["visible_updated"],
            "relevant": stats["visible"],
            "skipped": stats["found"] - stats["visible"]}


def _alert(job: dict) -> None:
    """Send the dream-job alert; a failure must not stop the scrape."""
    try:
        from alerts.notifier import notify_dream_job
        notify_dream_job(job)
    except Exception as e:
        log.debug("Alert check failed: %s", e)


class _NoBrowser(Exception):
    """The browser stage cannot run here; this says nothing about any board."""


class _Run:
    """The state of one cycle: the running stats and how to record a company."""

    def __init__(self, conn, stats: dict, broker, names: list[str], engine):
        self.conn = conn
        self.engine = engine
        self.stats = stats
        self.broker = broker
        # Sources still to come per company name. A name with two boards closes
        # postings only after both were read in full.
        self.pending = Counter(names)
        self.seen: dict[str, set[str]] = {}
        self.unread_sources: set[str] = set()
        self.elapsed: dict[str, float] = {}
        self.started = 0

    def pause(self) -> None:
        """Wait between companies, not before the first."""
        if self.started:
            time.sleep(config.scrape_delay())
        self.started += 1

    def company(self, company: dict, fetch) -> None:
        """Fetch one board, store it and record the outcome. `fetch` may raise."""
        name, ats = company["name"], company["ats"]
        self.pending[name] -= 1
        self.stats["companies"] += 1
        began = time.monotonic()
        try:
            self._read(company, fetch)
        except _NoBrowser:
            self.stats["companies"] -= 1
            raise
        except ScrapeError as err:
            self._failed(name, ats, err)
        except Exception as err:  # sqlite3.Error, or a fault in the scraper
            log.error("FAIL %s - %s", name, err)
            self.conn.rollback()
            self._failed(name, ats, err)
        finally:
            self.elapsed[ats] = self.elapsed.get(ats, 0.0) + time.monotonic() - began

    def _read(self, company: dict, fetch) -> None:
        conn, stats = self.conn, self.stats
        name, ats = company["name"], company["ats"]
        result = fetch_with_retry(fetch, name)
        found = len(result.jobs)
        stats["found"] += found
        # Built before any ingest: a posting that fails to ingest was still listed.
        seen_ids = {ingest.external_id_for(raw, company) for raw in result.jobs}

        outcomes, shown = Counter(), Counter()
        alerts = []
        for raw in result.jobs:
            try:
                ext_id = ingest.external_id_for(raw, company)
                was_visible = visibility.visible_posting(conn, ext_id) is not None
                outcome = ingest.ingest_posting(conn, raw, company)
                matched = visibility.score_posting(conn, self.engine, ext_id)
                outcomes[outcome] += 1
                job = visibility.visible_posting(conn, ext_id)
                if job is None:
                    continue
                shown["all"] += 1
                if not was_visible:
                    shown["new"] += 1
                    alerts.append({**job, "matched_skills": matched})
                elif outcome == "updated":
                    shown["updated"] += 1
            except (KeyError, ValueError, TypeError) as err:
                outcomes["bad"] += 1
                log.warning("%s - bad posting skipped: %r", name, err)

        self.seen.setdefault(name, set()).update(seen_ids)
        closed = 0
        if not result.complete:
            status = "partial"
        else:
            status = "ok"
            if not self.pending[name] and name not in self.unread_sources:
                closed = ingest.close_missing(conn, name, self.seen[name])
        ingest.record_company_day(conn, name, ats, status, found, outcomes["new"], closed)
        conn.commit()

        stats["new"] += outcomes["new"]
        stats["updated"] += outcomes["updated"]
        stats["relevant"] += found - outcomes["bad"]
        stats["skipped"] += outcomes["bad"]
        stats["bad_postings"] += outcomes["bad"]
        stats["closed"] += closed
        stats["visible"] += shown["all"]
        stats["visible_new"] += shown["new"]
        stats["visible_updated"] += shown["updated"]
        # Alerts come from the server's runs only, after the postings are saved.
        if self.broker is not None:
            for job in alerts:
                _alert(job)
        if result.complete:
            log.info("OK %s - %d postings, %d closed", name, found, closed)
        else:
            self.unread_sources.add(name)
            stats["partial_companies"].append(name)
            log.warning("PARTIAL %s - read %d of %s postings; none are closed",
                        name, found, result.total_reported or "?")
        if self.broker is not None:
            self.broker.tick(name, found_delta=found, new_delta=shown["new"],
                             error_delta=0)

    def _failed(self, name: str, ats: str, err: Exception) -> None:
        self.unread_sources.add(name)
        self.stats["errors"] += 1
        self.stats["failed_companies"].append(name)
        try:
            ingest.record_company_day(self.conn, name, ats, "error", 0, 0, 0, str(err))
            self.conn.commit()
        except Exception as record_err:
            self.conn.rollback()
            log.error("FAIL %s - could not record the failure: %s", name, record_err)
        if self.broker is not None:
            self.broker.tick(name, error_delta=1)


# --- Orchestrator ----------------------------------------------------------
def run_scrape(conn, *, mode: str = "fast", status_broker=None) -> dict:
    """Execute one scrape cycle against an already-open DB connection.

    Args:
        conn: SQLite connection. Caller owns open/close. SQLite connections
            are not thread-safe, so threaded callers (e.g. server.py's
            /api/scrape) must create the connection inside the worker thread.
        mode: "fast" reads tiers 0 and 1, "full" the tiers due this cycle
            (get_batch), "all" every company.
        status_broker: Optional progress broker (core.scrape_status.broker).
            When provided, start/tick/finish are called to drive
            GET /api/scrape/status. CLI invocations pass None.

    Returns:
        Stats dict: companies, found, new, updated, errors, skipped, relevant,
        unread, closed, bad_postings (counts), failed_companies,
        partial_companies (names), elapsed_by_ats (seconds) and cycle.
        new, updated and relevant cover every stored posting; visible,
        visible_new and visible_updated cover those users see, and are what the
        scrape_runs table and the status broker report.
        ``errors`` counts failed fetches; ``unread`` counts distinct companies
        that failed or were partial.
    """
    _load_scrapers()
    stats = {
        "companies": 0, "found": 0, "new": 0, "updated": 0, "errors": 0,
        "skipped": 0, "relevant": 0, "unread": 0, "closed": 0,
        "bad_postings": 0, "failed_companies": [], "partial_companies": [],
        "visible": 0, "visible_new": 0, "visible_updated": 0,
        "elapsed_by_ats": {},
    }
    try:
        ingest.backfill_clean_descriptions(conn)
        visibility.register(conn)
        engine = RelevanceEngine(resume_text=_load_resume_text(conn))
        run_id = start_run(conn)
        cycle = stats["cycle"] = _next_cycle(conn)
        companies = _select_companies(mode, cycle)
        targets = _browser_targets()

        # The /api/scrape handler may have pre-armed the broker via try_start()
        # so its 202 response can return an already-running snapshot. In that
        # case we must not re-start it (that would reset started_at).
        if status_broker is not None and not status_broker.is_running():
            status_broker.start(mode, len(companies) + len(targets))

        log.info("=== %s cycle %d - %d companies of %d total ===",
                 mode.upper(), cycle, len(companies) + len(targets), TOTAL_COMPANIES)

        run = _Run(conn, stats, status_broker,
                   [c["name"] for c in companies] + [t["name"] for t in targets],
                   engine)

        for company in companies:
            scraper = SCRAPERS.get(company["ats"])
            if scraper is None:
                run.pending[company["name"]] -= 1
                run.unread_sources.add(company["name"])
                stats["errors"] += 1
                stats["failed_companies"].append(company["name"])
                if status_broker is not None:
                    status_broker.tick(company["name"], error_delta=1)
                continue
            run.pause()
            run.company(company, lambda: scraper.fetch(company))

        if targets:
            _run_browser(run, targets)

        ingest.purge_closed(conn, 180)
        ingest.optimize_fts(conn)
        conn.commit()

        stats["unread"] = len(set(stats["failed_companies"] + stats["partial_companies"]))
        stats["elapsed_by_ats"] = {ats: round(s, 1) for ats, s in run.elapsed.items()}
        finish_run(conn, run_id, _as_shown(stats))

        log.info("=== Done - found=%d new=%d (%d shown) updated=%d closed=%d errors=%d ===",
                 stats["found"], stats["new"], stats["visible_new"],
                 stats["updated"], stats["closed"], stats["errors"])

        try:
            from alerts.notifier import alert_high_error_rate
            alert_high_error_rate(stats)
        except Exception as e:
            log.debug("Error-rate alert skipped: %s", e)

        return stats
    finally:
        if status_broker is not None:
            status_broker.finish(_as_shown(stats))


def _run_browser(run: _Run, targets: list[dict]) -> None:
    """Read the browser-only career pages the same way as the API boards.

    A missing package or browser stops the stage without recording anything.
    """
    from scrapers import playwright_scraper

    def fetch(target):
        try:
            return playwright_scraper.fetch_playwright_company(target)
        except (ImportError, playwright_scraper.BrowserUnavailable) as err:
            raise _NoBrowser(str(err)) from err

    for target in targets:
        company = {**target, "ats": "playwright"}
        run.pause()
        try:
            run.company(company, lambda: fetch(target))
        except _NoBrowser as err:
            log.warning("Playwright scrape skipped: %s", err)
            return
