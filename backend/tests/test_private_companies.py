"""Private companies: read for the owner only, never published.

Their sites allow the job lists to be read but restrict republishing them. They
are read only where COLLECT_PRIVATE is on, and their postings are served only by
the owner's route. Every posting here is made up; no test uses the network.
"""
import json
import lzma
import os
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import jwt as pyjwt
import pytest
import requests
import yaml

from config.companies import COMPANIES
from core import scrape_orchestrator
from core.scrape_orchestrator import run_scrape
from direct.http import TransportResponse
from scrapers import career_pages
from scrapers import playwright_scraper as pw
from scrapers import utils as scraper_utils
from scrapers import workday
from scrapers.utils import FetchResult, ScrapeError
from storage.db import get_conn, get_stats, init_db, meta_get, meta_set, upsert_job

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent

PRIVATE = {"Microsoft", "Morgan Stanley", "D.E. Shaw", "State Street", "Salesforce",
           "Capital One", "Snowflake", "Google"}
# Part of an address that only a private company's reader asks for.
PRIVATE_ADDRESSES = ("apply.careers.microsoft.com", "morganstanley.eightfold.ai",
                     "www.deshaw.com", "careers.statestreet.com", "salesforce.wd12.",
                     "capitalone.wd12.", "/job-board/snowflake")
# Their sites bar automated access or refuse this scraper: none becomes a new
# source, private or not, and each is read exactly as before (or not at all).
BARRED = {
    "PIMCO": "workday", "CrowdStrike": "workday", "NVIDIA": "workday", "Walmart": "workday",
    "Bank of America": "workday", "Disney": "workday", "Amex": "workday", "Target": "workday",
    "Deloitte": "workday", "Adobe": "workday", "Cisco": "workday", "Mastercard": "workday",
    "Snap": "workday", "BNY Mellon": "workday", "Tower Research Capital": "playwright",
    "Two Sigma": "playwright", "Hudson River Trading": "playwright",
    "Citadel Securities": "playwright", "SIG": "playwright",
    "Millennium Management": "playwright", "BlackRock": "playwright", "Apple": "playwright",
    "Amazon": "playwright", "Meta": "playwright", "Goldman Sachs": "playwright",
    "Bloomberg": "playwright", "JP Morgan Chase": "playwright", "Rippling": "playwright",
}

MARK = "zqxprivate"
SECRET = "owner-secret-for-tests"
JWT_SECRET = "private-test-jwt-secret-32-chars-long"


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    for name in ("COLLECT_PRIVATE", "GITHUB_ACTIONS", "SCRAPE_BROWSER", "SCRAPE_ONLY",
                 "API_SECRET", "SUPABASE_JWT_SECRET", "OWNER_EMAIL", "PRIVATE_INTERVAL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SCRAPE_DELAY", "0")


def _collect(monkeypatch):
    monkeypatch.setenv("COLLECT_PRIVATE", "1")


def _private():
    from core import private

    return private


# ---------------------------------------------------------------------------
# Which companies
# ---------------------------------------------------------------------------


def test_the_private_companies_are_the_ones_whose_terms_restrict_publishing():
    assert {c["name"] for c in COMPANIES if c.get("private")} == PRIVATE
    assert all(_private().is_private(name) for name in PRIVATE)
    assert _private().is_private("  microsoft ")
    assert not _private().is_private("Stripe")
    assert not _private().is_private(None)


def test_de_shaw_and_state_street_are_read_from_their_career_pages():
    by_name = {c["name"]: c for c in COMPANIES}
    for name, slug in (("D.E. Shaw", "deshaw"), ("State Street", "statestreet")):
        assert (by_name[name]["ats"], by_name[name]["slug"]) == ("careers_page", slug)
    assert not {"D.E. Shaw", "State Street"} & set(pw.NOT_COLLECTED)


def test_no_company_that_bars_automated_access_gains_a_source():
    by_name = {c["name"]: c for c in COMPANIES}
    assert {name: by_name[name]["ats"] for name in BARRED} == BARRED
    assert not [name for name in BARRED if by_name[name].get("private")]


