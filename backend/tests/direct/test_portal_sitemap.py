"""Stream 02: sitemap + JSON-LD collector (offline fixtures)."""

import pytest

from direct.collectors.base import discover_collectors
from direct.collectors.portal_sitemap import (
    SitemapJsonLdCollector, jobposting_from_html, parse_sitemap,
)
from direct.models import Target
from direct.pipeline import run_sweep
from direct.testing import Reply
from tests.direct.test_portal_support import (
    ctx, disallow_robots, fx_text, html_reply, refuse_all, xml_reply,
)

HOST = "jobs.example.test"
SITEMAP = f"https://{HOST}/sitemap.xml"


def tgt(**params):
    base = {"sitemap_url": SITEMAP, "url_include": ["/en/jobs/r-"], "detail_limit": 40}
    base.update(params)
    return Target("Sample Bank", "sitemap_jsonld", params=base)


def run(client, target):
    return SitemapJsonLdCollector().collect(target, client, ctx())


def route_happy(tr):
    tr.add("GET", SITEMAP, xml_reply("sitemap_urlset.xml"))
    tr.add("GET", f"https://{HOST}/en/jobs/r-100/senior-data-engineer/", html_reply("posting_100.html"))
    tr.add("GET", f"https://{HOST}/en/jobs/r-101/staff-ml-engineer/", html_reply("posting_101.html"))
    tr.add("GET", f"https://{HOST}/en/jobs/r-103/ai-engineer/", html_reply("posting_nojsonld.html"))


def test_registered():
    assert any(isinstance(c, SitemapJsonLdCollector) for c in discover_collectors()["sitemap_jsonld"])


def test_happy_filters_locale_slug_and_foreign_host(fake_client):
    route_happy(fake_client.transport)
    res = run(fake_client, tgt())
    assert res.coverage.status == "ok" and res.coverage.count == 3
    assert "slug_filtered=1" in res.coverage.detail  # branch-teller, counted not silent
    urls = {r.url for r in res.roles}
    assert urls == {f"https://{HOST}/en/jobs/r-100/senior-data-engineer/",
                    f"https://{HOST}/en/jobs/r-101/staff-ml-engineer/",   # tracking query stripped
                    f"https://{HOST}/en/jobs/r-103/ai-engineer/"}
    r = next(r for r in res.roles if "r-100" in r.url)
    assert r.title == "Senior Data Engineer & Platform"  # entity-decoded JSON-LD title
    assert r.posted_at == "2026-12-15T00:00:00Z" and r.remote is True
    assert r.location == "FAKETOWN, Testshire, Testland"
    assert (r.comp_min, r.comp_max) == (131000, 171000) and r.extra["comp_source"] == "structured"
    assert r.extra["comp_currency"] == "USD" and r.extra["employer_name"] == "Sample Bank"
    assert "title_from_slug" not in r.extra
    r101 = next(r for r in res.roles if "r-101" in r.url)
    assert r101.title == "Staff ML Engineer" and r101.comp_min is None  # @graph form, no salary stated


def test_page_without_jsonld_keeps_slug_title_and_is_counted(fake_client):
    route_happy(fake_client.transport)
    res = run(fake_client, tgt())
    r = next(r for r in res.roles if "r-103" in r.url)
    assert r.title == "Ai Engineer" and r.extra["title_from_slug"] is True
    assert r.description == "" and r.posted_at is None  # nothing invented
    assert "detail_no_jsonld=1" in res.coverage.detail


def test_detail_cap_emits_slug_roles_and_stays_ok(fake_client):
    route_happy(fake_client.transport)
    res = run(fake_client, tgt(detail_limit=1))
    assert res.coverage.status == "ok" and res.coverage.count == 3
    assert "detail_fetched=1" in res.coverage.detail and "detail_skipped_cap=2" in res.coverage.detail
    fetched = [c.url for c in fake_client.transport.data_calls() if "/jobs/r-" in c.url]
    assert fetched == [f"https://{HOST}/en/jobs/r-100/senior-data-engineer/"]  # newest lastmod first


