"""The limit on the slow reads of one run, so the scrape job ends in time.

All HTTP is stubbed; no network is used.
"""
from pathlib import Path

import pytest
import yaml

from core import scrape_orchestrator
from core.scrape_orchestrator import run_scrape
from scrapers import details, eightfold, sitemap, utils

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "scrape-and-deploy.yml"
SITE = {"name": "Acme", "ats": "sitemap", "slug": "acme", "page": "jsonld",
        "sitemap": "https://acme.test/sitemap.xml", "posting_path": r"^/job/([^/]+)$"}
BOARD = {"name": "Globex", "ats": "eightfold", "slug": "globex", "max_details": 40,
         "host": "globex.test", "domain": "globex.test"}


class Response:
    def __init__(self, text="", status=200, payload=None):
        self.status_code, self.text, self.headers = status, text, {}
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture
def calls(monkeypatch):
    made = []

    def request(method, url, **kwargs):
        made.append(url)
        if url.endswith("robots.txt"):
            return Response(status=404)
        if url.endswith("sitemap.xml"):
            return Response("<urlset><url><loc>https://acme.test/job/1</loc></url></urlset>")
        rows = [{"id": i, "name": "Data Engineer"} for i in range(10)]
        return Response(payload={"data": {"positions": rows, "count": 20}})

    monkeypatch.setattr(utils.requests, "request", request)
    monkeypatch.setattr(sitemap.time, "sleep", lambda s: None)
    return made


def test_past_the_deadline_no_posting_page_is_requested(calls):
    result = sitemap.fetch({**SITE, "deadline": 0.0})

    assert calls == ["https://acme.test/robots.txt", "https://acme.test/sitemap.xml"]
    assert (result.jobs, result.complete) == ([], False)


def test_past_the_deadline_eightfold_reads_one_page_and_no_description(calls):
    result = eightfold.fetch({**BOARD, "deadline": 0.0})

    assert len(calls) == 1
    assert (len(result.jobs), result.complete) == (10, False)


def test_the_orchestrator_sets_one_deadline_from_the_setting(monkeypatch, db_conn):
    seen = []

    class Scraper:
        @staticmethod
        def fetch(company):
            seen.append(company.get("deadline"))
            return utils.FetchResult([])

    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [dict(SITE), dict(BOARD)])
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS",
                        {"sitemap": Scraper, "eightfold": Scraper})
    monkeypatch.setattr(scrape_orchestrator.time, "monotonic", lambda: 100.0)
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)

    monkeypatch.delenv("SCRAPE_SLOW_SECONDS", raising=False)
    run_scrape(db_conn, mode="all")
    monkeypatch.setenv("SCRAPE_SLOW_SECONDS", "60")
    run_scrape(db_conn, mode="all")

    assert seen == [None, None, 160.0, 160.0]


def test_the_scrape_job_limits_the_slow_reads_below_its_timeout():
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["scrape"]
    step = next(s for s in job["steps"] if "SCRAPE_BROWSER" in (s.get("env") or {}))

    assert step["env"]["SCRAPE_SLOW_SECONDS"] == "1080"
    assert 1080 < job["timeout-minutes"] * 60
