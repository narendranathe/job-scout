"""Structural tests for the Playwright scraper module.

These tests do NOT make network calls — they only verify that the
module is correctly structured and the helper functions behave as expected.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_playwright_targets_have_required_keys():
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS

    required = {"name", "ats", "tier", "url", "job_container", "title_selector", "link_selector"}
    for target in PLAYWRIGHT_TARGETS:
        missing = required - set(target.keys())
        assert not missing, f"{target['name']} missing keys: {missing}"


def test_playwright_targets_not_empty():
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS

    assert len(PLAYWRIGHT_TARGETS) >= 1, "PLAYWRIGHT_TARGETS must have at least one entry"


def test_playwright_targets_known_companies():
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS

    names = {t["name"] for t in PLAYWRIGHT_TARGETS}
    # Core firms that have no public job-board API to read instead
    core_firms = {"Two Sigma", "HRT", "D.E. Shaw"}
    assert core_firms.issubset(names), f"Missing core firms: {core_firms - names}"


def test_playwright_targets_expanded_quant_firms():
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS

    names = {t["name"] for t in PLAYWRIGHT_TARGETS}
    expanded = {
        "Citadel Securities", "SIG",
        "Tower Research Capital", "Millennium Management",
    }
    assert expanded.issubset(names), f"Missing expanded firms: {expanded - names}"


def test_firms_read_by_api_are_not_browser_targets():
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS

    names = {t["name"] for t in PLAYWRIGHT_TARGETS}
    by_api = {
        "Jane Street", "AQR", "Jump Trading", "IMC Trading",
        "Bridgewater Associates", "Flow Traders", "OpenAI",
    }
    assert by_api & names == set()


def test_make_external_id_is_stable():
    from scrapers.playwright_scraper import _make_external_id

    id1 = _make_external_id("Jane Street", "Senior Data Engineer", "https://janestreet.com/123")
    id2 = _make_external_id("Jane Street", "Senior Data Engineer", "https://janestreet.com/123")
    assert id1 == id2


def test_make_external_id_starts_with_prefix():
    from scrapers.playwright_scraper import _make_external_id

    ext_id = _make_external_id("Jane Street", "Senior Data Engineer", "https://janestreet.com/123")
    assert ext_id.startswith("pw-jane-street-")


def test_make_external_id_differs_for_different_inputs():
    from scrapers.playwright_scraper import _make_external_id

    id1 = _make_external_id("Jane Street", "Senior Data Engineer", "https://janestreet.com/123")
    id2 = _make_external_id("Jane Street", "Data Scientist", "https://janestreet.com/456")
    assert id1 != id2


def test_make_external_id_company_slug():
    from scrapers.playwright_scraper import _make_external_id

    ext_id = _make_external_id("D.E. Shaw", "Quant Researcher", "https://deshaw.com/1")
    assert ext_id.startswith("pw-d-e-shaw-")


def test_scrape_all_playwright_returns_list_with_empty_targets():
    """With no targets, scrape_all_playwright returns an empty list (no network)."""
    from scrapers.playwright_scraper import scrape_all_playwright

    result = scrape_all_playwright(targets=[])
    assert result == []


# ---------------------------------------------------------------------------
# Fake playwright.sync_api (the real import happens inside the functions)
# ---------------------------------------------------------------------------


class _FakeEl:
    def __init__(self, text="", href=""):
        self._text, self._href = text, href

    def inner_text(self):
        return self._text

    def get_attribute(self, name):
        return self._href

    def query_selector(self, sel):
        return _FakeEl(self._text, self._href)


class _FakePage:
    def __init__(self, containers, goto_error=None):
        self.containers, self.goto_error = containers, goto_error

    def goto(self, *a, **k):
        if self.goto_error:
            raise self.goto_error

    def wait_for_timeout(self, ms):
        pass

    def query_selector_all(self, sel):
        return list(self.containers)


class _FakeContext:
    def __init__(self, page):
        self._page = page

    def new_page(self):
        return self._page


class _FakeBrowser:
    def __init__(self, page, record):
        self._page, self.record = page, record

    def new_context(self, **kwargs):
        self.record.append(kwargs)
        return _FakeContext(self._page)

    def new_page(self):  # old style; must not be used
        raise AssertionError("browser.new_page() bypasses the User-Agent")

    def close(self):
        pass


def _install_fake_playwright(monkeypatch, containers=(), goto_error=None, launch_error=None):
    import types

    record = []

    class _Chromium:
        def launch(self, **kw):
            if launch_error:
                raise launch_error
            return _FakeBrowser(_FakePage(containers, goto_error), record)

    class _PW:
        chromium = _Chromium()

    class _CM:
        def __enter__(self):
            return _PW()

        def __exit__(self, *a):
            return False

    mod = types.ModuleType("playwright.sync_api")
    mod.sync_playwright = lambda: _CM()
    pkg = types.ModuleType("playwright")
    pkg.sync_api = mod
    monkeypatch.setitem(sys.modules, "playwright", pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", mod)
    return record


_TARGET = {
    "name": "Acme Quant", "ats": "custom", "tier": "platinum",
    "url": "https://acme.test/careers", "job_container": ".j",
    "title_selector": ".t", "link_selector": "a",
}


def test_relevant_patterns_filter_removed():
    import scrapers.playwright_scraper as pw

    assert not hasattr(pw, "RELEVANT_PATTERNS")


def test_playwright_context_uses_user_agent(monkeypatch):
    from scrapers.playwright_scraper import fetch_playwright_company
    from scrapers.utils import USER_AGENT

    record = _install_fake_playwright(monkeypatch, containers=[_FakeEl("Office Manager", "/j/1")])
    res = fetch_playwright_company(_TARGET)
    assert record == [{"user_agent": USER_AGENT}]
    # No title filter any more, and location defaults to ''.
    assert [j["title"] for j in res.jobs] == ["Office Manager"]
    assert res.jobs[0]["location"] == ""
    assert res.complete is True


def test_fetch_playwright_company_raises_scrape_error_on_browser_failure(monkeypatch):
    from scrapers.playwright_scraper import fetch_playwright_company
    from scrapers.utils import ScrapeError

    _install_fake_playwright(monkeypatch, launch_error=RuntimeError("no chromium"))
    with pytest.raises(ScrapeError) as ei:
        fetch_playwright_company(_TARGET)
    assert ei.value.company == "Acme Quant" and ei.value.ats == "playwright"

    _install_fake_playwright(monkeypatch, goto_error=TimeoutError("load"))
    with pytest.raises(ScrapeError):
        fetch_playwright_company(_TARGET)


def test_fetch_playwright_zero_postings_is_incomplete(monkeypatch):
    from scrapers.playwright_scraper import fetch_playwright_company

    _install_fake_playwright(monkeypatch, containers=[])
    res = fetch_playwright_company(_TARGET)
    assert res.jobs == [] and res.complete is False


def test_scrape_playwright_company_and_scrape_all_never_raise_on_page_failure(monkeypatch):
    from scrapers.playwright_scraper import scrape_all_playwright, scrape_playwright_company

    _install_fake_playwright(monkeypatch, goto_error=TimeoutError("load"))
    assert scrape_playwright_company(_TARGET) == []
    assert scrape_all_playwright(targets=[_TARGET]) == []


# ---------------------------------------------------------------------------
# fetch_all_playwright: per-company outcome instead of a flat job list
# ---------------------------------------------------------------------------

_OTHER = dict(_TARGET, name="Other Quant")


def test_fetch_all_playwright_reports_a_read_board_as_complete(monkeypatch):
    from scrapers.playwright_scraper import fetch_all_playwright

    _install_fake_playwright(monkeypatch, containers=[_FakeEl("Quant Dev", "/j/1")])
    sweep = fetch_all_playwright(targets=[_TARGET, _OTHER])
    assert sweep.complete == {"Acme Quant", "Other Quant"}
    assert sweep.incomplete == set() and sweep.failed == set()
    assert len(sweep.jobs) == 2


def test_fetch_all_playwright_separates_empty_reads_from_page_failures(monkeypatch):
    from scrapers.playwright_scraper import fetch_all_playwright

    _install_fake_playwright(monkeypatch, containers=[])
    sweep = fetch_all_playwright(targets=[_TARGET])
    assert sweep.incomplete == {"Acme Quant"}
    assert sweep.complete == set() and sweep.failed == set()

    _install_fake_playwright(monkeypatch, goto_error=TimeoutError("load"))
    sweep = fetch_all_playwright(targets=[_TARGET, _OTHER])
    assert sweep.failed == {"Acme Quant", "Other Quant"}
    assert sweep.jobs == []


def test_fetch_all_playwright_keeps_going_after_one_target_fails(monkeypatch):
    import scrapers.playwright_scraper as pw

    def fake_fetch(target):
        if target["name"] == "Acme Quant":
            raise pw.ScrapeError("page broke", company="Acme Quant", ats="playwright")
        return pw.FetchResult([{"external_id": "x"}], complete=True)

    monkeypatch.setattr(pw, "fetch_playwright_company", fake_fetch)
    sweep = pw.fetch_all_playwright(targets=[_TARGET, _OTHER])
    assert sweep.failed == {"Acme Quant"}
    assert sweep.complete == {"Other Quant"}
    assert sweep.jobs == [{"external_id": "x"}]


def test_a_browser_that_cannot_start_is_not_a_page_failure(monkeypatch):
    """No Chromium on the machine says nothing about any company's board."""
    from scrapers.playwright_scraper import (
        BrowserUnavailable, fetch_all_playwright, fetch_playwright_company)
    from scrapers.utils import ScrapeError

    _install_fake_playwright(monkeypatch, launch_error=RuntimeError("no chromium"))
    with pytest.raises(BrowserUnavailable) as ei:
        fetch_playwright_company(_TARGET)
    assert isinstance(ei.value, ScrapeError)
    # The sweep stops at once instead of failing every target the same way.
    with pytest.raises(BrowserUnavailable):
        fetch_all_playwright(targets=[_TARGET, _OTHER])


def test_fetch_all_playwright_raises_import_error_without_playwright(monkeypatch):
    from scrapers.playwright_scraper import fetch_all_playwright

    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(ImportError):
        fetch_all_playwright(targets=[_TARGET])
