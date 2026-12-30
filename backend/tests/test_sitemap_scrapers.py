"""D.E. Shaw page data and the sitemap sources (Optiver, State Street).

All HTTP is stubbed; no network is used.
"""
import json

import pytest

from core import config, scrape_orchestrator
from core.scrape_orchestrator import run_scrape
from scrapers import deshaw, sitemap, utils
from scrapers.utils import ScrapeError, fetch_with_retry


class Response:
    def __init__(self, text="", status=200):
        self.status_code = status
        self.headers = {}
        self.text = text


@pytest.fixture
def serve(monkeypatch):
    """Serve {url: Response | exception}; record the calls and the pauses."""
    pages, calls, events = {}, [], []

    def request(method, url, **kwargs):
        assert method == "GET" and kwargs.get("allow_redirects") is False
        calls.append(url)
        events.append(url)
        outcome = pages.get(url, Response("", 404))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(utils.requests, "request", request)
    monkeypatch.setattr(sitemap.time, "sleep", events.append)

    class Serve:
        pass

    s = Serve()
    s.pages, s.calls, s.events = pages, calls, events
    return s


# --- D.E. Shaw ---------------------------------------------------------------

DESHAW = {"name": "D.E. Shaw", "ats": "deshaw", "slug": "deshaw"}


def _job(i, active=True, **extra):
    data = {
        "id": i, "displayName": f"Quant Developer {i}", "jobUrl": f"Quant-Developer-{i}",
        "activeOnJobsListing": active,
        "department": {"name": "Systems"},
        "jobDescription": {"websiteDescription": "Build trading systems.",
                           "responsibilitiesHtml": "<ul><li>Write Python</li></ul>",
                           "peopleWeAreLookingForStr": "Five years of work."},
        "jobMetadata": {"jobLocations": [{"name": "New York"}, {"name": "London"}]},
    }
    data.update(extra)
    return {"id": i, "data": data}


def _next_page(regular, interns, **props):
    data = {"props": {"pageProps": {"regularJobs": regular, "internships": interns,
                                    "jobsFetchingError": False, **props}}}
    return Response('<html><script id="__NEXT_DATA__" type="application/json">'
                    f"{json.dumps(data)}</script></html>")


def test_deshaw_reads_active_jobs_and_internships_with_one_request(serve):
    serve.pages[deshaw.URL] = _next_page([_job(1), _job(2, active=False)], [_job(3)])

    result = deshaw.fetch(DESHAW)

    assert serve.calls == ["https://www.deshaw.com/careers/choose-your-path"]
    assert result.complete is True and result.total_reported == 2
    assert [j["external_id"] for j in result.jobs] == ["deshaw-1", "deshaw-3"]
    job = result.jobs[0]
    assert job["title"] == "Quant Developer 1"
    assert job["url"] == "https://www.deshaw.com/careers/quant-developer-1"
    assert job["location"] == "New York; London"
    assert job["department"] == "Systems"
    assert job["ats"] == "deshaw" and job["company"] == "D.E. Shaw"
    for part in ("Build trading systems.", "Write Python", "Five years of work."):
        assert part in job["description"]


def test_deshaw_an_unreadable_posting_makes_the_read_partial(serve):
    serve.pages[deshaw.URL] = _next_page([_job(1), {"id": 9}], [])

    result = deshaw.fetch(DESHAW)

    assert [j["external_id"] for j in result.jobs] == ["deshaw-1"]
    assert result.complete is False


@pytest.mark.parametrize("response", [
    Response("<html>no data</html>"),
    Response('<script id="__NEXT_DATA__" type="application/json">{broken</script>'),
    _next_page(None, []),
    _next_page([_job(1)], [], jobsFetchingError=True),
    _next_page([], []),
    Response("", 302),
    Response("", 403),
])
def test_deshaw_a_page_it_cannot_read_is_a_failed_read(serve, response):
    serve.pages[deshaw.URL] = response

    with pytest.raises(ScrapeError):
        deshaw.fetch(DESHAW)

    assert serve.calls == [deshaw.URL]


# --- sitemap sources ---------------------------------------------------------

O = "https://www.optiver.com"
S = "https://careers.statestreet.com"


def _company(name, **extra):
    from config.companies import COMPANIES

    return {**next(c for c in COMPANIES if c["name"] == name), **extra}


