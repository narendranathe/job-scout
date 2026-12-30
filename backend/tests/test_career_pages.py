"""Career sites read from their public pages (scrapers/career_pages.py).

Every page here is made up. A fake transport stands in for the network and
records each request, and a fake clock records the waiting between them.
"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests

from core import scrape_orchestrator
from core.scrape_orchestrator import run_scrape
from direct.http import TransportError, TransportResponse
from scrapers import career_pages
from scrapers import utils as scraper_utils
from scrapers.utils import ScrapeError
from storage.db import meta_set, upsert_job

DESHAW = {"name": "D.E. Shaw", "ats": "careers_page", "slug": "deshaw", "tier": 0}
OPTIVER = {"name": "Optiver", "ats": "careers_page", "slug": "optiver", "tier": 1}
STATE_STREET = {"name": "State Street", "ats": "careers_page", "slug": "statestreet", "tier": 3}

DS = "https://www.deshaw.com"
DS_PAGE = DS + "/careers/choose-your-path"
OP = "https://www.optiver.com"
OP_MAP = OP + "/sitemap.xml"
SS = "https://careers.statestreet.com"
SS_INDEX = SS + "/global/en/sitemap_index.xml"

DS_ROBOTS = "User-agent: *\nDisallow: /recruit/\nDisallow: /careers/open-roles\n"
OPEN_ROBOTS = "User-agent: *\nDisallow:\n"
CHALLENGE = "<html><title>Just a moment...</title></html>"


# ---------------------------------------------------------------------------
# A made-up site and clock
# ---------------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Site:
    """address -> body, or (status, body), or (status, body, headers), or an
    exception to raise. An address that is not listed answers 404."""

    def __init__(self, clock, pages=None):
        self.clock = clock
        self.pages = dict(pages or {})
        self.requests = []
        self.times = []

    def request(self, method, url, headers, body, timeout):
        self.requests.append(url)
        self.times.append(self.clock.monotonic())
        page = self.pages.get(url, (404, ""))
        if isinstance(page, BaseException):
            raise page
        if isinstance(page, str):
            page = (200, page)
        status, text, extra = (*page, {})[:3]
        return TransportResponse(status=status, body=text.encode("utf-8"), url=url,
                                 headers={"content-type": "text/html; charset=utf-8", **extra})

    def asked(self, fragment):
        return [u for u in self.requests if fragment in u]


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(career_pages, "time", fake)
    monkeypatch.setattr(career_pages, "_last_request", {})
    return fake


@pytest.fixture
def site(clock, monkeypatch):
    fake = Site(clock)
    monkeypatch.setattr(career_pages, "_transport", lambda: fake)
    return fake


# ---------------------------------------------------------------------------
# Made-up pages
# ---------------------------------------------------------------------------


def _entry(n, title, *, active=True, offices=("New York",)):
    return {
        "id": n, "displayName": title, "office": [{"name": o} for o in offices],
        "data": {
            "id": n, "displayName": title, "jobUrl": f"Made-Up-Role-{n}",
            "activeOnJobsListing": active, "department": {"name": "Systems"},
            "jobDescription": {
                "websiteDescription": "<p>A made-up team.</p>",
                "responsibilitiesHtml": "<ul><li>Build pipelines in Python.</li></ul>",
                "peopleWeAreLookingForStr": "<p>Knows SQL. Pay is $150,000 - $200,000.</p>",
            },
        },
    }


def _deshaw_page(regular, internships=(), internal=(), error=False):
    data = {"props": {"pageProps": {
        "regularJobs": list(regular), "internships": list(internships),
        "internalJobs": list(internal), "jobsFetchingError": error}}}
    return ('<html><a href="/careers/open-roles">All roles</a>'
            '<a href="/recruit/login">Sign in</a>'
            f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>')


def _deshaw(site, *regular, **rest):
    site.pages.update({DS + "/robots.txt": DS_ROBOTS,
                       DS_PAGE: _deshaw_page(regular, **rest)})


def _op_url(name, department="technology", city="amsterdam"):
    return f"{OP}/join-us/jobs/{department}/{city}/{name}/"


def _op_page(title, location="Amsterdam", body="Build Spark pipelines."):
    return f"""<html><head><meta property="og:description" content="A short summary." /></head>