@pytest.mark.parametrize("value, on", [
    (None, False), ("", False), ("0", False), ("false", False),
    ("1", True), ("true", True), ("YES", True),
])
def test_collecting_private_companies_is_off_unless_switched_on(monkeypatch, value, on):
    if value is not None:
        monkeypatch.setenv("COLLECT_PRIVATE", value)
    assert _private().collect_private() is on


def test_the_scheduled_run_on_github_never_collects_them(monkeypatch):
    """Its logs and saved database are public, whatever its variables say."""
    _collect(monkeypatch)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert _private().collect_private() is False


def test_the_api_server_collects_them_and_no_workflow_does():
    service = yaml.safe_load((REPO / "render.yaml").read_text(encoding="utf-8"))["services"][0]
    [entry] = [e for e in service["envVars"] if e["key"] == "COLLECT_PRIVATE"]
    assert entry["value"] == "1"
    workflows = list((REPO / ".github").rglob("*.y*ml"))
    assert workflows
    assert not [p.name for p in workflows
                if "COLLECT_PRIVATE" in p.read_text(encoding="utf-8")]


# ---------------------------------------------------------------------------
# What is asked
# ---------------------------------------------------------------------------


@pytest.fixture
def web(monkeypatch):
    """The real company list and readers; every address asked is recorded and
    answers 404. The browser targets asked are recorded too."""
    asked, browser = [], []

    def request(method, url, **kwargs):
        asked.append(url)
        return SimpleNamespace(status_code=404, headers={}, json=lambda: {})

    class Transport:
        def request(self, method, url, headers, body, timeout):
            asked.append(url)
            return TransportResponse(status=404, body=b"", url=url, headers={})

    def fetch_browser(target):
        browser.append(target["name"])
        raise ScrapeError("not here", status=404)

    monkeypatch.setattr(scraper_utils.requests, "request", request)
    monkeypatch.setattr(career_pages, "_transport", Transport)
    monkeypatch.setattr(career_pages, "_wait_for_turn", lambda host: None)
    monkeypatch.setattr(pw, "fetch_playwright_company", fetch_browser)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setenv("SCRAPE_BROWSER", "1")
    return SimpleNamespace(asked=asked, browser=browser)


def _private_addresses(asked):
    return [url for url in asked if any(part in url for part in PRIVATE_ADDRESSES)]


@pytest.mark.parametrize("switch", [None, "1"], ids=["off", "on"])
def test_the_normal_cycle_never_asks_a_private_company(web, monkeypatch, db_conn, switch):
    if switch:
        monkeypatch.setenv("COLLECT_PRIVATE", switch)

    run_scrape(db_conn, mode="all")

    assert any("walmart.wd504." in url for url in web.asked)  # public ones are read
    assert _private_addresses(web.asked) == []
    assert "Google" not in web.browser and "Amazon" in web.browser


@pytest.mark.parametrize("on_github", [False, True], ids=["switch off", "on GitHub"])
def test_without_the_switch_the_private_read_asks_nothing(web, monkeypatch, db_conn, on_github):
    if on_github:
        _collect(monkeypatch)
        monkeypatch.setenv("GITHUB_ACTIONS", "true")

    scrape_orchestrator.run_private_scrape(db_conn)

    assert web.asked == [] and web.browser == []


def test_the_private_read_asks_only_the_private_companies(web, monkeypatch, db_conn):
    _collect(monkeypatch)

    stats = scrape_orchestrator.run_private_scrape(db_conn)

    assert web.asked and _private_addresses(web.asked) == web.asked
    for part in PRIVATE_ADDRESSES:
        assert any(part in url for url in web.asked), part
    assert web.browser == ["Google"]
    # State Street's Workday board refuses this scraper: it is not asked at all.
    assert not [url for url in web.asked if "statestreet.wd5." in url]
    assert set(stats["failed_companies"]) == PRIVATE


def test_the_private_read_is_left_out_of_every_public_count(web, monkeypatch, db_conn):
    """No run row, no cycle number: /api/data and /api/health show nothing of it."""
    _collect(monkeypatch)
    meta_set(db_conn, "cycle_counter", "7")
    db_conn.commit()

    scrape_orchestrator.run_private_scrape(db_conn)

    assert db_conn.execute("SELECT COUNT(*) FROM scrape_runs").fetchone()[0] == 0
    assert meta_get(db_conn, "cycle_counter") == "7"