def _urlset(*locs):
    rows = "".join(f"<url><loc>{loc}</loc><lastmod>2026-12-{day:02d}T00:00:00+00:00</lastmod></url>"
                   for day, loc in enumerate(locs, 1))
    return Response('<?xml version="1.0" encoding="utf-8"?>'
                    f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>')


def _index(*locs):
    rows = "".join(f"<sitemap><loc>{loc}</loc></sitemap>" for loc in locs)
    return Response('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f"{rows}</sitemapindex>")


def _optiver_url(slug):
    return f"{O}/join-us/jobs/technology/amsterdam/{slug}/"


def _optiver_page(title="AI Engineer"):
    def card(label, value):
        return f'<p class="a">{label}</p><p class="b">{value}</p>'

    return Response(
        "<!-- React Component - Components.TitleHeader - Start --><nav>Home</nav>"
        f'<h1 class="x" data-epi-type="title">{title}</h1>'
        + card("Level", "Experienced") + card("Location", "Amsterdam")
        + card("Department", "Technology")
        + "<!-- React Component - Components.RichText - Start -->"
          "<section><h2>WHAT YOU&#x2019;LL DO</h2><p>Build agents.</p></section>"
          "<!-- React Component - Components.RichText - End -->"
          "<!-- React Component - Components.JobsList - Start --><p>SoC Architect</p>"
    )


def _optiver(serve, *slugs):
    serve.pages[f"{O}/robots.txt"] = Response("User-agent: *\nDisallow: /externalContentView/\n")
    urls = [_optiver_url(s) for s in slugs]
    serve.pages[f"{O}/sitemap.xml"] = _urlset(f"{O}/join-us/", f"{O}/join-us/jobs/technology/", *urls)
    for url in urls:
        serve.pages[url] = _optiver_page()
    return urls


def test_optiver_reads_the_sitemap_then_each_posting_page(serve):
    old, new = _optiver(serve, "old-role", "new-role")

    result = sitemap.fetch(_company("Optiver"))

    assert serve.calls == [f"{O}/robots.txt", f"{O}/sitemap.xml", new, old]
    assert (result.complete, result.total_reported, result.listed) == (True, 2, set())
    job = result.jobs[0]
    assert job["external_id"] == "sitemap-optiver-technology/amsterdam/new-role"
    assert (job["title"], job["url"]) == ("AI Engineer", new)
    assert (job["location"], job["department"]) == ("Amsterdam", "Technology")
    assert "Build agents." in job["description"]
    assert "SoC Architect" not in job["description"]
    assert job["ats"] == "sitemap"


def test_at_most_one_request_a_second(serve):
    _optiver(serve, "a", "b")

    sitemap.fetch(_company("Optiver"))

    assert serve.events == [serve.calls[0], 1.0, serve.calls[1], 1.0, serve.calls[2],
                            1.0, serve.calls[3]]


def test_stored_postings_are_listed_and_not_fetched(serve):
    old, new = _optiver(serve, "old-role", "new-role")
    known = {"sitemap-optiver-technology/amsterdam/old-role",
             "sitemap-optiver-technology/amsterdam/gone-role"}

    result = sitemap.fetch(_company("Optiver", known_ids=known))

    assert old not in serve.calls and new in serve.calls
    assert result.listed == {"sitemap-optiver-technology/amsterdam/old-role"}
    assert (result.complete, result.total_reported, len(result.jobs)) == (True, 2, 1)


def test_new_pages_are_capped_and_a_capped_read_is_partial(serve):
    first, second, third = _optiver(serve, "a", "b", "c")

    result = sitemap.fetch(_company("Optiver", max_new=2))

    assert serve.calls[2:] == [third, second]
    assert (len(result.jobs), result.total_reported, result.complete) == (2, 3, False)


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_refused_page_stops_the_requests(serve, status):
    a, b, c = _optiver(serve, "a", "b", "c")
    serve.pages[b] = Response("", status)

    result = sitemap.fetch(_company("Optiver"))

    assert serve.calls[2:] == [c, b]
    assert [j["url"] for j in result.jobs] == [c]
    assert result.complete is False


@pytest.mark.parametrize("response", [
    Response("<html>Just a moment...</html>"),
    Response("", 500),
    Response("", 302),
    ScrapeError("network"),
])
def test_a_page_it_cannot_read_makes_the_read_partial(serve, response):
    a, b = _optiver(serve, "a", "b")
    serve.pages[b] = response

    result = sitemap.fetch(_company("Optiver"))

    assert [j["url"] for j in result.jobs] == [a]
    assert result.complete is False


def test_three_unreadable_pages_in_a_row_stop_the_requests(serve):
    urls = _optiver(serve, "a", "b", "c", "d", "e")
    for url in urls:
        serve.pages[url] = Response("<html></html>")

    result = sitemap.fetch(_company("Optiver"))

    assert len(serve.calls) == 2 + 3
    assert (result.jobs, result.complete) == ([], False)


def test_a_page_that_is_gone_is_left_out_of_a_complete_read(serve):
    a, b = _optiver(serve, "a", "b")
    serve.pages[b] = Response("", 404)

    result = sitemap.fetch(_company("Optiver"))

    assert [j["url"] for j in result.jobs] == [a]
    assert (result.complete, result.total_reported) == (True, 2)


@pytest.mark.parametrize("path, response", [
    ("/robots.txt", Response("", 403)),
    ("/robots.txt", Response("", 500)),
    ("/sitemap.xml", Response("", 403)),
    ("/sitemap.xml", Response("<html>challenge</html>")),
    ("/sitemap.xml", _urlset(f"{O}/about/")),
])
def test_an_unreadable_robots_or_sitemap_is_a_failed_read(serve, path, response):
    _optiver(serve, "a")
    serve.pages[O + path] = response

    with pytest.raises(ScrapeError):
        sitemap.fetch(_company("Optiver"))

    assert serve.calls[-1] == O + path


def test_a_429_keeps_its_status_for_the_retry_logic(serve, monkeypatch):
    _optiver(serve, "a")
    serve.pages[f"{O}/sitemap.xml"] = Response("", 429)
    monkeypatch.setattr(utils.time, "sleep", lambda s: None)

    with pytest.raises(ScrapeError) as error:
        fetch_with_retry(lambda: sitemap.fetch(_company("Optiver")), "Optiver")

    assert error.value.status == 429
    assert serve.calls.count(f"{O}/sitemap.xml") == 3


def test_robots_disallow_stops_before_the_path(serve):
    _optiver(serve, "a")
    serve.pages[f"{O}/robots.txt"] = Response("User-agent: *\nDisallow: /sitemap.xml\n")

    with pytest.raises(ScrapeError):
        sitemap.fetch(_company("Optiver"))

    assert serve.calls == [f"{O}/robots.txt"]


def test_a_disallowed_posting_page_is_not_requested(serve):
    a, b = _optiver(serve, "a", "b")
    serve.pages[f"{O}/robots.txt"] = Response(
        "User-agent: *\nDisallow: /join-us/jobs/technology/amsterdam/b/\n")

    result = sitemap.fetch(_company("Optiver"))

    assert b not in serve.calls
    assert result.complete is False


def test_a_missing_robots_file_allows_the_read(serve):
    _optiver(serve, "a")
    del serve.pages[f"{O}/robots.txt"]

    assert sitemap.fetch(_company("Optiver")).complete is True


def _ss_url(req, slug="Data-Engineer"):
    return f"{S}/global/en/job/STSTGLOBAL{req}EXTERNALENGLOBAL/{slug}"


def _ld_page(**extra):
    posting = {
        "@context": "http://schema.org", "@type": "JobPosting", "title": "Data Engineer",
        "description": "&lt;p&gt;Build pipelines.&lt;/p&gt;", "datePosted": "2026-12-25",
        "jobLocation": {"@type": "Place", "address": {
            "addressLocality": "Boston", "addressRegion": "Massachusetts",
            "addressCountry": "United States"}},
        "occupationalCategory": "Technology", **extra,
    }
    return Response('<script type="application/ld+json">{"@type": "WebPage"}</script>'
                    f'<script type="application/ld+json">{json.dumps(posting)}</script>')


def _state_street(serve):
    maps = [f"{S}/global/en/sitemap1.xml", f"{S}/global/en/sitemap2.xml"]
    urls = [_ss_url("R1"), _ss_url("R2")]
    serve.pages[f"{S}/robots.txt"] = Response("User-agent: *\nDisallow: */apply\n")
    serve.pages[f"{S}/global/en/sitemap_index.xml"] = _index(*maps)
    serve.pages[maps[0]] = _urlset(f"{S}/global/en", urls[0])
    serve.pages[maps[1]] = _urlset(urls[1])
    for url in urls:
        serve.pages[url] = _ld_page()
    return maps, urls


def test_state_street_reads_the_index_and_the_json_ld_of_each_posting(serve):
    maps, urls = _state_street(serve)

    result = sitemap.fetch(_company("State Street"))

    assert serve.calls[:4] == [f"{S}/robots.txt", f"{S}/global/en/sitemap_index.xml", *maps]
    assert sorted(serve.calls[4:]) == urls
    assert (result.complete, result.total_reported) == (True, 2)
    job = next(j for j in result.jobs if j["url"] == urls[0])
    assert job["external_id"] == "sitemap-statestreet-STSTGLOBALR1EXTERNALENGLOBAL"
    assert job["title"] == "Data Engineer"
    assert job["location"] == "Boston, Massachusetts, United States"
    assert job["department"] == "Technology"
    assert job["posted_at"] == "2026-12-25T00:00:00+00:00"
    assert job["ats_published_at"] == job["posted_at"]
    assert "Build pipelines." in job["description"]


def _phenom_page(**extra):
    """A State Street page with an empty ld+json block and the data in phApp.ddo."""
    job = {
        "title": "Gen AI Quality Engineer", "description": "<h2>About</h2><p>Test agents.</p>",
        "category": "Technology", "postedDate": "2026-12-30T00:00:00.000+0000",
        "multi_location": [{"cityState": "Boston, Massachusetts", "country": "United States"},
                           {"cityState": "Bangalore, Karnataka", "country": "India"}],
        **extra,
    }
    ddo = {"jobDetail": {"status": 200, "data": {"job": job}}, "siteConfig": {}}
    return Response('<script type="application/ld+json"></script>'
                    '<script type="application/ld+json">{"@type": "WebPage"}</script>'
                    f"<script>phApp.ddo = {json.dumps(ddo)}; phApp.experimentData = {{}};</script>")


def test_state_street_reads_the_page_data_when_there_is_no_json_ld(serve):
    _, urls = _state_street(serve)
    serve.pages[urls[0]] = _phenom_page()

    result = sitemap.fetch(_company("State Street"))

    assert result.complete is True
    job = next(j for j in result.jobs if j["url"] == urls[0])
    assert job["title"] == "Gen AI Quality Engineer"
    assert job["location"] == ("Boston, Massachusetts, United States; "
                               "Bangalore, Karnataka, India")
    assert job["department"] == "Technology"
    assert job["posted_at"] == "2026-12-30T00:00:00+00:00"
    assert "Test agents." in job["description"]


@pytest.mark.parametrize("page", [
    Response("<script>phApp.ddo = {broken;</script>"),
    Response('<script>phApp.ddo = {"jobDetail": null};</script>'),
    _phenom_page(description=""),
    _phenom_page(title=None),
])
def test_unusable_page_data_keeps_the_read_partial(serve, page):
    _, urls = _state_street(serve)
    serve.pages[urls[0]] = page

    result = sitemap.fetch(_company("State Street"))

    assert [j["url"] for j in result.jobs] == [urls[1]]
    assert result.complete is False


def test_a_failed_child_sitemap_is_a_failed_read(serve):
    maps, _ = _state_street(serve)
    serve.pages[maps[1]] = Response("", 500)

    with pytest.raises(ScrapeError):
        sitemap.fetch(_company("State Street"))


# --- configuration and storage ----------------------------------------------

def test_the_three_companies_are_read_without_a_browser():
    from config.companies import COMPANIES
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS

    by_name = {c["name"]: c for c in COMPANIES}
    assert [(by_name[n]["ats"], by_name[n]["tier"])
            for n in ("D.E. Shaw", "Optiver", "State Street")] == \
        [("deshaw", 0), ("sitemap", 1), ("sitemap", 3)]
    assert {"deshaw", "sitemap"} <= set(config.ENABLED_ATS)
    assert {t["name"] for t in PLAYWRIGHT_TARGETS} & {"D.E. Shaw", "Optiver"} == set()
    scrape_orchestrator._load_scrapers()
    assert scrape_orchestrator.SCRAPERS["deshaw"] is deshaw
    assert scrape_orchestrator.SCRAPERS["sitemap"] is sitemap


def _run(monkeypatch, conn):
    company = _company("Optiver")
    monkeypatch.setattr(scrape_orchestrator, "COMPANIES", [company])
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"sitemap": sitemap})
    monkeypatch.setattr(scrape_orchestrator.time, "sleep", lambda s: None)
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)
    return run_scrape(conn, mode="all")