<body><main>
<section aria-label="Page header"><nav><ul><li>Jobs</li></ul></nav></section>
<section><h1 id="t" data-epi-type="title">{title}</h1></section>
<aside class="spacing"><div><p>Level</p><p>Experienced</p></div>
<div><p>Location</p><p>{location}</p></div>
<div><p>Department</p><p>Technology</p></div><a>Apply</a></aside>
<section class="spacing rich-text-section"><section><h2>What you will do</h2></section>
<ul><li>{body}</li></ul></section>
<section data-epi-block-id="9"><h2>Open positions</h2><ul><li>Some Other Role</li></ul></section>
</main></body></html>"""


def _urlset(*urls):
    body = "".join(f"<url><loc>{u}</loc><lastmod>2026-01-02T00:00:00+00:00</lastmod></url>"
                   for u in urls)
    return ('<?xml version="1.0" encoding="utf-8"?>'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>')


def _optiver(site, *names, pages=True):
    """A sitemap listing `names`, each with a readable posting page."""
    site.pages.update({OP + "/robots.txt": OPEN_ROBOTS,
                       OP_MAP: _urlset(*[_op_url(n) for n in names])})
    if pages:
        for name in names:
            site.pages[_op_url(name)] = _op_page(name.replace("-", " ").title())


def _op_id(name, department="technology", city="amsterdam"):
    return f"page-optiver-{department}--{city}--{name}"


def _pages_asked(site):
    return [u for u in site.requests if "/join-us/jobs/" in u]


# ---------------------------------------------------------------------------
# D.E. Shaw: one page carries every posting
# ---------------------------------------------------------------------------


def test_deshaw_reads_active_postings_from_one_page(site):
    _deshaw(site, _entry(1, "Data Engineer", offices=("New York", "London")),
            _entry(2, "Closed Role", active=False),
            internships=[_entry(3, "Data Intern")],
            internal=[_entry(4, "Internal Only")])

    result = career_pages.fetch(DESHAW)

    assert site.requests == [DS + "/robots.txt", DS_PAGE]
    assert result.complete is True and result.total_reported == 2
    assert [j["title"] for j in result.jobs] == ["Data Engineer", "Data Intern"]
    job = result.jobs[0]
    assert job["external_id"] == "page-deshaw-1"
    assert job["url"] == DS + "/careers/made-up-role-1"
    assert (job["company"], job["ats"]) == ("D.E. Shaw", "careers_page")
    assert (job["location"], job["department"]) == ("New York; London", "Systems")
    for words in ("A made-up team.", "Build pipelines in Python.", "Knows SQL."):
        assert words in job["description"]
    assert "<" not in job["description"]
    assert (job["salary_min"], job["salary_max"]) == (150000, 200000)


@pytest.mark.parametrize("page", [
    "<html>no data here</html>",
    '<script id="__NEXT_DATA__" type="application/json">not json</script>',
    '<script id="__NEXT_DATA__" type="application/json">{"props": {}}</script>',
    _deshaw_page([_entry(1, "Data Engineer")], error=True),
    _deshaw_page([]),
    _deshaw_page([_entry(1, "Closed", active=False)]),
])
def test_deshaw_page_without_postings_is_a_failed_read(site, page):
    site.pages.update({DS + "/robots.txt": DS_ROBOTS, DS_PAGE: page})

    with pytest.raises(ScrapeError):
        career_pages.fetch(DESHAW)


def test_deshaw_entry_that_cannot_be_read_makes_the_read_partial(site):
    broken = _entry(2, "Broken")
    del broken["data"]["jobUrl"]
    _deshaw(site, _entry(1, "Data Engineer"), broken)

    result = career_pages.fetch(DESHAW)

    assert [j["external_id"] for j in result.jobs] == ["page-deshaw-1"]
    assert result.complete is False


def test_remote_comes_from_the_place_and_title_not_the_text(site):
    office = _entry(1, "Senior Virtualization Engineer")
    office["data"]["jobDescription"] = {
        "websiteDescription": "Lead our virtualization platform; we coach remotely too."}
    _deshaw(site, office, _entry(2, "Data Engineer", offices=("Remote",)))

    assert [j["is_remote"] for j in career_pages.fetch(DESHAW).jobs] == [False, True]


# ---------------------------------------------------------------------------
# Optiver: a sitemap, then one page per new posting
# ---------------------------------------------------------------------------


def test_optiver_fetches_only_job_posting_pages(site):
    site.pages.update({
        OP + "/robots.txt": OPEN_ROBOTS,
        OP_MAP: _urlset(
            OP + "/", OP + "/join-us/jobs/", OP + "/join-us/jobs/technology/",
            OP + "/join-us/jobs/technology/amsterdam/",
            OP + "/join-us/jobs/events/chicago/open-day/",
            OP + "/insights/a/b/c/",
            "https://elsewhere.test/join-us/jobs/technology/amsterdam/x/",
            _op_url("data-engineer"), _op_url("data-engineer")),
        _op_url("data-engineer"): _op_page("Data Engineer"),
    })

    result = career_pages.fetch(OPTIVER)

    assert site.requests == [OP + "/robots.txt", OP_MAP, _op_url("data-engineer")]
    assert result.complete is True and result.total_reported == 1
    job = result.jobs[0]
    assert job["external_id"] == _op_id("data-engineer")
    assert job["title"] == "Data Engineer"
    assert job["url"] == _op_url("data-engineer")
    assert (job["location"], job["department"]) == ("Amsterdam", "Technology")
    assert "Build Spark pipelines." in job["description"]
    assert "What you will do" in job["description"]
    assert "Some Other Role" not in job["description"]
    assert job["posted_at"] == ""  # the sitemap date is when the site was rebuilt


def test_stored_postings_are_listed_and_not_fetched_again(site):
    _optiver(site, "old-role", "new-role")

    result = career_pages.fetch(OPTIVER, stored={_op_id("old-role"), _op_id("gone-role")})

    assert _pages_asked(site) == [_op_url("new-role")]
    assert result.listed == {_op_id("old-role")}
    assert [j["external_id"] for j in result.jobs] == [_op_id("new-role")]
    assert result.complete is True and result.total_reported == 2


def test_new_pages_are_capped_and_a_capped_read_is_partial(site, monkeypatch):
    monkeypatch.setattr(career_pages, "MAX_NEW_PAGES", 2)
    _optiver(site, "a", "b", "c", "d")

    result = career_pages.fetch(OPTIVER, stored={_op_id("a")})

    assert _pages_asked(site) == [_op_url("b"), _op_url("c")]
    assert result.complete is False
    assert result.total_reported == 4 and result.listed == {_op_id("a")}


def test_the_shipped_cap_is_fifty_pages(site):
    _optiver(site, *[f"role-{n}" for n in range(60)])

    result = career_pages.fetch(OPTIVER)

    assert career_pages.MAX_NEW_PAGES == 50
    assert len(_pages_asked(site)) == 50 and result.complete is False


@pytest.mark.parametrize("page", [(500, ""), (400, ""), TransportError("reset")])
def test_a_page_that_fails_makes_the_read_partial_and_the_rest_is_read(site, page):
    _optiver(site, "a", "b", "c")
    site.pages[_op_url("b")] = page

    result = career_pages.fetch(OPTIVER)

    assert [j["external_id"] for j in result.jobs] == [_op_id("a"), _op_id("c")]
    assert result.complete is False


def test_three_failures_in_a_row_end_the_run(site):
    _optiver(site, "a", "b", "c", "d", "e")
    for name in "bcd":
        site.pages[_op_url(name)] = (500, "")

    result = career_pages.fetch(OPTIVER)

    assert _pages_asked(site) == [_op_url(n) for n in "abcd"]
    assert result.complete is False and len(result.jobs) == 1


@pytest.mark.parametrize("refusal", [
    (401, ""), (403, ""), (429, ""), (200, CHALLENGE), (503, CHALLENGE),
])
def test_a_refusal_on_a_posting_page_ends_the_run(site, refusal):
    _optiver(site, "a", "b", "c")
    site.pages[_op_url("b")] = refusal

    result = career_pages.fetch(OPTIVER)

    assert _pages_asked(site) == [_op_url("a"), _op_url("b")]  # b once, c never
    assert result.complete is False and len(result.jobs) == 1


@pytest.mark.parametrize("answer", [
    (404, ""), (410, ""), (301, "", {"location": OP + "/join-us/jobs/"}),
])
def test_a_posting_that_is_gone_is_left_out_and_the_read_stays_complete(site, answer):
    _optiver(site, "a", "b")
    site.pages[_op_url("b")] = answer
    site.pages[OP + "/join-us/jobs/"] = _op_page("All jobs")

    result = career_pages.fetch(OPTIVER)

    assert [j["external_id"] for j in result.jobs] == [_op_id("a")]
    assert result.complete is True


def test_many_dead_links_make_the_read_partial(site, monkeypatch):
    monkeypatch.setattr(career_pages, "MAX_GONE_PAGES", 1)
    _optiver(site, "a", "b", "c")
    for name in "bc":
        site.pages[_op_url(name)] = (404, "")

    assert career_pages.fetch(OPTIVER).complete is False


# A "not found" page that answers 200 has a heading and text, but no side panel.
_SOFT_404 = _op_page("Page not found").replace("<p>Location</p>", "")


@pytest.mark.parametrize("page", ["<html><h1>Maintenance</h1></html>", "", _SOFT_404])
def test_a_page_that_is_not_a_posting_is_not_stored_and_the_read_is_partial(site, page):
    _optiver(site, "a", "b")
    site.pages[_op_url("b")] = page

    result = career_pages.fetch(OPTIVER)

    assert [j["external_id"] for j in result.jobs] == [_op_id("a")]
    assert result.complete is False


def test_the_summary_is_used_when_a_page_has_no_description_block(site):
    _optiver(site, "a")
    site.pages[_op_url("a")] = _op_page("Data Engineer").replace("rich-text-section", "other")

    result = career_pages.fetch(OPTIVER)

    assert result.jobs[0]["description"] == "A short summary."


@pytest.mark.parametrize("sitemap", [
    _urlset(), _urlset(OP + "/join-us/"), "<html>not a sitemap</html>", "",
])
def test_a_sitemap_without_postings_is_a_failed_read(site, sitemap):
    site.pages.update({OP + "/robots.txt": OPEN_ROBOTS, OP_MAP: sitemap})

    with pytest.raises(ScrapeError):
        career_pages.fetch(OPTIVER)


@pytest.mark.parametrize("answer, status", [
    ((403, ""), 403), ((429, "", {"retry-after": "7"}), 429), ((200, CHALLENGE), 403),
    ((500, ""), 500), ((404, ""), 404), (TransportError("reset"), None),
])
def test_a_sitemap_that_cannot_be_read_is_a_failed_read(site, answer, status):
    site.pages.update({OP + "/robots.txt": OPEN_ROBOTS, OP_MAP: answer})

    with pytest.raises(ScrapeError) as err:
        career_pages.fetch(OPTIVER)

    assert err.value.status == status
    assert site.requests == [OP + "/robots.txt", OP_MAP]
    if status == 429:
        assert err.value.retry_after == 7


# ---------------------------------------------------------------------------
# robots.txt, the never-request paths and the request rate
# ---------------------------------------------------------------------------


def test_robots_is_read_first_and_again_on_every_run(site):
    _optiver(site, "a")

    career_pages.fetch(OPTIVER)
    career_pages.fetch(OPTIVER, stored={_op_id("a")})

    assert site.requests[0] == OP + "/robots.txt"
    assert site.requests.count(OP + "/robots.txt") == 2


def test_a_sitemap_that_robots_disallows_is_not_requested(site):
    _optiver(site, "a")
    site.pages[OP + "/robots.txt"] = "User-agent: *\nDisallow: /sitemap.xml\n"

    with pytest.raises(ScrapeError) as err:
        career_pages.fetch(OPTIVER)

    assert site.requests == [OP + "/robots.txt"]
    assert err.value.status == 403  # not retried by the sweep


def test_a_posting_page_that_robots_disallows_is_not_requested(site):
    _optiver(site, "a", "b")
    site.pages[OP + "/robots.txt"] = "User-agent: *\nDisallow: */amsterdam/b\n"

    result = career_pages.fetch(OPTIVER)

    assert _pages_asked(site) == [_op_url("a")]
    assert result.complete is False


@pytest.mark.parametrize("answer", [
    (401, ""), (403, ""), (429, ""), (500, ""), (200, CHALLENGE), TransportError("reset"),
])
def test_nothing_is_requested_when_robots_cannot_be_read(site, answer):
    _optiver(site, "a")
    site.pages[OP + "/robots.txt"] = answer

    with pytest.raises(ScrapeError):
        career_pages.fetch(OPTIVER)

    assert site.requests == [OP + "/robots.txt"]


def test_a_site_without_a_robots_file_is_read(site):
    _optiver(site, "a")
    del site.pages[OP + "/robots.txt"]  # answers 404

    assert len(career_pages.fetch(OPTIVER).jobs) == 1


@pytest.mark.parametrize("target", [
    "/careers/open-roles", "/careers/open-roles/123", "/recruit/apply", "/Recruit/",
])
def test_never_requested_paths_are_refused_even_when_robots_allows_them(site, target):
    _deshaw(site, _entry(1, "Data Engineer"))
    site.pages[DS + "/robots.txt"] = OPEN_ROBOTS
    site.pages[DS_PAGE] = (302, "", {"location": target})

    with pytest.raises(ScrapeError):
        career_pages.fetch(DESHAW)

    assert site.requests == [DS + "/robots.txt", DS_PAGE]


def test_the_links_on_the_deshaw_page_are_never_followed(site):
    _deshaw(site, _entry(1, "Data Engineer"))

    career_pages.fetch(DESHAW)

    assert not site.asked("/recruit") and not site.asked("/careers/open-roles")
    assert not site.asked("/careers/made-up-role")


@pytest.mark.parametrize("location", [
    "https://apply.deshaw.com/roles", "http://www.deshaw.com/careers/choose-your-path",
])
def test_a_redirect_to_another_host_or_plain_http_is_not_followed(site, location):
    _deshaw(site, _entry(1, "Data Engineer"))
    site.pages[DS_PAGE] = (302, "", {"location": location})

    with pytest.raises(ScrapeError):
        career_pages.fetch(DESHAW)

    assert site.requests == [DS + "/robots.txt", DS_PAGE]


def test_requests_are_at_least_a_second_apart_also_between_runs(site):
    _optiver(site, "a", "b", "c")

    career_pages.fetch(OPTIVER)
    career_pages.fetch(OPTIVER, stored={_op_id(n) for n in "abc"})

    gaps = [later - earlier for earlier, later in zip(site.times, site.times[1:])]
    assert len(site.times) == 7
    assert min(gaps) >= 1.0


def test_an_unknown_source_is_a_failed_read(site):
    with pytest.raises(ScrapeError):
        career_pages.fetch({**OPTIVER, "slug": "nobody"})
    assert site.requests == []


# ---------------------------------------------------------------------------
# Whether pages are left over for a later run
# ---------------------------------------------------------------------------


def test_a_run_that_leaves_pages_for_later_says_so(site, monkeypatch):
    _optiver(site, "a", "b", "c")
    assert career_pages.fetch(OPTIVER).backlog is False

    monkeypatch.setattr(career_pages, "MAX_NEW_PAGES", 2)
    assert career_pages.fetch(OPTIVER).backlog is True

    monkeypatch.setattr(career_pages, "MAX_NEW_PAGES", 50)
    site.pages[_op_url("b")] = (403, "")  # c is never asked for
    assert career_pages.fetch(OPTIVER).backlog is True

    site.pages[_op_url("b")] = (500, "")  # asked for, though it failed
    assert career_pages.fetch(OPTIVER).backlog is False


def test_one_page_leaves_nothing_for_later(site):
    _deshaw(site, _entry(1, "Data Engineer"))

    assert career_pages.fetch(DESHAW).backlog is False


# ---------------------------------------------------------------------------
# State Street: written and tested, not switched on (direct/docs/portals.md)
# ---------------------------------------------------------------------------


def _ss_url(n):
    return f"{SS}/global/en/job/STST{n}/Made-Up-Role-{n}"


def _ss_page(title):
    posting = {"@context": "https://schema.org", "@type": "JobPosting", "title": title,
               "datePosted": "2026-01-02",
               "description": "&lt;p&gt;Build pipelines in Python.&lt;/p&gt;",
               "jobLocation": {"address": {"addressLocality": "Boston",
                                           "addressRegion": "Massachusetts",
                                           "addressCountry": "United States"}}}
    return f'<script type="application/ld+json">{json.dumps(posting)}</script>'


def test_statestreet_reads_a_sitemap_index_and_json_ld(site):
    index = "".join(f"<sitemap><loc>{SS}/global/en/sitemap{n}.xml</loc></sitemap>" for n in (1, 2))
    site.pages.update({
        SS + "/robots.txt": "User-agent: *\nDisallow: */apply\n",
        SS_INDEX: f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{index}</sitemapindex>',
        SS + "/global/en/sitemap1.xml": _urlset(SS + "/global/en/blogarticle/x"),
        SS + "/global/en/sitemap2.xml": _urlset(_ss_url(1), _ss_url(1) + "/apply"),
        _ss_url(1): _ss_page("Data Engineer"),
    })

    result = career_pages.fetch(STATE_STREET)

    assert len(site.requests) == 5 and not site.asked("/apply")
    assert result.complete is True
    job = result.jobs[0]
    assert job["external_id"] == "page-statestreet-STST1"
    assert job["title"] == "Data Engineer"
    assert job["location"] == "Boston, Massachusetts, United States"
    assert job["posted_at"] == "2026-01-02"
    assert job["description"] == "Build pipelines in Python."


def test_statestreet_child_sitemap_that_fails_is_a_failed_read(site):
    index = f"<sitemap><loc>{SS}/global/en/sitemap1.xml</loc></sitemap>"
    site.pages.update({
        SS + "/robots.txt": OPEN_ROBOTS,
        SS_INDEX: f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{index}</sitemapindex>',
        SS + "/global/en/sitemap1.xml": (500, ""),
    })

    with pytest.raises(ScrapeError):
        career_pages.fetch(STATE_STREET)


# ---------------------------------------------------------------------------
# In the sweep: what stays open and what closes
# ---------------------------------------------------------------------------


@pytest.fixture
def sweep(monkeypatch, db_conn, site):
    """One full cycle over `companies`, read from the made-up site."""
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"careers_page": career_pages})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setattr(scrape_orchestrator.time, "sleep", lambda s: None)
    monkeypatch.setattr(scraper_utils.time, "sleep", lambda s: None)
    monkeypatch.setenv("SCRAPE_DELAY", "0")
    monkeypatch.delenv("SCRAPE_BROWSER", raising=False)
    monkeypatch.delenv("SCRAPE_ONLY", raising=False)

    def run(*companies, mode="all"):
        monkeypatch.setattr(scrape_orchestrator, "COMPANIES", list(companies or [OPTIVER]))
        site.requests.clear()
        return run_scrape(db_conn, mode=mode)

    return run


def _rows(conn, company="Optiver"):
    rows = conn.execute("SELECT external_id, is_active, cycles_missing FROM jobs "
                        "WHERE company = ?", (company,)).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def _status(conn, company="Optiver"):
    return conn.execute("SELECT fetch_status, postings_seen FROM company_daily "
                        "WHERE company = ?", (company,)).fetchone()


def test_a_listed_stored_posting_counts_as_seen(sweep, site, db_conn):
    _optiver(site, "a", "b")
    sweep()
    old = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
    db_conn.execute("UPDATE jobs SET last_seen_at = ?, cycles_missing = 1", (old,))
    db_conn.commit()

    stats = sweep()

    assert site.requests == [OP + "/robots.txt", OP_MAP]
    assert _rows(db_conn) == {_op_id("a"): (1, 0), _op_id("b"): (1, 0)}
    assert db_conn.execute("SELECT MIN(last_seen_at) FROM jobs").fetchone()[0] > old
    assert tuple(_status(db_conn)) == ("ok", 2)
    assert (stats["found"], stats["relevant"], stats["new"], stats["closed"]) == (2, 2, 0, 0)


def test_a_posting_the_sitemap_drops_closes_after_two_reads(sweep, site, db_conn):
    _optiver(site, "a", "b")
    sweep()
    _optiver(site, "a")

    sweep()
    assert _rows(db_conn)[_op_id("b")] == (1, 1)
    stats = sweep()

    assert stats["closed"] == 1
    assert _rows(db_conn) == {_op_id("a"): (1, 0), _op_id("b"): (0, 2)}


def test_a_closed_posting_that_returns_is_read_again(sweep, site, db_conn):
    _optiver(site, "a", "b")
    sweep()
    _optiver(site, "a")
    sweep()
    sweep()
    _optiver(site, "a", "b")

    sweep()

    assert _pages_asked(site) == [_op_url("b")]
    assert _rows(db_conn)[_op_id("b")] == (1, 0)


def _break_sitemap(site):
    site.pages[OP_MAP] = (503, "")


def _refuse_sitemap(site):
    site.pages[OP_MAP] = (403, "")


def _empty_sitemap(site):
    site.pages[OP_MAP] = _urlset()


def _fail_a_new_page(site):
    site.pages[OP_MAP] = _urlset(_op_url("a"), _op_url("new"))
    site.pages[_op_url("new")] = (500, "")


def _refuse_a_new_page(site):
    site.pages[OP_MAP] = _urlset(_op_url("a"), _op_url("new"))
    site.pages[_op_url("new")] = (403, "")


def _disallow(site):
    site.pages[OP + "/robots.txt"] = "User-agent: *\nDisallow: /\n"


@pytest.mark.parametrize("breakage, status", [
    (_break_sitemap, "error"), (_refuse_sitemap, "error"), (_empty_sitemap, "error"),
    (_disallow, "error"), (_fail_a_new_page, "partial"), (_refuse_a_new_page, "partial"),
])
def test_a_failed_or_partial_read_closes_nothing(sweep, site, db_conn, breakage, status):
    _optiver(site, "a", "b")
    sweep()
    db_conn.execute("UPDATE jobs SET cycles_missing = 1")
    db_conn.commit()
    breakage(site)

    for _ in range(3):
        stats = sweep()

    assert stats["closed"] == 0
    assert _status(db_conn)["fetch_status"] == status
    assert [row[0] for row in _rows(db_conn).values()] == [1, 1]


def test_a_capped_read_closes_nothing_until_every_page_is_read(sweep, site, db_conn, monkeypatch):
    _optiver(site, "old")
    sweep()
    monkeypatch.setattr(career_pages, "MAX_NEW_PAGES", 2)
    _optiver(site, "a", "b", "c", "d", "e")  # "old" is no longer listed

    first = sweep()
    second = sweep()

    assert first["closed"] == second["closed"] == 0
    assert first["partial_companies"] == second["partial_companies"] == ["Optiver"]
    assert _rows(db_conn)[_op_id("old")] == (1, 0)
    assert len(_rows(db_conn)) == 5

    third = sweep()  # the last new page: a complete read, first miss for "old"
    fourth = sweep()

    assert third["closed"] == 0 and fourth["closed"] == 1
    assert _rows(db_conn)[_op_id("old")] == (0, 2)


def test_rows_the_browser_stored_are_not_kept_alive(sweep, site, db_conn):
    upsert_job(db_conn, {"external_id": "pw-optiver-1", "title": "Data Engineer",
                         "company": "Optiver", "url": _op_url("a"), "ats": "playwright"})
    db_conn.commit()
    _optiver(site, "a")

    sweep()
    assert _pages_asked(site) == [_op_url("a")]
    sweep()

    assert _rows(db_conn) == {"pw-optiver-1": (0, 2), _op_id("a"): (1, 0)}


def test_the_quick_sweep_does_not_read_career_pages(sweep, site, db_conn):
    _optiver(site, "a")

    stats = sweep(OPTIVER, mode="fast")

    assert site.requests == [] and stats["companies"] == 0


def test_the_full_sweep_reads_career_pages(sweep, site, monkeypatch):
    _optiver(site, "a")
    monkeypatch.setattr(scrape_orchestrator, "get_batch", lambda cycle: [OPTIVER])

    stats = sweep(OPTIVER, mode="full")

    assert stats["companies"] == 1 and stats["new"] == 1


# ---------------------------------------------------------------------------
# Which companies are read this way
# ---------------------------------------------------------------------------


def test_optiver_is_read_from_its_career_page():
    from config.companies import COMPANIES
    from core import config
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS

    by_name = {c["name"]: c for c in COMPANIES}
    assert (by_name["Optiver"]["ats"], by_name["Optiver"]["slug"],
            by_name["Optiver"]["tier"]) == ("careers_page", "optiver", 1)
    assert "Optiver" not in {t["name"] for t in PLAYWRIGHT_TARGETS}
    assert "careers_page" in config.ENABLED_ATS
    scrape_orchestrator._load_scrapers()
    assert scrape_orchestrator.SCRAPERS["careers_page"] is career_pages


def test_deshaw_is_not_read_until_its_terms_are_accepted():
    """Its terms bar passing its content on, and the saved database is uploaded
    with each run. Switching this on is an owner's decision."""
    from config.companies import COMPANIES
    from scrapers.playwright_scraper import NOT_COLLECTED

    assert not [c for c in COMPANIES
                if c["ats"] == "careers_page" and c["slug"] == "deshaw"]
    assert "D.E. Shaw" in NOT_COLLECTED


