"""
Canonical scrape orchestrator.

Single source of truth for one scrape cycle, shared by:
  - backend/main.py        CLI and scheduled workflow (status_broker=None)
  - backend/server.py      Flask background thread (status_broker=broker)

Every posting a board returns is stored (core/ingest.py) and scored as it
arrives. Users see a subset, chosen when the data is read (core/visibility.py).
Private companies (core/private.py) are no part of a cycle: run_private_scrape()
reads them, where that is switched on.
Derived data (search.derive) is the caller's step. Live progress is reported through the
optional status broker (start/tick/finish).

A failed fetch is not an empty board. Postings close only for a company whose
board was fetched successfully and in full. A fetch that raised, or a database
error while storing, records an error for the company; a partial fetch stores
what it saw. Neither closes anything. The exception is a board type that is
switched off (ENABLED_ATS): it is never read, so its postings close by age.

A large board is committed in several short transactions, so that other writers
(the server's API requests) are not locked out while it is stored.

Connection lifecycle: the caller owns `conn` (open + close). SQLite
connections are not thread-safe, so server.py creates the connection
*inside* the background thread that calls this function.
"""

import logging
import time
from collections import Counter

from config.companies import COMPANIES, get_batch, TOTAL_COMPANIES
from core import config, ingest, private, visibility
from core.relevance import engine_for
from storage.db import finish_run, meta_get, meta_set, start_run
from scrapers.utils import ScrapeError, fetch_with_retry

log = logging.getLogger(__name__)

# Longest one transaction stores postings before it commits. It has to stay well
# under the busy_timeout of storage.db.get_conn.
MAX_WRITE_SECONDS = 0.5
# Pause after such a commit. A waiting writer retries at most 0.1 s apart
# (SQLite's busy handler), so a shorter pause could keep missing it.
WRITER_PAUSE_SECONDS = 0.12
# Board types the scrapers can read; the browser pages are handled apart.
_API_ATS = ("greenhouse", "lever", "ashby", "smartrecruiters", "bamboohr", "workday",
            "careers_page", "eightfold")


# --- Scraper registry ------------------------------------------------------
SCRAPERS: dict = {}