def test_a_private_read_is_limited_to_the_companies_named(web, monkeypatch, db_conn):
    _collect(monkeypatch)
    monkeypatch.setenv("SCRAPE_ONLY", "Snowflake,Stripe")

    scrape_orchestrator.run_private_scrape(db_conn)

    assert web.asked == ["https://api.ashbyhq.com/posting-api/job-board/snowflake"]
    assert web.browser == []


def test_a_private_workday_board_is_read_at_most_a_page_a_second(monkeypatch):
    waits = []
    now = [100.0]

    def request(method, url, **kwargs):
        offset = kwargs["json"]["offset"]
        rows = [{"title": f"Data Engineer {n}", "externalPath": f"/job/R{n}",
                 "locationsText": "Remote"} for n in range(offset, min(offset + 20, 45))]
        return SimpleNamespace(status_code=200, headers={},
                               json=lambda: {"total": 45, "jobPostings": rows})

    def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(scraper_utils.requests, "request", request)
    monkeypatch.setattr(workday, "time", SimpleNamespace(sleep=sleep, monotonic=lambda: now[0]),
                        raising=False)
    company = next(c for c in COMPANIES if c["name"] == "Salesforce")

    assert len(workday.fetch(company).jobs) == 45
    assert len(waits) == 2 and all(w >= 1.0 for w in waits)

    waits.clear()
    workday.fetch({**company, "private": False})
    assert waits == []  # the public boards are read as before


# ---------------------------------------------------------------------------
# What is stored
# ---------------------------------------------------------------------------


def _store(conn, company, ext_id, *, title="Senior Data Engineer", ats="greenhouse",
           description="Python SQL Spark pipelines.", location="Remote", score=0.9, **extra):
    # A recent date, so that the roster routes would count the posting.
    extra.setdefault("posted_at", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"))
    upsert_job(conn, {
        "external_id": ext_id, "title": title, "company": company, "location": location,
        "description": description, "url": f"https://jobs.example.test/{ext_id}",
        "ats": ats, "relevance_score": score, "matched_skills": ["python"], **extra})
    conn.commit()
    return ext_id


def _private_posting(conn, company="Microsoft", ext_id="private-1", **extra):
    fields = {"title": f"Senior Data Engineer {MARK}", "location": f"{MARK} City",
              "description": f"{MARK} pipelines in Python, SQL and Spark.",
              "ats": "eightfold", **extra}
    return _store(conn, company, ext_id, **fields)


def _active(conn, ext_id):
    row = conn.execute("SELECT is_active FROM jobs WHERE external_id = ?", (ext_id,)).fetchone()
    return None if row is None else row[0]


class _Board:
    def __init__(self, outcome):
        self.outcome = outcome

    def fetch(self, company):
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _read_private(monkeypatch, conn, outcome):
    """One private read of a made-up board standing in for Microsoft's."""
    entry = next(c for c in COMPANIES if c["name"] == "Microsoft")
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [entry])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"eightfold": _Board(outcome)})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return scrape_orchestrator.run_private_scrape(conn)


def _board_of(*ids):
    return FetchResult([{"external_id": i, "title": "Data Engineer", "location": "Remote",
                         "url": f"https://jobs.example.test/{i}"} for i in ids])


@pytest.mark.parametrize("outcome", [
    ScrapeError("HTTP 403", status=403), FetchResult([], complete=False),
], ids=["failed", "partial"])
def test_a_failed_or_partial_private_read_closes_nothing(monkeypatch, db_conn, outcome):
    _collect(monkeypatch)
    _read_private(monkeypatch, db_conn, _board_of("m-1", "m-2"))

    for _ in range(3):
        stats = _read_private(monkeypatch, db_conn, outcome)

    assert stats["closed"] == 0
    assert (_active(db_conn, "m-1"), _active(db_conn, "m-2")) == (1, 1)


def test_two_complete_private_reads_close_a_posting_that_left(monkeypatch, db_conn):
    _collect(monkeypatch)
    _read_private(monkeypatch, db_conn, _board_of("m-1", "m-2"))

    for _ in range(2):
        _read_private(monkeypatch, db_conn, _board_of("m-1"))

    assert (_active(db_conn, "m-1"), _active(db_conn, "m-2")) == (1, 0)


