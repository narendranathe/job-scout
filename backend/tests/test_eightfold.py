"""Eightfold pcsx adapter: whole-board reads, completeness and refusals.

All HTTP is stubbed; no network is used.
"""
import pytest

from scrapers import eightfold, utils
from scrapers.utils import ScrapeError, fetch_with_retry

COMPANY = {"name": "Acme", "ats": "eightfold", "slug": "acme",
           "host": "acme.eightfold.ai", "domain": "acme.com"}


class Response:
    def __init__(self, payload, status=200):
        self.status_code = status
        self.headers = {}
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _position(i, **extra):
    return {"id": 1000 + i, "name": f"Data Engineer {i}", "locations": ["Austin, TX, US"],
            "postedTs": 1798588800, "department": "Data", "workLocationOption": "onsite",
            **extra}


def _page(positions, count):
    return Response({"status": 200, "data": {"positions": positions, "count": count}})


def _board(size):
    rows = [_position(i) for i in range(size)]
    return lambda start: _page(rows[start:start + 10], size)


@pytest.fixture
def serve(monkeypatch):
    """Install a handler(start) -> Response and return the calls made to it."""
    pauses = []
    monkeypatch.setattr(eightfold.time, "sleep", pauses.append)

    def install(handler):
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url, kwargs["params"]))
            return handler(kwargs["params"]["start"])

        monkeypatch.setattr(utils.requests, "request", request)
        return calls

    install.pauses = pauses
    return install


def test_reads_every_page_of_the_pcsx_search(serve):
    calls = serve(_board(25))

    result = eightfold.fetch(COMPANY)

    assert (len(result.jobs), result.total_reported, result.complete) == (25, 25, True)
    assert [c[2]["start"] for c in calls] == [0, 10, 20]
    assert {(c[0], c[1]) for c in calls} == {("GET", "https://acme.eightfold.ai/api/pcsx/search")}
    assert calls[0][2] == {"domain": "acme.com", "query": "", "start": 0, "sort_by": "timestamp"}
    assert serve.pauses == [eightfold.PAGE_PAUSE_SECONDS] * 2


def test_parses_a_position(serve):
    serve(lambda start: _page([_position(1)], 1))

    job = eightfold.fetch(COMPANY).jobs[0]

    assert job == {
        "external_id": "eightfold-acme-1001",
        "title": "Data Engineer 1",
        "company": "Acme",
        "location": "Austin, TX, US",
        "department": "Data",
        "description": "Data Engineer 1",
        "url": "https://acme.eightfold.ai/careers/job/1001",
        "ats": "eightfold",
        "is_remote": False,
        "posted_at": "2026-12-30T00:00:00+00:00",
        "ats_published_at": "2026-12-30T00:00:00+00:00",
        "salary_min": 0,
        "salary_max": 0,
    }


def test_a_cap_makes_the_read_partial(serve):
    calls = serve(_board(45))

    result = eightfold.fetch(dict(COMPANY, max_postings=20))

    assert (len(result.jobs), result.total_reported, result.complete) == (20, 45, False)
    assert len(calls) == 2


def test_a_short_board_is_partial(serve):
    """The search stops answering with rows before the reported count."""
    serve(lambda start: _page([_position(i) for i in range(10)] if start == 0 else [], 30))

    result = eightfold.fetch(COMPANY)

    assert (len(result.jobs), result.complete) == (10, False)


def test_a_posting_that_repeats_across_pages_is_partial(serve):
    serve(lambda start: _page([_position(i) for i in range(10)], 20))

    result = eightfold.fetch(COMPANY)

    assert (len(result.jobs), result.complete) == (10, False)


def test_a_posting_added_during_the_read_is_followed_to_the_end(serve):
    rows = [_position(i) for i in range(20)]

    def handler(start):
        if start:  # one new posting arrived on top, so the pages moved down
            shifted = [_position(99)] + rows
            return _page(shifted[start:start + 10], 21)
        return _page(rows[:10], 20)

    calls = serve(handler)

    result = eightfold.fetch(COMPANY)

    assert [c[2]["start"] for c in calls] == [0, 10, 20]
    assert (len(result.jobs), result.total_reported, result.complete) == (20, 20, True)


@pytest.mark.parametrize("payload", [
    ValueError("not JSON"),
    {"data": {"positions": [], "count": None}},
    {"data": None},
])
def test_an_unreadable_later_page_fails_the_read(serve, payload):
    first = _board(30)
    serve(lambda start: first(start) if start == 0 else Response(payload))

    with pytest.raises(ScrapeError):
        eightfold.fetch(COMPANY)


def test_a_403_is_a_failed_read_with_no_second_request(serve):
    calls = serve(lambda start: Response({"message": "Not authorized for PCSX"}, 403))

    with pytest.raises(ScrapeError) as ei:
        fetch_with_retry(lambda: eightfold.fetch(COMPANY), "Acme")

    assert ei.value.status == 403
    assert [c[1] for c in calls] == ["https://acme.eightfold.ai/api/pcsx/search"]


def test_the_orchestrator_reads_eightfold():
    from core import scrape_orchestrator

    scrape_orchestrator._load_scrapers()
    assert scrape_orchestrator.SCRAPERS["eightfold"] is eightfold
    assert "eightfold" in scrape_orchestrator._API_ATS


def test_a_429_on_a_later_page_keeps_the_pages_read_and_ends_the_requests(serve):
    first = _board(30)
    calls = serve(lambda start: first(start) if start == 0 else Response({}, 429))

    result = fetch_with_retry(lambda: eightfold.fetch(COMPANY), "Acme")

    assert (len(result.jobs), result.total_reported, result.complete) == (10, 30, False)
    assert [c[2]["start"] for c in calls] == [0, 10]


def _grown(refuse_at=None):
    """A board of 20 postings that reports 25 after its first page."""
    rows = [_position(i) for i in range(25)]

    def handler(start):
        if start == refuse_at:
            return Response({}, status=429)
        return _page(rows[start:start + 10], 20 if start == 0 else 25)

    return handler


@pytest.mark.parametrize("refuse_at, extra, expired", [
    (20, {}, False), (None, {"max_postings": 20}, False), (None, {}, True),
])
def test_a_read_cut_short_on_a_grown_board_is_partial(serve, monkeypatch, refuse_at,
                                                      extra, expired):
    serve(_grown(refuse_at))
    if expired:
        times = iter([False, True])
        monkeypatch.setattr(eightfold, "out_of_time", lambda company: next(times))

    result = eightfold.fetch({**COMPANY, **extra})

    assert (len(result.jobs), result.complete) == (20, False)
