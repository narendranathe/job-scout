"""API scrapers: raise on failure, report completeness, one User-Agent.

All HTTP is stubbed by replacing the single ``requests.request`` call made
inside ``scrapers.utils.http_request``. No network is used.
"""
import importlib

import pytest
import requests

from scrapers import utils
from scrapers.utils import (
    FetchResult,
    ScrapeError,
    fetch_with_retry,
    scrape_with_retry,
)

MODULES = ["greenhouse", "lever", "ashby", "smartrecruiters", "bamboohr", "workday"]


class FakeResponse:
    def __init__(self, payload=None, status=200, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = "" if payload is None else str(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)


class FakeHTTP:
    """Records every call; ``handler(method, url, kwargs)`` returns a FakeResponse
    or raises."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.handler(method, url, kwargs)


@pytest.fixture
def http(monkeypatch):
    def install(handler):
        fake = FakeHTTP(handler)
        monkeypatch.setattr(utils.requests, "request", fake)
        return fake

    return install


def _const(payload, status=200):
    return lambda method, url, kwargs: FakeResponse(payload, status)


CO = {"name": "Acme", "slug": "acme", "ats": "x"}


def _mod(name):
    return importlib.import_module(f"scrapers.{name}")


def _empty_payload(name):
    return {
        "greenhouse": {"jobs": []},
        "lever": [],
        "ashby": {"jobs": []},
        "smartrecruiters": {"content": [], "totalFound": 0},
        "bamboohr": {"result": []},
        "workday": {"total": 0, "jobPostings": []},
    }[name]


def _company(name):
    c = dict(CO, ats=name)
    if name == "workday":
        c.update(wd_instance="wd5", wd_board="Ext")
    return c


# ---------------------------------------------------------------- user agent

def test_user_agent_contains_version_and_repo(monkeypatch):
    monkeypatch.delenv("JOBSCOUT_USER_AGENT", raising=False)
    import version

    ua = utils._build_user_agent()
    assert ua == f"JobScout/{version.VERSION} (+https://github.com/narendranathe/job-scout)"
    assert utils.USER_AGENT.startswith("JobScout/4.0.0 ")
    monkeypatch.setenv("JOBSCOUT_USER_AGENT", "custom-agent/1")
    assert utils._build_user_agent() == "custom-agent/1"


@pytest.mark.parametrize("name", MODULES)
def test_every_module_sends_jobscout_user_agent(name, http):
    fake = http(_const(_empty_payload(name)))
    _mod(name).fetch(_company(name))
    assert fake.calls, "module made no request"
    for _method, _url, kwargs in fake.calls:
        assert kwargs["headers"]["User-Agent"] == utils.USER_AGENT
        assert "Mozilla" not in kwargs["headers"]["User-Agent"]


# --------------------------------------------------------------- http_request

def test_http_request_wraps_request_exception(http):
    def boom(m, u, k):
        raise requests.ConnectionError("down")

    http(boom)
    with pytest.raises(ScrapeError) as ei:
        utils.http_request("GET", "https://x.test/", company="Acme", ats="lever")
    assert ei.value.company == "Acme" and ei.value.ats == "lever"
    assert ei.value.status is None


# ----------------------------------------------------------------- greenhouse

def test_greenhouse_parses_jobs_and_sets_ats_published_at(http):
    http(_const({"jobs": [{
        "id": 7, "title": " Data Engineer ", "location": {"name": "Remote"},
        "departments": [{"name": "Data"}],
        "content": "&lt;p&gt;Pay $180K - $220K&lt;/p&gt;",
        "updated_at": "2026-01-02T03:04:05-05:00",
        "first_published": "2025-12-01T10:00:00-05:00",
    }]}))
    from scrapers import greenhouse

    res = greenhouse.fetch(_company("greenhouse"))
    assert isinstance(res, FetchResult) and res.complete
    (job,) = res.jobs
    assert job["external_id"] == "gh-acme-7"
    assert job["title"] == "Data Engineer"
    assert job["description"] == "Pay $180K - $220K"
    assert job["ats_published_at"] == "2025-12-01T10:00:00-05:00"
    assert job["posted_at"] == "2026-01-02T03:04:05"
    assert (job["salary_min"], job["salary_max"]) == (180000, 220000)


def test_greenhouse_eu_board_links_to_the_address_the_api_gives(http):
    """A board on the EU host has no page under boards.greenhouse.io to rely on."""
    address = "https://job-boards.eu.greenhouse.io/acme/jobs/7"
    http(_const({"jobs": [{"id": 7, "title": "Data Engineer", "absolute_url": address}]}))
    from scrapers import greenhouse

    (job,) = greenhouse.fetch(_company("greenhouse")).jobs
    assert job["url"] == address
    assert job["external_id"] == "gh-acme-7"


@pytest.mark.parametrize("address", [
    None,
    "https://careers.acme.test/jobs?gh_jid=7",
    "https://job-boards.eu.greenhouse.io.acme.test/acme/jobs/7",
    "http://job-boards.eu.greenhouse.io/acme/jobs/7",
])
def test_greenhouse_builds_its_own_link_for_every_other_address(http, address):
    http(_const({"jobs": [{"id": 7, "title": "Data Engineer", "absolute_url": address}]}))
    from scrapers import greenhouse

    (job,) = greenhouse.fetch(_company("greenhouse")).jobs
    assert job["url"] == "https://boards.greenhouse.io/acme/jobs/7"


def test_greenhouse_http_500_raises_scrape_error(http):
    http(_const({}, 500))
    from scrapers import greenhouse

    with pytest.raises(ScrapeError) as ei:
        greenhouse.fetch(_company("greenhouse"))
    assert ei.value.status == 500


def test_greenhouse_404_raises_scrape_error_with_status(http):
    http(_const({}, 404))
    from scrapers import greenhouse

    with pytest.raises(ScrapeError) as ei:
        list(greenhouse.scrape(_company("greenhouse")))
    assert ei.value.status == 404
    assert ei.value.company == "Acme" and ei.value.ats == "greenhouse"


def test_greenhouse_empty_board_is_complete_and_empty(http):
    http(_const({"jobs": []}))
    from scrapers import greenhouse

    res = greenhouse.fetch(_company("greenhouse"))
    assert res.jobs == [] and res.complete is True


def test_greenhouse_null_content_posting_is_kept(http):
    http(_const({"jobs": [
        {"id": 1, "title": "A", "content": None, "location": None, "departments": None},
        {"id": 2, "title": "B", "content": "<p>ok</p>"},
    ]}))
    from scrapers import greenhouse

    res = greenhouse.fetch(_company("greenhouse"))
    assert [j["external_id"] for j in res.jobs] == ["gh-acme-1", "gh-acme-2"]
    assert res.jobs[0]["description"] == ""


# ------------------------------------------------------------------- generic

@pytest.mark.parametrize("name", MODULES)
def test_fetch_returns_fetch_result_and_scrape_still_yields(name, http):
    payload = _empty_payload(name)
    http(_const(payload))
    mod = _mod(name)
    res = mod.fetch(_company(name))
    assert isinstance(res, FetchResult)
    assert res.complete is True
    assert list(mod.scrape(_company(name))) == res.jobs == []


@pytest.mark.parametrize("name", MODULES)
def test_http_error_raises_scrape_error(name, http):
    http(_const({}, 503))
    with pytest.raises(ScrapeError) as ei:
        _mod(name).fetch(_company(name))
    assert ei.value.status == 503 and ei.value.ats == name


# ---------------------------------------------------------------------- lever

def test_lever_fallback_html_is_cleaned(http):
    http(_const([{
        "id": "a1", "text": "Eng", "descriptionPlain": "",
        "categories": {}, "createdAt": 1767225600000,
        "lists": [{"text": "You will", "content": "<li>Build &amp;amp; run</li>"}],
        "hostedUrl": "https://jobs.lever.co/acme/a1",
    }]))
    from scrapers import lever

    (job,) = lever.fetch(_company("lever")).jobs
    assert "<" not in job["description"] and "&amp;" not in job["description"]
    assert "Build & run" in job["description"]
    assert job["ats_published_at"] == "2026-01-01T00:00:00"


# ---------------------------------------------------------------------- ashby

def test_ashby_requests_compensation(http):
    fake = http(_const({"jobs": [{
        "id": "j1", "title": "DE", "publishedAt": "2026-01-05T00:00:00.000+00:00",
        "descriptionPlain": "x", "isRemote": True,
    }]}))
    from scrapers import ashby

    res = ashby.fetch(_company("ashby"))
    assert fake.calls[0][2]["params"]["includeCompensation"] == "true"
    assert res.jobs[0]["ats_published_at"] == "2026-01-05T00:00:00.000+00:00"


# ------------------------------------------------------------------- bamboohr

def test_bamboohr_null_description_is_safe(http):
    http(_const({"result": [
        {"id": 1, "jobOpeningName": "Analyst", "description": None, "location": {"city": "Austin"}},
    ]}))
    from scrapers import bamboohr

    (job,) = bamboohr.fetch(_company("bamboohr")).jobs
    assert job["title"] == "Analyst"
    assert job["description"] == "Analyst"
    assert job["ats_published_at"] is None


# ------------------------------------------------------------- smartrecruiters

def _sr_handler(total, per_page=100):
    def handler(method, url, kwargs):
        off = kwargs["params"]["offset"]
        n = max(0, min(per_page, total - off))
        return FakeResponse({
            "totalFound": total,
            "content": [{"id": f"id{off + i}", "name": f"Job {off + i}", "location": {}}
                        for i in range(n)],
        })

    return handler


def test_smartrecruiters_paginates_past_500(http):
    http(_sr_handler(600))
    from scrapers import smartrecruiters

    res = smartrecruiters.fetch(_company("smartrecruiters"))
    assert len(res.jobs) == 600 and res.complete is True


def test_smartrecruiters_page_cap_marks_incomplete(http, monkeypatch):
    http(_sr_handler(5000))
    from scrapers import smartrecruiters

    assert smartrecruiters.MAX_PAGES == 20
    res = smartrecruiters.fetch(_company("smartrecruiters"))
    assert len(res.jobs) == 2000
    assert res.complete is False and res.total_reported == 5000


# -------------------------------------------------------------------- workday

def _wd_handler(total):
    def handler(method, url, kwargs):
        body = kwargs["json"]
        off = body["offset"]
        n = max(0, min(body["limit"], total - off))
        return FakeResponse({
            "total": total if off == 0 else 0,
            "jobPostings": [{"title": f"T{off + i}", "externalPath": f"/job/p{off + i}",
                             "locationsText": "Remote", "postedOn": "Posted Today"}
                            for i in range(n)],
        })

    return handler


def test_workday_paginates_with_empty_search_text(http):
    fake = http(_wd_handler(45))
    from scrapers import workday

    assert not hasattr(workday, "SEARCH_TERMS")
    res = workday.fetch(_company("workday"))
    assert len(res.jobs) == 45 and res.complete is True and res.total_reported == 45
    assert len(fake.calls) == 3
    assert all(c[2]["json"]["searchText"] == "" for c in fake.calls)
    assert [c[2]["json"]["offset"] for c in fake.calls] == [0, 20, 40]


def test_workday_max_postings_marks_incomplete(http):
    http(_wd_handler(120))
    from scrapers import workday

    res = workday.fetch(dict(_company("workday"), max_postings=40))
    assert len(res.jobs) == 40
    assert res.complete is False and res.total_reported == 120
    res = workday.fetch(_company("workday"))
    assert len(res.jobs) == 120 and res.complete is True


def test_workday_404_raises_scrape_error(http):
    http(_const({}, 404))
    from scrapers import workday

    with pytest.raises(ScrapeError) as ei:
        workday.fetch(_company("workday"))
    assert ei.value.status == 404


# ------------------------------------------- closure depends on completeness

@pytest.mark.parametrize("name", MODULES)
@pytest.mark.parametrize("body", [{}, {"error": "temporarily unavailable"}])
def test_body_without_a_listing_is_a_failed_fetch(name, body, http):
    http(_const(body))
    with pytest.raises(ScrapeError) as ei:
        _mod(name).fetch(_company(name))
    assert ei.value.status == 200


@pytest.mark.parametrize("name", MODULES)
def test_unparsed_posting_marks_incomplete(name, http):
    broken = 7  # a number where a posting object belongs
    http(_const({
        "greenhouse": {"jobs": [broken]},
        "lever": [broken],
        "ashby": {"jobs": [broken]},
        "smartrecruiters": {"content": [broken], "totalFound": 1},
        "bamboohr": {"result": [broken]},
        "workday": {"total": 1, "jobPostings": [broken]},
    }[name]))
    res = _mod(name).fetch(_company(name))
    assert res.jobs == [] and res.complete is False and res.total_reported == 1


def test_workday_shifted_pages_mark_incomplete(http):
    pages = _wd_handler(40)

    def shifted(method, url, kwargs):
        body = kwargs["json"]
        if body["offset"]:  # page two starts one row early
            kwargs = {**kwargs, "json": {**body, "offset": body["offset"] - 1}}
        return pages(method, url, kwargs)

    http(shifted)
    res = _mod("workday").fetch(_company("workday"))
    assert len(res.jobs) == 39 and res.total_reported == 40
    assert res.complete is False


# ---------------------------------------------------------------------- retry

def test_fetch_with_retry_retries_5xx_then_raises(monkeypatch):
    monkeypatch.setattr(utils.time, "sleep", lambda s: None)
    calls = []

    def fn():
        calls.append(1)
        raise ScrapeError("bad", company="Acme", ats="x", status=502)

    with pytest.raises(ScrapeError) as ei:
        fetch_with_retry(fn, "Acme", max_attempts=3, base_delay=0)
    assert len(calls) == 3 and ei.value.status == 502


def test_fetch_with_retry_retries_network_and_429(monkeypatch):
    monkeypatch.setattr(utils.time, "sleep", lambda s: None)
    errors = [ScrapeError("net"), ScrapeError("rate", status=429)]

    def fn():
        if errors:
            raise errors.pop(0)
        return "ok"

    assert fetch_with_retry(fn, "Acme", base_delay=0) == "ok"


def test_fetch_with_retry_does_not_retry_404(monkeypatch):
    monkeypatch.setattr(utils.time, "sleep", lambda s: None)
    calls = []

    def fn():
        calls.append(1)
        raise ScrapeError("missing", status=404)

    with pytest.raises(ScrapeError):
        fetch_with_retry(fn, "Acme", base_delay=0)
    assert len(calls) == 1


def test_fetch_with_retry_returns_callable_result():
    result = FetchResult([{"a": 1}], complete=False, total_reported=9)
    assert fetch_with_retry(lambda: result, "Acme") is result


def test_scrape_with_retry_still_returns_empty_list_on_failure(monkeypatch):
    monkeypatch.setattr(utils.time, "sleep", lambda s: None)

    def fn():
        raise ScrapeError("down", status=500)

    assert scrape_with_retry(fn, "Acme", base_delay=0) == []


# ------------------------------------------------------- Retry-After and jitter

def _record_sleeps(monkeypatch, jitter=0.25):
    """Stub time.sleep and the jitter so retry tests are fast and exact."""
    sleeps = []
    monkeypatch.setattr(utils.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(utils.random, "uniform", lambda lo, hi: jitter)
    return sleeps


@pytest.mark.parametrize("header,expected", [("7", 7.0), ("0", 0.0), (" 12 ", 12.0)])
def test_http_request_keeps_retry_after_seconds_on_429(http, header, expected):
    http(lambda m, u, k: FakeResponse({}, 429, {"Retry-After": header}))
    with pytest.raises(ScrapeError) as ei:
        utils.http_request("GET", "https://x.test/", company="Acme", ats="lever")
    assert ei.value.status == 429
    assert ei.value.retry_after == expected


def test_http_request_reads_retry_after_http_date(http):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    when = datetime.now(timezone.utc) + timedelta(seconds=30)
    http(lambda m, u, k: FakeResponse({}, 429, {"Retry-After": format_datetime(when, usegmt=True)}))
    with pytest.raises(ScrapeError) as ei:
        utils.http_request("GET", "https://x.test/", company="Acme", ats="lever")
    assert 20 <= ei.value.retry_after <= 31


@pytest.mark.parametrize("header", ["soon", "", "-5", "nan"])
def test_http_request_ignores_unusable_retry_after(http, header):
    http(lambda m, u, k: FakeResponse({}, 429, {"Retry-After": header}))
    with pytest.raises(ScrapeError) as ei:
        utils.http_request("GET", "https://x.test/", company="Acme", ats="lever")
    assert ei.value.retry_after is None


def test_http_request_keeps_retry_after_on_503_but_not_on_other_errors(http):
    http(lambda m, u, k: FakeResponse({}, 503, {"Retry-After": "4"}))
    with pytest.raises(ScrapeError) as ei:
        utils.http_request("GET", "https://x.test/", company="Acme", ats="lever")
    assert ei.value.retry_after == 4.0

    http(lambda m, u, k: FakeResponse({}, 404, {"Retry-After": "4"}))
    with pytest.raises(ScrapeError) as ei:
        utils.http_request("GET", "https://x.test/", company="Acme", ats="lever")
    assert ei.value.retry_after is None


def test_http_request_has_no_retry_after_without_header(http):
    http(lambda m, u, k: FakeResponse({}, 429))
    with pytest.raises(ScrapeError) as ei:
        utils.http_request("GET", "https://x.test/", company="Acme", ats="lever")
    assert ei.value.retry_after is None


def test_fetch_with_retry_waits_for_retry_after_plus_jitter(monkeypatch):
    sleeps = _record_sleeps(monkeypatch, jitter=0.25)
    errors = [ScrapeError("rate", status=429, retry_after=3.0)]

    def fn():
        if errors:
            raise errors.pop(0)
        return "ok"

    assert fetch_with_retry(fn, "Acme", base_delay=2.0) == "ok"
    assert sleeps == [3.25]  # the server's wait, not base_delay * 2


def test_fetch_with_retry_jitter_is_small_and_never_negative(monkeypatch):
    sleeps = []
    monkeypatch.setattr(utils.time, "sleep", lambda s: sleeps.append(s))
    calls = []

    def fn():
        calls.append(1)
        raise ScrapeError("rate", status=429, retry_after=4.0)

    for _ in range(20):
        del calls[:]
        with pytest.raises(ScrapeError):
            fetch_with_retry(fn, "Acme", max_attempts=2)
    assert len(sleeps) == 20
    assert all(4.0 <= s <= 4.0 + utils.JITTER_MAX for s in sleeps)
    assert utils.JITTER_MAX <= 1.0


def test_fetch_with_retry_429_without_retry_after_backs_off(monkeypatch):
    sleeps = _record_sleeps(monkeypatch, jitter=0.5)

    def fn():
        raise ScrapeError("rate", status=429)

    with pytest.raises(ScrapeError):
        fetch_with_retry(fn, "Acme", max_attempts=3, base_delay=2.0)
    assert sleeps == [2.5, 4.5]


def test_fetch_with_retry_gives_up_when_retry_after_is_too_long(monkeypatch):
    sleeps = _record_sleeps(monkeypatch)
    calls = []

    def fn():
        calls.append(1)
        raise ScrapeError("rate", status=429, retry_after=utils.MAX_RETRY_AFTER + 1)

    with pytest.raises(ScrapeError) as ei:
        fetch_with_retry(fn, "Acme", base_delay=2.0)
    assert len(calls) == 1 and sleeps == []
    assert ei.value.status == 429


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 422])
def test_fetch_with_retry_never_retries_other_4xx(monkeypatch, status):
    sleeps = _record_sleeps(monkeypatch)
    calls = []

    def fn():
        calls.append(1)
        raise ScrapeError("client error", status=status, retry_after=1.0)

    with pytest.raises(ScrapeError):
        fetch_with_retry(fn, "Acme", base_delay=2.0)
    assert len(calls) == 1 and sleeps == []


def test_retry_after_flows_from_the_response_through_a_scraper(http, monkeypatch):
    """End to end: a 429 with Retry-After from the HTTP layer sets the wait."""
    sleeps = _record_sleeps(monkeypatch, jitter=0.0)
    answers = [FakeResponse({}, 429, {"Retry-After": "5"}),
               FakeResponse({"jobs": []}, 200)]
    http(lambda m, u, k: answers.pop(0))
    from scrapers import greenhouse

    result = fetch_with_retry(lambda: greenhouse.fetch(_company("greenhouse")), "Acme")
    assert result.jobs == [] and result.complete is True
    assert sleeps == [5.0]


# ------------------------------------------------------------ long descriptions

_LONG = "We build data pipelines. " * 600 + "We are unable to sponsor visas."


@pytest.mark.parametrize("name, payload", [
    ("greenhouse", {"jobs": [{"id": 1, "title": "Data Engineer", "content": _LONG}]}),
    ("lever", [{"id": "1", "text": "Data Engineer", "descriptionPlain": _LONG}]),
    ("ashby", {"jobs": [{"id": "1", "title": "Data Engineer", "descriptionPlain": _LONG}]}),
    ("bamboohr", {"result": [{"id": 1, "jobOpeningName": "Data Engineer",
                              "description": _LONG}]}),
    ("smartrecruiters", {"totalFound": 1, "content": [
        {"id": "1", "name": "Data Engineer", "customField": [{"valueLabel": _LONG}]}]}),
])
def test_scrapers_hand_the_whole_description_to_ingest(name, payload, http):
    """Ingest reads all of it and shortens what it stores (core/ingest.py)."""
    http(_const(payload))
    (job,) = _mod(name).fetch(_company(name)).jobs
    assert len(job["description"]) > 8000
    assert job["description"].endswith("We are unable to sponsor visas.")