def _public_run(monkeypatch, conn):
    """A normal cycle that reads no board."""
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [])
    return run_scrape(conn, mode="all")


def _database_bytes(path):
    return b"".join(Path(p).read_bytes() for p in (path, f"{path}-wal") if os.path.exists(p))


def test_a_public_run_removes_every_trace_of_a_private_company(monkeypatch, tmp_db):
    """The scheduled run uploads this file, so a deleted row must not linger in it."""
    from core import ingest

    with closing(get_conn(tmp_db)) as conn:
        _store(conn, "Acme", "public-1")
        for n, name in enumerate(sorted(PRIVATE)):
            _private_posting(conn, name, f"private-{n}")
            ingest.record_company_day(conn, name, "eightfold", "error", 0, 0, 0,
                                      f"{MARK} could not be read")
        ingest.record_caught_up(conn, "D.E. Shaw")
        conn.execute("INSERT INTO applications (external_id, title, company, status, saved_at, "
                     "updated_at) VALUES ('private-0', 'Kept', 'Capital One', 'applied', 'x', 'x')")
        conn.commit()
        assert MARK.encode() in _database_bytes(tmp_db)

        monkeypatch.setenv("GITHUB_ACTIONS", "true")  # this database is uploaded
        _public_run(monkeypatch, conn)

        assert [r[0] for r in conn.execute("SELECT external_id FROM jobs")] == ["public-1"]
        assert conn.execute("SELECT COUNT(*) FROM company_daily").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'caught_up:%'"
                            ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM jobs_fts WHERE jobs_fts MATCH ?",
                            (MARK,)).fetchone()[0] == 0
        # The owner's own tracker is not a posting and stays.
        assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1

    # The search index keeps word stems, so look for the start of the marker.
    assert MARK[:3].encode() not in _database_bytes(tmp_db).lower()


def test_where_they_are_collected_a_normal_cycle_keeps_them(monkeypatch, db_conn):
    _collect(monkeypatch)
    _private_posting(db_conn)

    _public_run(monkeypatch, db_conn)

    assert _active(db_conn, "private-1") == 1


def test_a_local_run_without_the_switch_keeps_private_postings(monkeypatch, db_conn):
    """Only the scheduled run's database is published. Forgetting the switch on
    the owner's own machine must not delete what was collected there."""
    _private_posting(db_conn)

    _public_run(monkeypatch, db_conn)

    assert _active(db_conn, "private-1") == 1


def test_the_private_read_waits_for_a_busy_database(monkeypatch, tmp_db):
    """The quick cycle can hold the write lock for many seconds on a slow host."""
    from core import scrape_loop

    seen = []
    monkeypatch.setattr(scrape_loop, "DB_PATH", tmp_db)
    monkeypatch.setattr(scrape_loop, "run_private_scrape",
                        lambda conn: seen.append(conn.execute("PRAGMA busy_timeout").fetchone()[0]))

    scrape_loop.run_private_once()

    assert seen == [60000]


# ---------------------------------------------------------------------------
# What is published
# ---------------------------------------------------------------------------


@pytest.fixture
def seeded(tmp_db):
    """One public posting, and a private one that would rank above it."""
    with closing(get_conn(tmp_db)) as conn:
        _store(conn, "Acme", "public-1", score=0.6)
        _private_posting(conn, score=0.99)
        _private_posting(conn, "Google", "private-2", ats="playwright", score=0.98)
    return tmp_db


def _text(value):
    return json.dumps(value, default=str).lower()


def test_the_feed_and_its_counts_leave_private_postings_out(seeded, tmp_path):
    from export_data import export

    out = tmp_path / "api-data.json"
    data = export(seeded, str(out))

    assert MARK not in _text(data) and MARK not in out.read_text(encoding="utf-8").lower()
    assert "Microsoft" not in _text(data) and "microsoft" not in _text(data)
    assert [j["external_id"] for j in data["jobs"]] == ["public-1"]
    assert (data["total_active"], data["stats"]["total_jobs"],
            data["stats"]["companies_tracked"]) == (1, 1, 1)


def test_the_printed_stats_leave_private_postings_out(seeded):
    assert (get_stats(seeded)["total"], get_stats(seeded)["companies"]) == (1, 1)