def test_detail_cache_between_runs(fake_client):
    route_happy(fake_client.transport)
    run(fake_client, tgt())
    before = len(fake_client.transport.data_calls())
    res = run(fake_client, tgt())
    new = fake_client.transport.data_calls()[before:]
    assert [c.url for c in new] == [SITEMAP]  # sitemap re-read, every posting detail served from disk cache
    assert "detail_cached=3" in res.coverage.detail and "detail_no_jsonld=1" in res.coverage.detail  # negative result is remembered too


def test_sitemap_index_children_are_followed(fake_client):
    tr = fake_client.transport
    tr.add("GET", SITEMAP, xml_reply("sitemap_index.xml"))
    tr.add("GET", f"https://{HOST}/sitemap-1.xml", xml_reply("sitemap_child_1.xml"))
    tr.add("GET", f"https://{HOST}/sitemap-2.xml", xml_reply("sitemap_child_2.xml"))
    res = run(fake_client, tgt(url_include=["/job/"], detail_limit=0))
    assert res.coverage.status == "ok" and res.coverage.count == 2 and "sitemaps=3" in res.coverage.detail
    assert {r.title for r in res.roles} == {"Data Engineer", "Ml Engineer"}  # slug-derived: details were off (detail_limit=0)


def test_sitemap_cap_is_partial(fake_client):
    tr = fake_client.transport
    tr.add("GET", SITEMAP, xml_reply("sitemap_index.xml"))
    tr.add("GET", f"https://{HOST}/sitemap-1.xml", xml_reply("sitemap_child_1.xml"))
    res = run(fake_client, tgt(url_include=["/job/"], detail_limit=0, max_sitemaps=2))
    assert res.coverage.status == "error" and "cap_hit" in res.coverage.detail and res.coverage.count == 1


def test_max_urls_is_partial(fake_client):
    route_happy(fake_client.transport)
    res = run(fake_client, tgt(max_urls=2, detail_limit=0))
    assert res.coverage.status == "error" and "cap_hit" in res.coverage.detail and len(res.roles) == 2


def test_empty_sitemap_is_empty(fake_client):
    fake_client.transport.add("GET", SITEMAP, Reply(status=200, text='<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>',
                                                    headers={"Content-Type": "application/xml"}))
    res = run(fake_client, tgt())
    assert res.roles == [] and res.coverage.status == "empty"


def test_403_blocked(fake_client):
    refuse_all(fake_client.transport, HOST, 403)
    res = run(fake_client, tgt())
    assert res.coverage.status == "blocked" and len(fake_client.transport.data_calls()) == 1


def test_429_rate_limited(fake_client):
    refuse_all(fake_client.transport, HOST, 429, **{"Retry-After": "9"})
    assert run(fake_client, tgt()).coverage.status == "rate_limited"


@pytest.mark.parametrize("name,body", [
    ("html", "<html>maintenance</html>"), ("broken", "<urlset><url>"), ("root", "<feed/>"),
])
def test_malformed_sitemap_is_error(fake_client, name, body):
    fake_client.transport.add("GET", SITEMAP, Reply(status=200, text=body, headers={"Content-Type": "application/xml"}))
    res = run(fake_client, tgt())
    assert res.roles == [] and res.coverage.status == "error" and "malformed" in res.coverage.detail


def test_entity_declarations_are_refused(fake_client):
    fake_client.transport.add("GET", SITEMAP, xml_reply("sitemap_malicious.xml"))
    res = run(fake_client, tgt())
    assert res.coverage.status == "error" and "DTD" in res.coverage.detail


def test_robots_disallow_zero_data_requests(fake_client):
    disallow_robots(fake_client.transport, HOST)
    res = run(fake_client, tgt())
    assert res.coverage.status == "robots_disallowed" and fake_client.transport.data_calls() == []


def test_robots_disallowing_postings_only_stops_details(fake_client):
    tr = fake_client.transport
    tr.add("GET", f"https://{HOST}/robots.txt", Reply(status=200, text="User-agent: *\nDisallow: /en/jobs/\n",
                                                      headers={"Content-Type": "text/plain"}))
    tr.add("GET", SITEMAP, xml_reply("sitemap_urlset.xml"))
    res = run(fake_client, tgt())
    assert res.coverage.status == "ok" and "detail_halted=robots_disallowed" in res.coverage.detail
    assert [c.url for c in tr.data_calls()] == [SITEMAP]  # no posting page was requested
    assert all(r.extra.get("title_from_slug") for r in res.roles)


