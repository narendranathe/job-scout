"""Descriptions for Workday and Eightfold postings, one request per new posting.

All HTTP is stubbed; no network is used.
"""
import pytest

from core import scrape_orchestrator
from core.scrape_orchestrator import run_scrape
from scrapers import details, eightfold, utils, workday

EF = {"name": "Acme", "ats": "eightfold", "slug": "acme", "tier": 1,
      "host": "acme.eightfold.ai", "domain": "acme.com", "max_details": 40}
WD = {"name": "Globex", "ats": "workday", "slug": "globex", "tier": 1,
      "wd_instance": "wd12", "wd_board": "Careers", "max_details": 40}
TEXT = "<p>Build pipelines with Python, SQL, Spark and Airflow.</p>"


class Response:
    def __init__(self, payload, status=200):
        self.status_code = status
        self.headers = {}
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture
def board(monkeypatch):
    """A board on both APIs: `titles` by id, detail `statuses` by id."""
    class Board:
        titles = {1: "Senior Data Engineer", 2: "Account Executive"}
        statuses: dict = {}
        asked: list = []

    def request(method, url, **kwargs):
        if url.endswith("/api/pcsx/search"):
            rows = [{"id": i, "name": t, "locations": ["Austin, TX, US"]}
                    for i, t in Board.titles.items()]
            start = kwargs["params"]["start"]
            return Response({"data": {"positions": rows[start:start + 10], "count": len(rows)}})
        if url.endswith("/jobs"):
            rows = [{"title": t, "externalPath": f"/job/{i}", "locationsText": "Austin, TX"}
                    for i, t in Board.titles.items()]
            return Response({"jobPostings": rows, "total": len(rows)})
        if url.endswith("/api/pcsx/position_details"):
            pid = int(kwargs["params"]["position_id"])
            payload = {"data": {"jobDescription": TEXT}}
        else:
            assert url.startswith("https://globex.wd12.myworkdayjobs.com/wday/cxs/globex/Careers/job/")
            pid = int(url.rsplit("/", 1)[1])
            payload = {"jobPostingInfo": {"jobDescription": TEXT}}
        assert method == "GET"
        Board.asked.append(pid)
        return Response(payload, Board.statuses.get(pid, 200))

    Board.asked, Board.statuses = [], {}
    monkeypatch.setattr(utils.requests, "request", request)
    monkeypatch.setattr(details.time, "sleep", lambda s: None)
    return Board


@pytest.mark.parametrize("scraper, company", [(eightfold, EF), (workday, WD)])
def test_a_relevant_title_gets_its_description(board, scraper, company):
    result = scraper.fetch(company)

    assert board.asked == [1]
    assert [j["description"] for j in result.jobs] == [TEXT, "Account Executive"]
    assert result.complete is True


@pytest.mark.parametrize("scraper, company", [(eightfold, EF), (workday, WD)])
def test_a_stored_description_is_kept_without_a_request(board, scraper, company):
    first = scraper.fetch(company).jobs[0]
    board.asked.clear()

    job = scraper.fetch({**company, "descriptions": {first["external_id"]: "Stored"}}).jobs[0]

    assert board.asked == [] and job["description"] == "Stored"


def test_without_max_details_no_description_is_requested(board):
    company = {k: v for k, v in WD.items() if k != "max_details"}

    workday.fetch(company)

    assert board.asked == []


def test_detail_requests_are_capped_and_a_failed_one_goes_last(board):
    board.titles = {i: f"Data Engineer {i}" for i in range(1, 5)}
    board.statuses = {1: 500}

    first = eightfold.fetch({**EF, "max_details": 2})
    second = eightfold.fetch({**EF, "max_details": 3, "unread_ids": first.unread})

    assert first.unread == ["eightfold-acme-1"]
    assert board.asked == [1, 2, 2, 3, 4]
    assert first.complete is True and second.complete is True


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_refused_detail_ends_the_detail_requests(board, status):
    board.titles = {i: f"Data Engineer {i}" for i in range(1, 4)}
    board.statuses = {1: status}

    result = eightfold.fetch(EF)

    assert board.asked == [1]
    assert (len(result.jobs), result.complete) == (3, True)


@pytest.mark.parametrize("company, scraper", [(EF, eightfold), (WD, workday)])
def test_the_description_is_stored_once_and_scored(board, monkeypatch, db_conn, company, scraper):
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [company])
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {company["ats"]: scraper})
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)

    run_scrape(db_conn, mode="all")
    stats = run_scrape(db_conn, mode="all")

    assert board.asked == [1]
    assert stats["updated"] == 0
    description, score = db_conn.execute(
        "SELECT description, relevance_score FROM jobs WHERE title = 'Senior Data Engineer'"
    ).fetchone()
    assert description == "Build pipelines with Python, SQL, Spark and Airflow."
    assert score >= 0.30


def test_the_three_companies_read_descriptions():
    from config.companies import COMPANIES

    by_name = {c["name"]: c for c in COMPANIES}
    for name in ("Salesforce", "Morgan Stanley", "Microsoft"):
        assert by_name[name]["max_details"] == 40


@pytest.mark.parametrize("empty", ["<p> </p>", "<div><br></div>", "<p>Data Engineer 1</p>"])
def test_a_description_with_no_text_goes_last_on_the_next_run(monkeypatch, empty):
    """It is not stored as a description, so it must not stay first in line."""
    monkeypatch.setattr(details.time, "sleep", lambda s: None)
    asked = []

    def read(job):
        asked.append(job["external_id"])
        return empty if job["external_id"] == "1" else TEXT

    def jobs():
        return [{"external_id": i, "title": f"Data Engineer {i}", "description": ""}
                for i in ("1", "2")]

    company = {"name": "Acme", "max_details": 1}
    unread = details.add_descriptions(jobs(), company, read)
    details.add_descriptions(jobs(), {**company, "unread_ids": unread}, read)

    assert unread == ["1"]
    assert asked == ["1", "2"]


def test_cleaning_a_cut_description_again_changes_nothing():
    """A stored description is cleaned again on the next run."""
    once = utils.html_to_text("<p>" + "word " * 2000 + "</p>")

    assert utils.html_to_text(once) == once