def test_a_listed_posting_is_not_refetched_or_closed(serve, monkeypatch, db_conn):
    a, b = _optiver(serve, "a", "b")
    _run(monkeypatch, db_conn)
    db_conn.execute("UPDATE jobs SET last_seen_at = '2020-01-01', cycles_missing = 1")
    db_conn.commit()
    serve.calls.clear()

    stats = _run(monkeypatch, db_conn)

    assert serve.calls == [f"{O}/robots.txt", f"{O}/sitemap.xml"]
    assert stats["closed"] == 0 and stats["partial_companies"] == []
    assert [tuple(r) for r in db_conn.execute("SELECT is_active, cycles_missing FROM jobs")] == [(1, 0)] * 2
    assert db_conn.execute("SELECT COUNT(*) FROM jobs WHERE last_seen_at > '2021'").fetchone()[0] == 2
    assert db_conn.execute("SELECT postings_seen FROM company_daily").fetchone()[0] == 2


def test_a_posting_that_leaves_the_sitemap_closes_after_two_reads(serve, monkeypatch, db_conn):
    a, b = _optiver(serve, "a", "b")
    _run(monkeypatch, db_conn)
    serve.pages[f"{O}/sitemap.xml"] = _urlset(a)

    assert _run(monkeypatch, db_conn)["closed"] == 0
    assert _run(monkeypatch, db_conn)["closed"] == 1
    assert db_conn.execute("SELECT url FROM jobs WHERE is_active = 1").fetchall()[0][0] == a

    # Listed again: its page is fetched again and the posting reopens.
    serve.pages[f"{O}/sitemap.xml"] = _urlset(a, b)
    serve.calls.clear()
    _run(monkeypatch, db_conn)
    assert serve.calls[2:] == [b]
    assert db_conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active = 1").fetchone()[0] == 2