def test_statestreet_is_not_read_from_its_careers_site():
    """Its website terms give no permission to copy. Switching this on is an
    owner's decision; see direct/docs/portals.md."""
    from config.companies import COMPANIES

    assert not [c for c in COMPANIES
                if c["ats"] == "careers_page" and c["slug"] == "statestreet"]


# ---------------------------------------------------------------------------
# The public feed carries no text from these pages
# ---------------------------------------------------------------------------


def test_the_feed_leaves_out_the_text_of_career_page_postings(tmp_db, db_conn):
    from export_data import export

    for ext_id, ats in (("page-1", "careers_page"), ("gh-1", "greenhouse")):
        upsert_job(db_conn, {
            "external_id": ext_id, "title": "Senior Data Engineer", "company": ext_id,
            "description": "Python SQL Spark Airflow. We use MCP.", "url": "https://x.test/1",
            "ats": ats, "relevance_score": 0.9, "matched_skills": ["python"]})
    db_conn.commit()

    jobs = {j["external_id"]: j for j in export(tmp_db, None)["jobs"]}

    assert jobs["page-1"]["description"] == ""
    assert jobs["gh-1"]["description"].startswith("Python SQL")
    # Worked out from the text before it is left out.
    assert jobs["page-1"]["rare_skill_hits"] == jobs["gh-1"]["rare_skill_hits"] != []
    stored = db_conn.execute("SELECT description FROM jobs WHERE external_id = 'page-1'").fetchone()
    assert stored[0].startswith("Python SQL")


