"""Eightfold career sites read through their public pcsx search.

The postings are made up. All HTTP is stubbed by replacing the single
``requests.request`` call made inside ``scrapers.utils.http_request``.
"""
import importlib

import pytest
import requests

from config.companies import COMPANIES
from core import config, scrape_orchestrator
from scrapers import playwright_scraper, utils
from scrapers.utils import FetchResult, ScrapeError, fetch_with_retry
from storage.db import upsert_job

HOST = "acme.eightfold.ai"
CO = {"name": "Acme", "ats": "eightfold", "slug": "acme", "host": HOST,
      "domain": "acme.test", "tier": 0}
SEARCH = f"https://{HOST}/api/pcsx/search"
NOT_JSON = object()


def _scraper():
    return importlib.import_module("scrapers.eightfold")


class FakeResponse:
    def __init__(self, payload=None, status=200, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if self._payload is NOT_JSON:
            raise ValueError("not JSON")
        return self._payload


def _position(n, **extra):
    return {"id": 9000 + n, "name": f"Senior Data Engineer {n}",
            "locations": ["Remote"], **extra}


def _page(rows, count):
    return FakeResponse({"status": 200, "data": {"positions": rows, "count": count}})


class Board:
    """A made-up search of ten postings a page.

    ``before(start)`` may change ``rows`` before a page is served. ``fail`` maps
    a start offset to the answers given there first: a FakeResponse, an
    exception, or a list of them used one per request (then the real page).
    """

    def __init__(self, total, fail=None, before=None):
        self.rows = [_position(n) for n in range(total)]
        self.fail = dict(fail or {})
        self.before = before
        self.calls = []

    def __call__(self, method, url, **kwargs):
        start = kwargs["params"]["start"]
        self.calls.append((method, url, kwargs))
        if self.before:
            self.before(self, start)
        answer = self.fail.get(start)
        if isinstance(answer, list):
            answer = answer.pop(0) if answer else None
        if isinstance(answer, BaseException):
            raise answer
        if answer is not None:
            return answer
        return _page(self.rows[start:start + 10], len(self.rows))

    @property
    def starts(self):
        return [kwargs["params"]["start"] for _, _, kwargs in self.calls]


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    monkeypatch.setattr(utils.time, "sleep", lambda s: None)


@pytest.fixture
def serve(monkeypatch):
    def install(board):
        monkeypatch.setattr(utils.requests, "request", board)
        return board

    return install


# -------------------------------------------------------------- what is asked

def test_every_page_of_the_public_search_is_read(serve):
    board = serve(Board(25))
    res = _scraper().fetch(CO)
    assert isinstance(res, FetchResult)
    assert (len(res.jobs), res.complete, res.total_reported) == (25, True, 25)
    assert board.starts == [0, 10, 20]
    for method, url, kwargs in board.calls:
        assert (method, url) == ("GET", SEARCH)
        assert kwargs["params"] == {"domain": "acme.test", "query": "", "sort_by": "timestamp",
                                    "start": kwargs["params"]["start"]}
        assert kwargs["headers"]["User-Agent"] == utils.USER_AGENT
        assert "Cookie" not in kwargs["headers"]
        # A redirect would lead away from the address robots.txt was read for.
        assert kwargs["allow_redirects"] is False


def test_requests_start_at_least_a_second_apart(serve, monkeypatch):
    scraper = _scraper()
    now = [500.0]
    starts = []

    class Clock:
        @staticmethod
        def monotonic():
            return now[0]

        @staticmethod
        def sleep(seconds):
            now[0] += seconds

    monkeypatch.setattr(scraper, "time", Clock)
    monkeypatch.setattr(scraper, "_last_request", float("-inf"))

    def took_a_while(board, start):
        starts.append(now[0])
        now[0] += 0.3

    serve(Board(35, before=took_a_while))
    scraper.fetch(CO)
    scraper.fetch(CO)  # the next board waits its turn too
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(starts) == 8 and min(gaps) >= 1.0 - 1e-9


# ------------------------------------------------------------- what is parsed

def test_a_posting_is_stored_with_its_link_date_and_place(serve):
    row = {"id": 77, "name": "  Senior Data Engineer ", "postedTs": 1767225600,
           "locations": ["United States, Washington, Redmond", "Ireland, Dublin"],
           "department": "Data Platform", "workLocationOption": "onsite"}
    serve(lambda method, url, **kwargs: _page([row], 1))
    (job,) = _scraper().fetch(CO).jobs
    assert job == {
        "external_id": f"eightfold:{HOST}:77",
        "title": "Senior Data Engineer",
        "company": "Acme",
        "location": "United States, Washington, Redmond; Ireland, Dublin",
        "department": "Data Platform",
        "description": "Senior Data Engineer",  # the list carries no description
        "url": f"https://{HOST}/careers/job/77",
        "ats": "eightfold",
        "is_remote": False,
        "posted_at": "2026-01-01T00:00:00",
        "ats_published_at": None,
        "salary_min": 0,
        "salary_max": 0,
    }


@pytest.mark.parametrize("extra, remote", [
    ({"workLocationOption": "remote", "locations": ["Ireland, Dublin"]}, True),
    ({"workLocationOption": "hybrid", "locations": ["Ireland, Dublin"]}, False),
    ({"locations": ["United States, Remote"]}, True),
    ({"locations": ["Ireland, Dublin"]}, False),
])
def test_remote_comes_from_the_work_option_or_the_place(serve, extra, remote):
    serve(lambda method, url, **kwargs: _page([_position(1, **extra)], 1))
    (job,) = _scraper().fetch(CO).jobs
    assert job["is_remote"] is remote


# ------------------------------------------------------------- complete or not

@pytest.mark.parametrize("broken", [7, {"id": 1}, {"name": "No id"}])
def test_an_unparsed_posting_makes_the_read_partial(serve, broken):
    serve(lambda method, url, **kwargs: _page([broken, _position(1)], 2))
    res = _scraper().fetch(CO)
    assert (len(res.jobs), res.complete, res.total_reported) == (1, False, 2)


def test_a_repeated_posting_makes_the_read_partial(serve):
    def shifted(method, url, **kwargs):
        start = kwargs["params"]["start"]
        start -= 1 if start else 0  # later pages begin one row early
        return _page([_position(n) for n in range(30)][start:start + 10], 30)

    serve(shifted)
    res = _scraper().fetch(CO)
    assert (len(res.jobs), res.complete) == (29, False)


def test_a_posting_removed_during_the_read_makes_it_partial(serve):
    def remove_one(board, start):
        if start == 10:
            del board.rows[0]

    serve(Board(20, before=remove_one))
    res = _scraper().fetch(CO)
    assert (len(res.jobs), res.complete, res.total_reported) == (19, False, 20)


def test_postings_added_during_the_read_do_not_push_the_last_ones_off(serve):
    def add_one(board, start):
        if start == 10:
            board.rows.insert(0, _position(999))

    board = serve(Board(20, before=add_one))
    res = _scraper().fetch(CO)
    assert board.starts == [0, 10, 20]  # read up to the latest count
    assert {j["external_id"] for j in res.jobs} == {f"eightfold:{HOST}:{9000 + n}"
                                                    for n in range(20)}
    assert res.complete is True


@pytest.mark.parametrize("last_page", [
    _page([], 21), FakeResponse({}, 500),
], ids=["empty", "failing"])
def test_stopping_short_of_the_latest_count_makes_it_partial(serve, last_page):
    """One posting arrives mid-list, so as many distinct postings are read as
    were first reported, while one that was there all along is still unread."""
    def insert_one(board, start):
        if start == 10 and len(board.rows) == 20:
            board.rows.insert(10, _position(999))

    serve(Board(20, fail={20: last_page}, before=insert_one))
    res = _scraper().fetch(CO)
    assert (len(res.jobs), res.total_reported) == (20, 20)
    assert res.complete is False


def test_an_empty_page_before_the_count_is_reached_makes_it_partial(serve):
    serve(Board(30, fail={20: _page([], 30)}))
    res = _scraper().fetch(CO)
    assert (len(res.jobs), res.complete, res.total_reported) == (20, False, 30)


def test_a_cap_makes_the_read_partial(serve):
    board = serve(Board(40))
    res = _scraper().fetch(dict(CO, max_postings=25))
    assert (len(res.jobs), res.complete, res.total_reported) == (25, False, 40)
    assert board.starts == [0, 10, 20]
    res = _scraper().fetch(dict(CO, max_postings=40))
    assert (len(res.jobs), res.complete) == (40, True)


def test_a_board_with_no_postings_at_all_is_not_taken_as_read(serve):
    """An employer of this size with nothing open means a search that failed."""
    serve(Board(0))
    res = _scraper().fetch(CO)
    assert (res.jobs, res.complete) == ([], False)


@pytest.mark.parametrize("body", [
    {}, {"error": "temporarily unavailable"}, [], {"data": None},
    {"data": {"positions": []}}, {"data": {"positions": {}, "count": 0}},
])
def test_a_body_without_a_listing_is_a_failed_fetch(serve, body):
    serve(lambda method, url, **kwargs: FakeResponse(body))
    with pytest.raises(ScrapeError) as ei:
        _scraper().fetch(CO)
    assert ei.value.status == 200 and ei.value.ats == "eightfold"


# ------------------------------------------------------------------ refusals

_REFUSALS = [
    pytest.param(FakeResponse({"message": "Not authorized for PCSX"}, 403), 403, id="403"),
    pytest.param(FakeResponse({}, 401), 401, id="401"),
    pytest.param(FakeResponse(NOT_JSON), 200, id="challenge-page"),
    pytest.param(FakeResponse(NOT_JSON, 302), 302, id="redirect"),
]


@pytest.mark.parametrize("at", [0, 20], ids=["first-page", "later-page"])
@pytest.mark.parametrize("answer, status", _REFUSALS)
def test_a_refusal_fails_the_fetch_with_one_request_and_no_other_address(serve, at, answer, status):
    board = serve(Board(50, fail={at: answer}))
    with pytest.raises(ScrapeError) as ei:
        fetch_with_retry(lambda: _scraper().fetch(CO), "Acme")
    assert ei.value.status == status
    assert board.starts == list(range(0, at + 10, 10))  # nothing after the refusal
    assert {url for _, url, _ in board.calls} == {SEARCH}


@pytest.mark.parametrize("answer", [
    FakeResponse({}, 429), FakeResponse({}, 500), requests.ConnectionError("down"),
], ids=["429", "500", "network"])
def test_a_later_page_that_keeps_failing_ends_the_read_as_partial(serve, answer):
    """Three attempts at that page, then stop. The pages before are kept and the
    whole board is not asked for again."""
    board = serve(Board(50, fail={20: answer}))
    res = fetch_with_retry(lambda: _scraper().fetch(CO), "Acme")
    assert board.starts == [0, 10, 20, 20, 20]
    assert (len(res.jobs), res.complete, res.total_reported) == (20, False, 50)


def test_a_long_requested_wait_stops_the_read_at_once(serve):
    board = serve(Board(50, fail={10: FakeResponse({}, 429, {"Retry-After": "600"})}))
    res = _scraper().fetch(CO)
    assert board.starts == [0, 10]
    assert (len(res.jobs), res.complete) == (10, False)


def test_one_failed_page_that_then_answers_does_not_spoil_the_read(serve):
    board = serve(Board(30, fail={10: [FakeResponse({}, 503)]}))
    res = _scraper().fetch(CO)
    assert board.starts == [0, 10, 10, 20]
    assert (len(res.jobs), res.complete) == (30, True)


@pytest.mark.parametrize("status", [429, 503])
def test_a_first_page_failure_is_left_to_the_usual_retry(serve, status):
    board = serve(Board(30, fail={0: FakeResponse({}, status)}))
    with pytest.raises(ScrapeError) as ei:
        _scraper().fetch(CO)
    assert ei.value.status == status and board.starts == [0]
    with pytest.raises(ScrapeError):
        fetch_with_retry(lambda: _scraper().fetch(CO), "Acme")
    assert board.starts == [0] * 4


# ----------------------------------------------------------------- the config

SITES = {
    "Microsoft": ("apply.careers.microsoft.com", "microsoft.com"),
    "Morgan Stanley": ("morganstanley.eightfold.ai", "morganstanley.com"),
}


def test_microsoft_and_morgan_stanley_are_read_from_their_eightfold_sites():
    by_name = {c["name"]: c for c in COMPANIES}
    for name, (host, domain) in SITES.items():
        entry = by_name[name]
        assert (entry["ats"], entry["host"], entry["domain"], entry["tier"]) == (
            "eightfold", host, domain, 0)


def test_neither_is_left_to_the_browser_stage():
    targets = {t["name"] for t in playwright_scraper.PLAYWRIGHT_TARGETS}
    assert not set(SITES) & targets
    assert not set(SITES) & set(playwright_scraper.NOT_COLLECTED)


def test_eightfold_is_a_board_type_the_run_reads():
    from routes.admin_routes import SCRAPER_MODULES

    scrape_orchestrator._load_scrapers()
    assert "eightfold" in config.ENABLED_ATS
    assert scrape_orchestrator.SCRAPERS["eightfold"] is _scraper()
    assert "eightfold" in scrape_orchestrator._API_ATS
    assert "eightfold" in SCRAPER_MODULES


# ----------------------------------------------- what a read closes, end to end

@pytest.fixture
def run(monkeypatch, db_conn):
    """One cycle over a configured company with the real scraper."""
    monkeypatch.setattr(scrape_orchestrator.time, "sleep", lambda s: None)
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)

    def one(company=CO):
        monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [company])
        monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda _c: [company])
        if company.get("private"):  # read by the private pass (core/private.py)
            monkeypatch.setenv("COLLECT_PRIVATE", "1")
            return scrape_orchestrator.run_private_scrape(db_conn)
        return scrape_orchestrator.run_scrape(db_conn, mode="fast")

    return one