def test_a_partial_read_closes_nothing(serve, monkeypatch, db_conn):
    a, b = _optiver(serve, "a", "b")
    _run(monkeypatch, db_conn)
    c = _optiver_url("c")
    serve.pages[f"{O}/sitemap.xml"] = _urlset(a, c)
    serve.pages[c] = Response("", 500)

    for _ in range(3):
        stats = _run(monkeypatch, db_conn)

    assert stats["partial_companies"] == ["Optiver"] and stats["closed"] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active = 1").fetchone()[0] == 2


def test_unreadable_pages_do_not_block_the_pages_behind_them(serve, monkeypatch, db_conn):
    good, c, b, a = _optiver(serve, "good", "c", "b", "a")
    for url in (a, b, c):
        serve.pages[url] = Response("<html></html>")

    first = _run(monkeypatch, db_conn)
    assert serve.calls[2:] == [a, b, c]
    serve.calls.clear()
    second = _run(monkeypatch, db_conn)

    assert serve.calls[2:] == [good, a, b, c]
    assert first["partial_companies"] == second["partial_companies"] == ["Optiver"]
    assert [r[0] for r in db_conn.execute("SELECT url FROM jobs")] == [good]


def test_pages_that_failed_are_retried_in_turn(serve):
    urls = _optiver(serve, "e", "d", "c", "b", "a")
    for url in urls:
        serve.pages[url] = Response("<html></html>")
    e, d, c, b, a = urls

    first = sitemap.fetch(_company("Optiver"))
    assert serve.calls[2:] == [a, b, c]
    serve.calls.clear()
    second = sitemap.fetch(_company("Optiver", unread_ids=first.unread))
    assert serve.calls[2:] == [d, e, a]
    serve.calls.clear()
    sitemap.fetch(_company("Optiver", unread_ids=second.unread))
    assert serve.calls[2:] == [b, c, d]