def _load_scrapers() -> None:
    global SCRAPERS
    if SCRAPERS:
        return
    from scrapers import greenhouse, lever, ashby, smartrecruiters, bamboohr, career_pages, eightfold
    SCRAPERS = {
        "careers_page":    career_pages,
        "greenhouse":      greenhouse,
        "lever":           lever,
        "ashby":           ashby,
        "smartrecruiters": smartrecruiters,
        "bamboohr":        bamboohr,
        "eightfold":       eightfold,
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


def _readable(company: dict) -> bool:
    """True for a company the API loop can read now: its board type is switched
    on and SCRAPE_ONLY, when set, names it."""
    only = set(config.scrape_only())
    # Browser-only entries are read from PLAYWRIGHT_TARGETS, not from this list.
    return (company.get("ats") in config.ENABLED_ATS and company.get("ats") != "playwright"
            and (not only or bool(only & {company["name"], *company.get("former_names", ())})))


def _select_companies(mode: str, cycle: int) -> list[dict]:
    if mode == "all":
        companies = COMPANIES
    elif mode == "fast":
        companies = [c for c in COMPANIES if c.get("tier", 3) in (0, 1)]
    else:
        companies = get_batch(cycle)
    # Career pages are web pages, not job-board APIs: the quick sweep, which the
    # API server repeats every few minutes, leaves them to the full one.
    return [c for c in companies
            if _readable(c) and not c.get("private")
            and not (mode == "fast" and c.get("ats") == "careers_page")]


def _browser_targets(*, private_ones: bool = False) -> list[dict]:
    """The browser pages of the private companies, or of all the others."""
    if not config.scrape_browser_enabled():
        return []
    from scrapers import playwright_scraper
    only = set(config.scrape_only())
    return [t for t in playwright_scraper.PLAYWRIGHT_TARGETS
            if (not only or t["name"] in only)
            and private.is_private(t.get("company", t["name"])) is private_ones]


def _as_shown(stats: dict) -> dict:
    """The run stats as users see them: counts cover visible postings only."""
    return {**stats,
            "new": stats["visible_new"],
            "updated": stats["visible_updated"],
            "relevant": stats["visible"],
            "skipped": stats["found"] - stats["visible"]}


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
        # What is committed for the current company: new and newly shown.
        self.committed = Counter()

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
        self.committed = Counter()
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
        found = len(result.jobs) + len(result.listed)
        stats["found"] += found
        # Built before any ingest: a posting that fails to ingest was still listed.
        seen_ids = {ingest.external_id_for(raw, company) for raw in result.jobs}

        self.seen.setdefault(name, set()).update(seen_ids, result.listed)
        self._store(company, result.jobs, result.listed)
        if result.backlog is False:  # after storing, so these count as old
            ingest.record_caught_up(conn, name)

        closed = 0
        if not result.complete:
            status = "partial"
        else:
            status = "ok"
            if not self.pending[name] and name not in self.unread_sources:
                # Rows stored under an earlier name close by the same rule.
                for stored in (name, *company.get("former_names", ())):
                    closed += ingest.close_missing(conn, stored, self.seen[name])
        ingest.record_company_day(conn, name, ats, status, found,
                                  self.committed["new"], closed)
        conn.commit()
        stats["closed"] += closed
        if result.complete:
            log.info("OK %s - %d postings, %d closed", name, found, closed)
        else:
            self.unread_sources.add(name)
            stats["partial_companies"].append(name)
            log.warning("PARTIAL %s - read %d of %s postings; none are closed",
                        name, found, result.total_reported or "?")
        if self.broker is not None:
            self.broker.tick(name, found_delta=found, new_delta=self.committed["shown_new"],
                             error_delta=0)

    def _store(self, company: dict, jobs: list[dict], listed: set[str]) -> None:
        """Store and score a board's postings.

        `listed` holds stored postings the board still lists that were not read
        again: they are marked as seen and scored again with the rest.

        Commits whenever the write lock has been held for MAX_WRITE_SECONDS and
        at the end of the list. A database error leaves the batches committed
        before it stored and counted; the caller rolls back the rest.
        """
        conn = self.conn
        name = company["name"]
        outcomes, shown = Counter(), Counter()
        began = time.monotonic()
        postings = [*jobs, *sorted(listed)]  # a str is the id of a listed one
        for i, posting in enumerate(postings, 1):
            try:
                again = isinstance(posting, str)
                ext_id = posting if again else ingest.external_id_for(posting, company)
                was_visible = visibility.visible_posting(conn, ext_id) is not None
                outcome = (ingest.mark_listed(conn, ext_id) if again
                           else ingest.ingest_posting(conn, posting, company))
                visibility.score_posting(conn, self.engine, ext_id)
                outcomes[outcome] += 1
                job = visibility.visible_posting(conn, ext_id)
                if job is not None:
                    shown["all"] += 1
                    if not was_visible:
                        shown["new"] += 1
                    elif outcome == "updated":
                        shown["updated"] += 1
            except (KeyError, ValueError, TypeError) as err:
                outcomes["bad"] += 1
                log.warning("%s - bad posting skipped: %r", name, err)

            full = time.monotonic() - began >= MAX_WRITE_SECONDS
            if not full and i < len(postings):
                continue
            conn.commit()
            self._count(outcomes, shown)
            outcomes, shown = Counter(), Counter()
            if i < len(postings):
                time.sleep(WRITER_PAUSE_SECONDS)
                began = time.monotonic()

    def _count(self, outcomes: Counter, shown: Counter) -> None:
        """Add one committed batch to the run's stats."""
        stats = self.stats
        self.committed.update(new=outcomes["new"], shown_new=shown["new"])
        stats["new"] += outcomes["new"]
        stats["updated"] += outcomes["updated"]
        stats["relevant"] += (outcomes["new"] + outcomes["updated"]
                              + outcomes["unchanged"])
        stats["skipped"] += outcomes["bad"]
        stats["bad_postings"] += outcomes["bad"]
        stats["visible"] += shown["all"]
        stats["visible_new"] += shown["new"]
        stats["visible_updated"] += shown["updated"]

    def _failed(self, name: str, ats: str, err: Exception) -> None:
        self.unread_sources.add(name)
        self.stats["errors"] += 1
        self.stats["failed_companies"].append(name)
        try:
            ingest.record_company_day(self.conn, name, ats, "error", 0,
                                      self.committed["new"], 0, str(err))
            self.conn.commit()
        except Exception as record_err:
            self.conn.rollback()
            log.error("FAIL %s - could not record the failure: %s", name, record_err)
        if self.broker is not None:
            self.broker.tick(name, new_delta=self.committed["shown_new"],
                             error_delta=1)


def _new_stats() -> dict:
    return {
        "companies": 0, "found": 0, "new": 0, "updated": 0, "errors": 0,
        "skipped": 0, "relevant": 0, "unread": 0, "closed": 0,
        "bad_postings": 0, "failed_companies": [], "partial_companies": [],
        "visible": 0, "visible_new": 0, "visible_updated": 0,
        "elapsed_by_ats": {},
    }


def _sum_up(stats: dict, run: _Run) -> None:
    stats["unread"] = len(set(stats["failed_companies"] + stats["partial_companies"]))
    stats["elapsed_by_ats"] = {ats: round(s, 1) for ats, s in run.elapsed.items()}


def _reader(conn, scraper, company: dict):
    """The call that fetches one company's board."""
    if not getattr(scraper, "SKIPS_STORED_PAGES", False):
        return lambda: scraper.fetch(company)
    return lambda: scraper.fetch(company, stored=ingest.active_ids(conn, company["name"]))


# --- Orchestrator ----------------------------------------------------------
def run_scrape(conn, *, mode: str = "fast", status_broker=None) -> dict:
    """Execute one scrape cycle against an already-open DB connection.

    Args:
        conn: SQLite connection. Caller owns open/close. SQLite connections
            are not thread-safe, so threaded callers (e.g. server.py's
            /api/scrape) must create the connection inside the worker thread.
        mode: "fast" reads tiers 0 and 1 without the career pages, "full" the
            tiers due this cycle (get_batch), "all" every company.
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
    stats = _new_stats()
    try:
        if not private.collect_private():
            private.purge(conn)  # this database may be published
        ingest.backfill_clean_descriptions(conn)
        ingest.backfill_sponsorship(conn)
        visibility.register(conn)
        engine = engine_for(conn)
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

        _read_all(run, companies, targets)

        unread_ats = [a for a in _API_ATS if a not in config.ENABLED_ATS]
        stats["closed"] += ingest.close_unread(conn, unread_ats)
        conn.commit()
        ingest.purge_closed(conn, 180)
        conn.commit()
        ingest.optimize_fts(conn)
        conn.commit()

        _sum_up(stats, run)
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


def run_private_scrape(conn) -> dict:
    """Read the private companies, for the owner only (core/private.py).

    Does nothing unless private.collect_private(). Postings are stored, scored
    and closed by the same rules as in run_scrape. Nothing public counts this
    read: it writes no scrape_runs row, moves no cycle counter and reports to
    no status broker. Returns stats shaped as run_scrape's, without a cycle.
    """
    stats = _new_stats()
    if not private.collect_private():
        return stats
    _load_scrapers()
    visibility.register(conn)
    companies = [c for c in COMPANIES if c.get("private") and _readable(c)]
    targets = _browser_targets(private_ones=True)
    run = _Run(conn, stats, None,
               [c["name"] for c in companies] + [t["name"] for t in targets],
               engine_for(conn))
    _read_all(run, companies, targets)
    _sum_up(stats, run)
    log.info("=== Private read done - companies=%d found=%d new=%d closed=%d unread=%d ===",
             stats["companies"], stats["found"], stats["new"], stats["closed"],
             stats["unread"])
    return stats


def _read_all(run: _Run, companies: list[dict], targets: list[dict]) -> None:
    """Read the API boards and then the browser pages."""
    for company in companies:
        scraper = SCRAPERS.get(company["ats"])
        if scraper is None:
            run.pending[company["name"]] -= 1
            run.unread_sources.add(company["name"])
            run.stats["errors"] += 1
            run.stats["failed_companies"].append(company["name"])
            if run.broker is not None:
                run.broker.tick(company["name"], error_delta=1)
            continue
        run.pause()
        run.company(company, _reader(run.conn, scraper, company))

    if targets:
        _run_browser(run, targets)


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