def _active(conn, ext_id):
    return conn.execute("SELECT is_active FROM jobs WHERE external_id = ?",
                        (ext_id,)).fetchone()[0]


def _fetch_status(conn):
    return conn.execute("SELECT fetch_status FROM company_daily").fetchone()[0]


LAST = f"eightfold:{HOST}:9014"  # the posting that leaves a board of fifteen


def test_a_complete_read_closes_a_posting_after_two_misses(serve, run, db_conn):
    board = serve(Board(15))
    run()
    board.rows.pop()
    run()
    assert _active(db_conn, LAST) == 1
    run()
    assert _active(db_conn, LAST) == 0
    assert _fetch_status(db_conn) == "ok"


@pytest.mark.parametrize("fail, status", [
    ({10: FakeResponse({}, 500)}, "partial"),
    ({10: FakeResponse({}, 429)}, "partial"),
    ({10: requests.ConnectionError("down")}, "partial"),
    ({10: _page([], 14)}, "partial"),
    ({0: FakeResponse({}, 403)}, "error"),
    ({10: FakeResponse({}, 403)}, "error"),
    ({0: FakeResponse(NOT_JSON)}, "error"),
    ({0: _page([], 0)}, "partial"),
], ids=["500", "429", "network", "short", "403", "403-later", "challenge", "none-listed"])
def test_a_failed_or_partial_read_never_closes_postings(serve, run, db_conn, fail, status):
    board = serve(Board(15))
    run()
    board.rows.pop()
    board.fail = fail
    for _ in range(3):
        stats = run()
    assert stats["closed"] == 0 and _active(db_conn, LAST) == 1
    assert _fetch_status(db_conn) == status


def test_old_morgan_stanley_browser_rows_close_after_two_complete_reads(serve, run, db_conn):
    """The browser target stored rows under ids the search never returns."""
    company = next(c for c in COMPANIES if c["name"] == "Morgan Stanley")
    old = "pw-morgan-stanley-0000"
    upsert_job(db_conn, {"external_id": old, "title": "Data Engineer",
                         "company": "Morgan Stanley", "ats": "playwright"})
    db_conn.commit()
    board = serve(Board(3, fail={0: [FakeResponse({}, 403)]}))
    active = []
    for _ in range(3):
        run(company)
        active.append(_active(db_conn, old))
    assert active == [1, 1, 0]  # the refused run counts for nothing
    assert {url for _, url, _ in board.calls} == {
        "https://morganstanley.eightfold.ai/api/pcsx/search"}