@pytest.fixture
def server_app(seeded, monkeypatch):
    import core.config
    import server
    from core.state import state
    from routes import roster_routes

    monkeypatch.setattr(core.config, "DB_PATH", seeded)
    for module in ("routes.data_routes", "core.scrape_loop"):
        monkeypatch.setattr(sys.modules[module], "DB_PATH", seeded)
    monkeypatch.setattr(state, "_cached_json", None)
    monkeypatch.setattr(roster_routes, "_cache", {})
    server.app.config["TESTING"] = True
    return server.app


def test_no_anonymous_route_shows_a_private_posting(server_app, monkeypatch):
    from tests.test_route_inventory import PUBLIC

    monkeypatch.setenv("API_SECRET", SECRET)
    client = server_app.test_client()
    answered = {}
    for rule, method in PUBLIC:
        if method == "GET":
            answered[rule] = client.get(rule)

    assert answered["/api/data"].status_code == 200
    for rule, response in answered.items():
        assert MARK not in response.get_data(as_text=True).lower(), rule
    assert answered["/api/stats"].get_json()["total"] == 1
    roster = {c["name"]: c["job_count_30d"]
              for c in answered["/api/companies-roster"].get_json()["companies"]}
    assert (roster["Microsoft"], roster["Google"]) == (0, 0)
    assert [p["location"] for p in answered["/api/locations-roster"].get_json()["locations"]
            ] == ["Remote"]


def test_the_corpus_snapshot_leaves_private_companies_out(seeded, tmp_path):
    from core import ingest
    from storage import corpus

    with closing(get_conn(seeded)) as conn:
        ingest.record_company_day(conn, "Microsoft", "eightfold", "ok", 1, 1, 0)
        ingest.record_company_day(conn, "Acme", "greenhouse", "ok", 1, 1, 0)
        conn.commit()

    manifest = corpus.export_corpus(seeded, str(tmp_path / "out"))

    raw = lzma.decompress((tmp_path / "out" / manifest.asset).read_bytes())
    assert MARK.encode() not in raw.lower() and b"Microsoft" not in raw and b"Google" not in raw
    assert (manifest.postings_total, manifest.companies) == (1, 1)


def test_search_leaves_private_postings_out_unless_asked(seeded):
    from search.derive import derive_pending
    from search.models import SearchRequest
    from search.service import search

    with closing(get_conn(seeded)) as conn:
        derive_pending(conn)
        for request in (SearchRequest(text="data engineer"), SearchRequest(text="")):
            public = search(conn, request)
            assert [r.job.external_id for r in public.results] == ["public-1"]
            assert (public.corpus.postings_active, public.corpus.companies) == (1, 1)
        owner = search(conn, SearchRequest(text="data engineer"), include_private=True)
    assert {r.job.external_id for r in owner.results} == {"public-1", "private-1", "private-2"}


