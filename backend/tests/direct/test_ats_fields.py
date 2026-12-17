"""Field mapping of the flat ATS collectors: canonical URLs, employer dates,
structured vs text compensation, descriptions, remote flags (A6)."""

import copy

from direct.collectors.ats_ashby import AshbyCollector
from direct.collectors.ats_bamboohr import BambooHRCollector
from direct.collectors.ats_common import annualize, canonical_url, comp_range, html_to_text
from direct.collectors.ats_greenhouse import GreenhouseCollector
from direct.collectors.ats_lever import LeverCollector
from direct.collectors.ats_smartrecruiters import SmartRecruitersCollector
from direct.testing import Reply
from tests.direct.test_ats_support import ctx, fx, jr, target

GH = "https://boards-api.greenhouse.io/v1/boards/acme/jobs*"


# ------------------------------------------------------------------ helpers --

def test_canonical_url_strips_tracking_but_keeps_identity():
    assert canonical_url("https://x.test/careers/job/?gh_jid=77&gh_src=abc&utm_source=li#frag") == \
        "https://x.test/careers/job/?gh_jid=77"
    assert canonical_url("not a url") == "" and canonical_url(None) == ""


def test_html_to_text_handles_escaped_and_plain_html():
    assert html_to_text("&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;ul&gt;&lt;li&gt;one&lt;/li&gt;&lt;/ul&gt;") == \
        "Hello & welcome\n- one"
    assert html_to_text("<style>p{}</style><p>a</p><p>b<br>c</p>") == "a\nb\nc"


def test_annualize_rules():
    assert annualize(50, "per-hour-wage") == 104000
    assert annualize(10000, "per-month-salary") == 120000
    assert annualize(150000, "1 YEAR") == 150000
    assert annualize(60, None) is None  # an unlabelled small number is not a salary
    assert comp_range(200000, 100000, "year") == (100000, 200000)


# --------------------------------------------------------------- greenhouse --

def test_greenhouse_mapping(fake_client):
    fake_client.transport.add("GET", GH, jr(fx("greenhouse_board.json")))
    res = GreenhouseCollector().collect(target("greenhouse"), fake_client, ctx())
    by_title = {r.title: r for r in res.roles}
    deal = by_title["Deal Desk Manager, AMER"]
    assert deal.url.startswith("https://") and "gh_src" not in deal.url
    assert deal.posted_at and deal.posted_at.endswith("Z")  # first_published, UTC normalised
    assert (deal.comp_min, deal.comp_max) == (142000, 185000)
    assert deal.extra["comp_source"] == "structured" and deal.extra["comp_currency"] == "USD"
    assert "<" not in deal.description and "&lt;" not in deal.description and deal.description
    assert deal.external_id.startswith("greenhouse:acme:")
    assert deal.extra["updated_at"]  # updated_at is kept out of posted_at


def test_greenhouse_multi_currency_keeps_first_and_records_all(fake_client):
    fake_client.transport.add("GET", GH, jr(fx("greenhouse_board.json")))
    res = GreenhouseCollector().collect(target("greenhouse"), fake_client, ctx())
    mts = next(r for r in res.roles if r.title.startswith("Member of Technical Staff"))
    assert (mts.comp_min, mts.comp_max) == (180000, 238100) and mts.extra["comp_currency"] == "USD"
    assert [x["currency"] for x in mts.extra["comp_ranges"]] == ["USD", "CAD"]


def test_greenhouse_no_pay_means_no_comp_and_no_posted_date_invention(fake_client):
    board = fx("greenhouse_board.json")
    job = next(j for j in board["jobs"] if j["title"].startswith("Account Executive"))
    job["first_published"] = None
    fake_client.transport.add("GET", GH, jr({"jobs": [job]}))
    role = GreenhouseCollector().collect(target("greenhouse"), fake_client, ctx()).roles[0]
    assert (role.comp_min, role.comp_max, role.posted_at) == (None, None, None)


def test_greenhouse_text_fallback_is_marked(fake_client):
    board = fx("greenhouse_board.json")
    job = copy.deepcopy(board["jobs"][2])
    job["pay_input_ranges"] = []
    job["content"] = "&lt;p&gt;Pay range: $120,000 - $160,000 per year&lt;/p&gt;"
    fake_client.transport.add("GET", GH, jr({"jobs": [job]}))
    role = GreenhouseCollector().collect(target("greenhouse"), fake_client, ctx()).roles[0]
    assert (role.comp_min, role.comp_max) == (120000, 160000) and role.extra["comp_source"] == "text"


def test_greenhouse_skips_invalid_postings_and_counts_them(fake_client):
    board = fx("greenhouse_board.json")
    bad = [{"id": 1, "title": None}, "junk", {"title": "No id"}]
    fake_client.transport.add("GET", GH, jr({"jobs": board["jobs"] + bad}))
    res = GreenhouseCollector().collect(target("greenhouse"), fake_client, ctx())
    assert res.coverage.count == 3 and "skipped_invalid=3" in res.coverage.detail


def test_greenhouse_requests_full_content_and_pay(fake_client):
    fake_client.transport.add("GET", GH, jr({"jobs": []}))
    GreenhouseCollector().collect(target("greenhouse"), fake_client, ctx())
    url = fake_client.transport.data_calls()[0].url
    assert "content=true" in url and "pay_transparency=true" in url


# -------------------------------------------------------------------- lever --