def test_detail_429_halts_details(fake_client):
    tr = fake_client.transport
    tr.add("GET", SITEMAP, xml_reply("sitemap_urlset.xml"))
    tr.add("GET", f"https://{HOST}/en/jobs/*", Reply(status=429, headers={"Retry-After": "5"}, text="slow"))
    res = run(fake_client, tgt())
    assert res.coverage.status == "ok" and "detail_halted=rate_limited" in res.coverage.detail
    assert len({c.url for c in tr.data_calls() if "/jobs/r-" in c.url}) == 1  # only the first posting was tried (client retries it)


@pytest.mark.parametrize("params", [{"sitemap_url": ""}, {"sitemap_url": "http://jobs.example.test/s.xml"},
                                    {"sitemap_url": "https://a b/s.xml"}, {"url_include": ["("]}])
def test_invalid_params_make_no_request(fake_client, params):
    res = run(fake_client, tgt(**params))
    assert res.coverage.status == "error" and fake_client.transport.calls == []


def test_foreign_host_sitemap_children_are_not_followed(fake_client):
    tr = fake_client.transport
    tr.add("GET", SITEMAP, Reply(status=200, headers={"Content-Type": "application/xml"}, text=(
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://elsewhere.test/s.xml</loc></sitemap></sitemapindex>')))
    res = run(fake_client, tgt())
    assert res.coverage.status == "empty" and "skipped_foreign_sitemap" in res.coverage.detail
    assert not tr.calls_to("elsewhere.test")


def test_sweep_integration(tmp_db, fake_client, synthetic_candidate, fixed_now):
    route_happy(fake_client.transport)
    res = run_sweep(tmp_db, [tgt()], [SitemapJsonLdCollector()], [], fake_client, synthetic_candidate, fixed_now)
    assert res.coverage["targets"][0]["status"] == "ok" and res.coverage["summary"]["roles_seen"] == 3


def test_parse_sitemap_helpers():
    kind, rows = parse_sitemap(fx_text("sitemap_urlset.xml"))
    assert kind == "urlset" and rows[0] == (f"https://{HOST}/en/", "2026-12-01T00:00:00Z")
    assert jobposting_from_html("<script type='application/ld+json'>[{\"@type\": [\"Thing\", \"JobPosting\"], \"title\": \"X\"}]</script>")["title"] == "X"
    assert jobposting_from_html("<html></html>") is None


# --- regression: slug-only external_id collided across distinct postings --------

SAME_SLUG_SITEMAP = f"""<?xml version="1.0" encoding="utf-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://{HOST}/en/jobs/r-500/senior-data-engineer/</loc><lastmod>2026-12-16T00:00:00Z</lastmod></url>
  <url><loc>https://{HOST}/en/jobs/r-501/senior-data-engineer/</loc><lastmod>2026-12-16T00:00:00Z</lastmod></url>
</urlset>"""


def _route_same_slug(tr, detail=False):
    tr.add("GET", SITEMAP, Reply(status=200, text=SAME_SLUG_SITEMAP, headers={"Content-Type": "application/xml"}))
    if not detail:
        tr.add("GET", f"https://{HOST}/en/jobs/*", Reply(status=404, text="nope"))


def test_same_slug_distinct_req_ids_get_distinct_external_ids(fake_client):
    _route_same_slug(fake_client.transport)
    res = run(fake_client, tgt(detail_limit=0))
    assert len(res.roles) == 2
    ids = {r.external_id for r in res.roles}
    assert len(ids) == 2, ids


def test_same_slug_postings_both_survive_dedupe_stage(tmp_db, fake_client, synthetic_candidate, fixed_now):
    from direct.stages.dedupe import DedupeStage
    _route_same_slug(fake_client.transport)
    for _ in range(2):  # the stage indexes stored roles, so the collision shows from the second sweep
        res = run_sweep(tmp_db, [tgt(detail_limit=0)], [SitemapJsonLdCollector()], [DedupeStage()],
                        fake_client, synthetic_candidate, fixed_now)
        assert res.coverage["summary"]["roles_seen"] == 2
    rows = tmp_db.execute("SELECT url, status, reasons FROM roles ORDER BY url").fetchall()
    assert len(rows) == 2
    assert not any(r["status"] == "skipped" for r in rows), [dict(r) for r in rows]