def test_no_alert_carries_a_private_posting(seeded, monkeypatch):
    import alerts.notifier
    from alerts.scheduled import send_alerts

    sent = []
    monkeypatch.setattr(requests, "post", lambda url, json=None, **kw: sent.append(json)
                        or SimpleNamespace(status_code=204, headers={}))
    monkeypatch.setattr(alerts.notifier, "is_dream_job", lambda job: True)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example.test/hook")

    send_alerts(seeded)  # the first message counts the open matches
    with closing(get_conn(seeded)) as conn:
        meta_set(conn, "alerts_watermark",
                 (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
        _store(conn, "Acme", "public-2", title="Staff Data Engineer", description="Other text.")
        _private_posting(conn, "Acme", "public-3", title=f"Lead Data Engineer {MARK}-public",
                         description="A public one, read before.", location="Remote")
        _store(conn, "Acme", "old", title="Data Engineer", description="Old.")
        conn.execute("UPDATE jobs SET first_seen_at = '2020-01-01' WHERE external_id = 'old'")
        conn.commit()
    send_alerts(seeded)

    assert "1 open role matches" in _text(sent[0])
    listed = _text(sent[1])
    assert "public-2" in listed and "private-" not in listed


# ---------------------------------------------------------------------------
# The owner's route
# ---------------------------------------------------------------------------

ROUTE = "/api/private/jobs"
BEARER = {"Authorization": f"Bearer {SECRET}"}


def _jwt(email):
    token = pyjwt.encode({"sub": "u1", "aud": "authenticated", "email": email,
                          "exp": int(time.time()) + 600}, JWT_SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def test_the_private_route_answers_only_the_owner(server_app, monkeypatch):
    client = server_app.test_client()
    monkeypatch.setenv("API_SECRET", SECRET)
    monkeypatch.setenv("SUPABASE_JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("OWNER_EMAIL", "owner@example.com")

    for headers, status in (({}, 401), ({"Authorization": "Bearer wrong"}, 401),
                            (_jwt("someone@example.com"), 403),
                            (_jwt("owner@example.com"), 200), (BEARER, 200)):
        response = client.get(ROUTE, headers=headers)
        assert response.status_code == status, headers
        assert (MARK in response.get_data(as_text=True)) is (status == 200)


def test_a_server_with_no_sign_in_set_up_shows_no_private_posting(server_app):
    """Other routes are open in that state, for local development. This one is not."""
    for headers in ({}, BEARER):
        response = server_app.test_client().get(ROUTE, headers=headers)
        assert response.status_code == 401
        assert MARK not in response.get_data(as_text=True)


def test_a_sign_in_that_names_no_owner_shows_no_private_posting(server_app, monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", JWT_SECRET)

    response = server_app.test_client().get(ROUTE, headers=_jwt("anyone@example.com"))

    assert response.status_code == 403
    assert MARK not in response.get_data(as_text=True)


def test_a_pin_set_by_a_stranger_shows_no_private_posting(server_app, monkeypatch):
    """With sign-in on and no owner named, any account can set the PIN. The
    session it then gets must not open this route."""
    monkeypatch.setenv("API_SECRET", SECRET)
    monkeypatch.setenv("SUPABASE_JWT_SECRET", JWT_SECRET)
    client = server_app.test_client()
    client.post("/api/set-pin", json={"pin": "4821"}, headers=_jwt("anyone@example.com"))
    client.post("/api/login", json={"pin": "4821"})

    response = client.get(ROUTE)

    assert response.status_code in (401, 403)
    assert MARK not in response.get_data(as_text=True)
    assert client.get(ROUTE, headers=BEARER).status_code == 200


def test_the_private_route_lists_by_title_not_by_score(server_app, monkeypatch, seeded):
    monkeypatch.setenv("API_SECRET", SECRET)
    with closing(get_conn(seeded)) as conn:
        _store(conn, "Salesforce", "low", title="Data Engineer", score=0.01, ats="workday")
        _store(conn, "D.E. Shaw", "page", ats="careers_page", description="The posting text.")
        _store(conn, "Salesforce", "other-title", title="Account Executive", score=0.99)
        _store(conn, "Salesforce", "gone", score=0.9)
        conn.execute("UPDATE jobs SET is_active = 0 WHERE external_id = 'gone'")
        conn.commit()

    response = server_app.test_client().get(ROUTE, headers=BEARER)

    body = response.get_json()
    jobs = {j["external_id"]: j for j in body["jobs"]}
    assert set(jobs) == {"private-1", "private-2", "low", "page"}
    assert [j["external_id"] for j in body["jobs"]][0] == "private-1"  # best score first
    assert all(j["private"] is True for j in body["jobs"])
    assert jobs["page"]["description"] == "The posting text."  # the owner's own reading
    assert jobs["private-1"]["content_hash"] and jobs["private-1"]["effective_date"]
    assert jobs["low"]["matched_skills"] == ["python"]
    assert body["total"] == 4 and body["score_rubric"]
    assert "no-store" in response.headers["Cache-Control"]


def test_the_owner_can_track_a_private_job(server_app, monkeypatch, seeded):
    monkeypatch.setenv("API_SECRET", SECRET)
    monkeypatch.setattr(sys.modules["routes.application_routes"]._config, "DB_PATH", seeded)
    client = server_app.test_client()

    saved = client.post("/api/applications", headers=BEARER, json={
        "external_id": "private-1", "title": "T", "company": "Microsoft", "status": "applied"})

    assert saved.status_code == 200
    [row] = client.get("/api/applications", headers=BEARER).get_json()["applications"]
    assert (row["external_id"], row["status"]) == ("private-1", "applied")
    assert row["content_hash"]


# ---------------------------------------------------------------------------
# The server's own slow schedule
# ---------------------------------------------------------------------------


class _Stop(BaseException):
    pass


def test_the_private_read_starts_soon_and_then_waits_six_hours(monkeypatch):
    from core import config, scrape_loop

    waits, reads = [], []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 4:
            raise _Stop

    def read():
        reads.append(len(waits))
        if len(reads) == 2:
            raise RuntimeError("one bad read")

    monkeypatch.setattr(scrape_loop.time, "sleep", sleep)
    monkeypatch.setattr(scrape_loop, "run_private_once", read)

    with pytest.raises(_Stop):
        scrape_loop.bg_private_loop()

    assert config.PRIVATE_INTERVAL == 6 * 3600
    assert waits[0] <= 120 and waits[1:] == [6 * 3600] * 3
    assert reads == [1, 2, 3]  # a failed read does not stop the loop


def test_the_private_read_reports_to_no_public_status(web, monkeypatch, tmp_db):
    from core import scrape_loop
    from core.scrape_status import broker
    from core.state import state

    _collect(monkeypatch)
    monkeypatch.setattr(scrape_loop, "DB_PATH", tmp_db)
    before = (state.total_cycles, state.total_new, state.last_scrape_at, broker.snapshot())

    scrape_loop.run_private_once()

    assert web.asked
    assert (state.total_cycles, state.total_new, state.last_scrape_at,
            broker.snapshot()) == before


def _server_threads(tmp_path, **env):
    """The background threads a real server process starts."""
    code = "import threading, server; print(sorted(t.name for t in threading.enumerate()))"
    keep = {k: v for k, v in os.environ.items()
            if k not in ("PYTEST_CURRENT_TEST", "COLLECT_PRIVATE", "GITHUB_ACTIONS")}
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=60,
        env={**keep, "DB_PATH": str(tmp_path / "server.db"), **env})
    assert done.returncode == 0, done.stderr
    return done.stdout.strip().splitlines()[-1]


def test_the_server_starts_the_private_read_only_when_switched_on(tmp_path):
    assert "bg-private-loop" not in _server_threads(tmp_path)
    started = _server_threads(tmp_path, COLLECT_PRIVATE="1")
    assert "bg-private-loop" in started and "bg-scrape-loop" in started


def test_the_quick_cycle_counts_only_the_companies_it_reads():
    from core import scrape_loop

    assert scrape_loop.count_fast_companies() == len(
        [c for c in COMPANIES if c.get("tier", 3) in (0, 1) and not c.get("private")])


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("switch, reads", [(None, 0), ("1", 1)], ids=["off", "on"])
def test_a_local_scrape_reads_private_companies_only_when_switched_on(
        monkeypatch, tmp_path, switch, reads):
    import main

    if switch:
        monkeypatch.setenv("COLLECT_PRIVATE", switch)
    ran = []
    monkeypatch.setattr(main, "run_scrape", lambda conn, mode: {"cycle": 1})
    monkeypatch.setattr(main, "run_private_scrape", lambda conn: ran.append("private"))
    monkeypatch.setattr(main, "export_json", lambda db, cycle=0: ran.append("export"))
    monkeypatch.setattr(sys, "argv", ["main.py", "--db", str(tmp_path / "local.db")])

    main.main()

    assert ran == ["private"] * reads + ["export"]


def test_the_command_line_scrape_reads_a_named_private_company(web, monkeypatch, tmp_path):
    import cli

    _collect(monkeypatch)
    db = str(tmp_path / "local.db")
    init_db(db)

    assert cli.main(["--db", db, "scrape", "--company", "Snowflake"]) == 0

    assert web.asked == ["https://api.ashbyhq.com/posting-api/job-board/snowflake"]


def test_the_command_line_says_why_a_private_company_was_not_read(web, capsys, tmp_path):
    import cli

    db = str(tmp_path / "local.db")
    init_db(db)

    assert cli.main(["--db", db, "scrape", "--company", "Snowflake"]) == 0

    assert web.asked == []
    assert "COLLECT_PRIVATE" in capsys.readouterr().err