def test_lever_mapping_and_salary_interval(fake_client):
    page = fx("lever_page1.json")
    page[0]["salaryRange"] = {"min": 70, "max": 90, "currency": "USD", "interval": "per-hour-wage"}
    fake_client.transport.add("GET", "https://api.lever.co/v0/postings/acme*", jr(page), jr([]))
    res = LeverCollector().collect(target("lever"), fake_client, ctx())
    role = res.roles[0]
    assert role.url == "https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd"
    assert role.posted_at and role.posted_at.startswith("2026-")  # createdAt epoch ms
    assert (role.comp_min, role.comp_max) == (145600, 187200)
    assert role.extra["comp_source"] == "structured" and role.description
    assert role.remote is False  # workplaceType onsite


def test_lever_eu_region_host(fake_client):
    fake_client.transport.add("GET", "https://api.eu.lever.co/v0/postings/acme*", jr([]))
    res = LeverCollector().collect(target("lever", region="eu"), fake_client, ctx())
    assert res.coverage.status == "empty"


# -------------------------------------------------------------------- ashby --

def test_ashby_structured_comp_and_dates(fake_client):
    fake_client.transport.add("GET", "https://api.ashbyhq.com/posting-api/job-board/acme*", jr(fx("ashby_board.json")))
    res = AshbyCollector().collect(target("ashby"), fake_client, ctx())
    by_title = {r.title: r for r in res.roles}
    am = by_title["Account Executive, Mid Market"]
    assert (am.comp_min, am.comp_max) == (140000, 170000) and am.extra["comp_currency"] == "USD"
    assert am.extra["comp_source"] == "structured"
    assert am.posted_at == "2026-08-26T18:09:24Z"
    inr = by_title["Sales Assist Representative"]
    assert inr.extra["comp_currency"] == "INR" and inr.comp_min == 3575300  # currency is carried, never assumed
    no_comp = by_title["Senior Full-Stack Engineer - Product"]
    assert no_comp.comp_min is None and "comp_source" not in no_comp.extra
    assert no_comp.remote is True
    assert "includeCompensation=true" in fake_client.transport.data_calls()[0].url


def test_ashby_unlisted_are_skipped_and_counted(fake_client):
    board = fx("ashby_board.json")
    board["jobs"][0]["isListed"] = False
    fake_client.transport.add("GET", "https://api.ashbyhq.com/posting-api/job-board/acme*", jr(board))
    res = AshbyCollector().collect(target("ashby"), fake_client, ctx())
    assert res.coverage.count == 3 and "skipped_unlisted=1" in res.coverage.detail


# ----------------------------------------------------------- smartrecruiters --

def test_smartrecruiters_mapping(fake_client):
    fake_client.transport.add("GET", "https://api.smartrecruiters.com/v1/companies/acme/postings*",
                              jr(fx("smartrecruiters_page1.json")), jr(fx("smartrecruiters_page2.json")))
    res = SmartRecruitersCollector().collect(target("smartrecruiters"), fake_client, ctx())
    first = res.roles[0]
    assert first.url == "https://jobs.smartrecruiters.com/acme/7440000000000001"
    assert first.posted_at == "2026-12-11T09:30:00Z" and first.location == "Austin, TX, United States"
    assert first.extra["department"] == "Engineering"
    assert res.roles[1].remote is True


# ----------------------------------------------------------------- bamboohr --

def _bamboo(fake_client, **params):
    fake_client.transport.add("GET", "https://acme.bamboohr.com/careers/list", jr(fx("bamboohr_list.json")))
    fake_client.transport.add("GET", "https://acme.bamboohr.com/careers/101/detail", jr(fx("bamboohr_detail_101.json")))
    fake_client.transport.add("GET", "https://acme.bamboohr.com/careers/*/detail", Reply(status=404))
    return BambooHRCollector().collect(target("bamboohr", **params), fake_client, ctx())


def test_bamboohr_detail_fills_description_date_and_comp(fake_client):
    res = _bamboo(fake_client)
    role = next(r for r in res.roles if r.url.endswith("/careers/101"))
    assert role.posted_at == "2026-12-12T00:00:00Z" and "Design pipelines" in role.description
    assert (role.comp_min, role.comp_max) == (140000, 170000) and role.extra["comp_source"] == "text"
    assert role.location == "Austin, Texas, United States"
    assert next(r for r in res.roles if r.url.endswith("/102")).remote is True
    assert "details_fetched=3" in res.coverage.detail


def test_bamboohr_detail_cap_is_reported(fake_client):
    res = _bamboo(fake_client, detail_cap=1)
    assert res.coverage.status == "ok" and res.coverage.count == 3
    assert "detail_skipped_cap=2" in res.coverage.detail
    assert len([c for c in fake_client.transport.data_calls() if c.path.endswith("/detail")]) == 1


def test_bamboohr_rate_limit_on_detail_stops_details_not_the_list(fake_client):
    fake_client.transport.add("GET", "https://acme.bamboohr.com/careers/list", jr(fx("bamboohr_list.json")))
    fake_client.transport.add("GET", "https://acme.bamboohr.com/careers/*/detail", Reply(status=429))
    res = BambooHRCollector().collect(target("bamboohr"), fake_client, ctx())
    assert res.coverage.status == "ok" and res.coverage.count == 3
    assert "detail_stopped=rate_limited" in res.coverage.detail


def test_bamboohr_retired_tenant_redirect_is_not_found(fake_client):
    fake_client.transport.add("GET", "https://acme.bamboohr.com/careers/list",
                              Reply(status=302, headers={"Location": "https://www.bamboohr.com/"}))
    fake_client.transport.add("GET", "https://www.bamboohr.com/", Reply(status=200, text="<html>marketing</html>"))
    res = BambooHRCollector().collect(target("bamboohr"), fake_client, ctx())
    assert res.coverage.status == "not_found" and "redirected_to=www.bamboohr.com" in res.coverage.detail