# ---------------------------------------------------------------------------
# Alerts: reading the back catalogue is not news
# ---------------------------------------------------------------------------


@pytest.fixture
def alerts_sent(monkeypatch, tmp_db, db_conn):
    """Alerts already on; returns a function that runs them and the messages."""
    import alerts.notifier
    from alerts.scheduled import send_alerts

    messages = []

    def post(url, json=None, **kwargs):
        messages.append(json)
        return SimpleNamespace(status_code=204, headers={})

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(alerts.notifier, "is_dream_job", lambda job: True)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example.test/hook")
    meta_set(db_conn, "alerts_watermark",
             (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    db_conn.commit()

    def send():
        send_alerts(tmp_db)
        return [embed["url"] for m in messages for embed in m.get("embeds", [])]

    return send


def _data_jobs(site, *names):
    """Optiver postings a data engineer would be shown."""
    _optiver(site, *names)
    for name in names:
        site.pages[_op_url(name)] = _op_page(
            f"Senior Data Engineer {name}", location="Remote",
            body=f"Python SQL Spark Kafka Airflow ETL on AWS and Databricks. Team {name}.")


def test_a_backfill_is_not_announced_as_new_roles(sweep, site, alerts_sent, monkeypatch):
    monkeypatch.setattr(career_pages, "MAX_NEW_PAGES", 2)
    _data_jobs(site, "a", "b", "c", "d", "e")

    for _ in range(3):  # two, two, then the last one
        sweep()
        assert alerts_sent() == []

    _data_jobs(site, "a", "b", "c", "d", "e", "f")
    sweep()

    assert alerts_sent() == [_op_url("f")]


def test_a_new_posting_on_a_single_page_is_announced(sweep, site, alerts_sent):
    description = {"websiteDescription": "Python SQL Spark Kafka Airflow ETL on AWS."}
    first, second = _entry(1, "Senior Data Engineer"), _entry(2, "Staff Data Engineer")
    first["data"]["jobDescription"] = second["data"]["jobDescription"] = description
    second["data"]["jobDescription"] = {**description, "responsibilitiesHtml": "Streaming."}
    _deshaw(site, first)
    sweep(DESHAW)
    assert alerts_sent() == []

    _deshaw(site, first, second)
    sweep(DESHAW)

    assert alerts_sent() == [DS + "/careers/made-up-role-2"]
