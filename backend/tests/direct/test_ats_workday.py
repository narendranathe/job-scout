"""Workday CXS collector: mapping, search terms, pagination, caps, tenant migration (A2)."""

import json
from urllib.parse import urlsplit


from direct.collectors import ats_workday
from direct.collectors.ats_workday import INSTANCE_ORDER, MAX_PROBES, WorkdayCollector, posted_estimate
from direct.testing import SYNTHETIC_CANDIDATE, Reply
from tests.direct.test_ats_support import NOW, ctx, fx, jr, target

ACME = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/ext/jobs"


def wd_target(**params):
    params.setdefault("wd_instance", "wd5")
    params.setdefault("wd_board", "ext")
    return target("workday", **params)


def collector(*titles):
    return WorkdayCollector(lane_titles=list(titles) or ["data engineer"])


def posting(n, title=None, path=None):
    return {"title": title or f"Data Engineer {n}", "externalPath": path or f"/job/Remote/Data-Engineer-{n}_R{n:04d}",
            "locationsText": "Remote", "postedOn": "Posted Today", "bulletFields": [f"R{n:04d}"]}


def page(start, count, total):
    return {"total": total, "jobPostings": [posting(i) for i in range(start, start + count)]}


def bodies(client):
    return [c.json for c in client.transport.data_calls() if c.method == "POST"]


# ---------------------------------------------------------------- mapping ---

def test_mapping_of_a_recorded_page(fake_client):
    fake_client.transport.add("POST", ACME, jr(fx("workday_paypal_list.json")))
    res = collector().collect(wd_target(), fake_client, ctx())
    assert (res.coverage.status, res.coverage.count) == ("ok", 5)
    first = res.roles[0]
    assert first.url == "https://acme.wd5.myworkdayjobs.com/ext/job/Tokyo-Tokyo-Prefecture-Japan/Senior-Data-Engineer_R0137022"
    assert first.external_id == "workday:acme:R0137022"
    assert first.posted_at is None  # never invented from "Posted 30 Days Ago"
    assert first.extra["posted_label"] == "Posted 30 Days Ago" and first.extra["posted_estimate"] == "2026-11-16"
    multi = res.roles[1]
    assert multi.location == "2 Locations" and multi.extra["multi_location"] is True
    assert res.roles[4].extra["posted_estimate"] is None  # "30+ Days Ago" has no bound
    assert all(r.description == "" for r in res.roles)  # list responses carry the title only
    assert all(r.extra["wd_host"] == "acme.wd5.myworkdayjobs.com" for r in res.roles)
    assert bodies(fake_client)[0] == {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "data engineer"}


def test_posted_estimate_rules():
    assert posted_estimate("Posted Today", NOW) == "2026-12-16"
    assert posted_estimate("Posted Yesterday", NOW) == "2026-12-15"
    assert posted_estimate("Posted 3 Days Ago", NOW) == "2026-12-13"
    assert posted_estimate("Posted 30+ Days Ago", NOW) is None and posted_estimate("", NOW) is None


def test_invalid_postings_are_skipped_not_fatal(fake_client):
    good = posting(1)
    fake_client.transport.add("POST", ACME, jr({"total": 3, "jobPostings": [good, {"title": None}, {"title": "x", "externalPath": "nope"}]}))
    res = collector().collect(wd_target(), fake_client, ctx())
    assert res.coverage.count == 1


# ----------------------------------------------------------- search terms ---

def test_one_search_per_lane_term_and_roles_are_deduplicated(fake_client):
    fake_client.transport.add("POST", ACME, jr({"total": 2, "jobPostings": [posting(1), posting(2)]}))
    res = collector("data engineer", "ml engineer", "DATA ENGINEER").collect(wd_target(), fake_client, ctx())
    assert [b["searchText"] for b in bodies(fake_client)] == ["data engineer", "ml engineer"]
    assert res.coverage.count == 2 and "terms=2 (constructor)" in res.coverage.detail


def test_terms_come_from_the_candidate_by_default(fake_client, tmp_path, monkeypatch):
    path = tmp_path / "cand.json"
    path.write_text(json.dumps(SYNTHETIC_CANDIDATE))
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(path))
    fake_client.transport.add("POST", ACME, jr({"total": 0, "jobPostings": []}))
    res = WorkdayCollector().collect(wd_target(), fake_client, ctx())
    assert [b["searchText"] for b in bodies(fake_client)] == SYNTHETIC_CANDIDATE["lane_titles"]
    assert "(candidate)" in res.coverage.detail


def test_terms_precedence_flags_then_target_params(fake_client):
    fake_client.transport.add("POST", ACME, jr({"total": 0, "jobPostings": []}))
    WorkdayCollector().collect(wd_target(search_terms=["from params"]), fake_client, ctx(lane_titles=["from flags"]))
    assert bodies(fake_client)[0]["searchText"] == "from flags"
    fake_client.transport.calls.clear()
    WorkdayCollector().collect(wd_target(search_terms=["from params"]), fake_client, ctx())
    assert bodies(fake_client)[0]["searchText"] == "from params"


# ------------------------------------------------------------- pagination ---

def test_pagination_runs_to_the_short_page_even_when_total_is_only_on_page_one(fake_client):
    p1, p2, p3 = page(0, 20, 45), page(20, 20, 0), page(40, 5, 0)  # Workday reports total only at offset 0
    fake_client.transport.add("POST", ACME, jr(p1), jr(p2), jr(p3))
    res = collector().collect(wd_target(), fake_client, ctx())
    assert res.coverage.count == 45 and res.coverage.status == "ok"
    assert [b["offset"] for b in bodies(fake_client)] == [0, 20, 40]
    assert "hits=data engineer:45" in res.coverage.detail


def test_pagination_stops_at_total_without_an_extra_request(fake_client):
    fake_client.transport.add("POST", ACME, jr(page(0, 20, 20)))
    res = collector().collect(wd_target(), fake_client, ctx())
    assert res.coverage.count == 20 and len(bodies(fake_client)) == 1


def test_page_cap_per_term_is_reported(fake_client):
    pages = [jr(page(i * 20, 20, 1000)) for i in range(10)]
    fake_client.transport.add("POST", ACME, *pages)
    res = collector().collect(wd_target(max_pages=3), fake_client, ctx())
    assert res.coverage.count == 60 and len(bodies(fake_client)) == 3
    assert "cap_hit=max_pages=3 term='data engineer' fetched=60 total=1000" in res.coverage.detail
    assert res.coverage.status == "ok"  # top-N by relevance is the design, not a failure


def test_request_cap_per_target_is_reported_and_stops_all_terms(fake_client):
    fake_client.transport.add("POST", ACME, jr(page(0, 20, 1000)), jr(page(20, 20, 1000)), jr(page(40, 20, 1000)))
    res = collector("a", "b", "c").collect(wd_target(max_requests=2, max_pages=50), fake_client, ctx())
    assert len(bodies(fake_client)) == 2
    assert "cap_hit=max_requests=2" in res.coverage.detail


# --------------------------------------------------------- politeness -------

def test_429_midway_returns_partial_roles_with_rate_limited_and_stops(fake_client):
    fake_client.transport.add("POST", ACME, jr(page(0, 20, 100)), Reply(status=429, headers={"Retry-After": "300"}))
    res = collector("a", "b").collect(wd_target(), fake_client, ctx())
    assert res.coverage.status == "rate_limited" and len(res.roles) == 20
    assert "stopped=rate_limited" in res.coverage.detail
    assert all(b["searchText"] == "a" for b in bodies(fake_client))  # term b never attempted


def test_challenge_page_is_blocked_and_not_retried(fake_client):
    fake_client.transport.add("POST", ACME, Reply(status=429, text="<html>Just a moment...</html>"))
    res = collector().collect(wd_target(), fake_client, ctx())
    assert res.coverage.status == "rate_limited"
    assert len(bodies(fake_client)) == 1


def test_server_error_on_configured_tenant_is_an_error_not_a_migration(fake_client):
    fake_client.transport.add("POST", ACME, Reply(status=503))
    fake_client.transport.add("POST", "https://acme.wd*.myworkdayjobs.com/*", Reply(status=404))
    res = collector().collect(wd_target(), fake_client, ctx())
    assert res.coverage.status == "error"
    assert {urlsplit(c.url).netloc for c in fake_client.transport.data_calls()} == {"acme.wd5.myworkdayjobs.com"}


def test_second_term_failing_marks_the_run_error_but_keeps_roles(fake_client):
    fake_client.transport.add("POST", ACME, jr(page(0, 3, 3)), Reply(status=500))
    res = collector("a", "b").collect(wd_target(), fake_client, ctx())
    assert res.coverage.status == "error" and len(res.roles) == 3
    assert "term_error=term='b'" in res.coverage.detail


# ---------------------------------------------------- tenant migration (A2) --

WM = {"slug": "walmart", "wd_board": "WalmartExternal", "wd_instance": "wd1"}


def wm_url(inst):
    return f"https://walmart.{inst}.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal/jobs"


def route_migration(client, real="wd504"):
    for inst in ("wd1", "wd3", "wd5", "wd12", "wd103", "wd501", "wd504"):
        if inst == real:
            client.transport.add("POST", wm_url(inst), jr(fx("workday_walmart_wd504_list.json")))
        else:
            client.transport.add("POST", wm_url(inst), Reply(status=422, json={"errorCode": "HTTP_422"}))


def probe_hosts(client):
    configured = "walmart.wd1.myworkdayjobs.com"
    return [urlsplit(c.url).netloc for c in client.transport.data_calls() if urlsplit(c.url).netloc != configured]


def test_migration_wd1_422_to_wd504_yields_roles_and_tenant_migrated(fake_client):
    route_migration(fake_client)
    res = collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    cov = res.coverage
    assert cov.status == "tenant_migrated" and cov.count == len(res.roles) == 3
    assert cov.tenant_used == "walmart.wd504.myworkdayjobs.com"
    assert "tenant_migrated=from=wd1 to=wd504" in cov.detail
    assert all(r.url.startswith("https://walmart.wd504.myworkdayjobs.com/WalmartExternal/job/") for r in res.roles)
    probes = probe_hosts(fake_client)  # every data request that did not go to the configured wd1 host
    assert probes == [f"walmart.{i}.myworkdayjobs.com" for i in ("wd5", "wd3", "wd501", "wd504")]
    assert len(probes) <= MAX_PROBES  # at most 4 extra probes


def test_probe_budget_is_asserted_even_when_nothing_answers(fake_client):
    route_migration(fake_client, real="wd103")  # the 6th candidate: beyond the per-run budget
    res = collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    assert res.coverage.status == "not_found" and res.roles == []
    probes = [h for h in probe_hosts(fake_client)]
    assert len(probes) == MAX_PROBES == 4
    assert "probe_cap=max=4 untried=2" in res.coverage.detail


def test_probe_rotation_reaches_the_rest_on_the_next_run(fake_client):
    route_migration(fake_client, real="wd103")
    first = collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    assert first.coverage.status == "not_found"
    fake_client.transport.calls.clear()
    second = collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    assert second.coverage.status == "tenant_migrated"
    assert len(probe_hosts(fake_client)) <= MAX_PROBES
    assert "to=wd103" in second.coverage.detail


def test_discovered_instance_is_cached_and_reported_every_run(fake_client):
    route_migration(fake_client)
    collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    fake_client.transport.calls.clear()
    again = collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    hosts = [urlsplit(c.url).netloc for c in fake_client.transport.data_calls()]
    assert hosts == ["walmart.wd504.myworkdayjobs.com"]  # straight to the cached tenant, no probing
    assert again.coverage.status == "tenant_migrated"  # the config is still stale -> keep alarming
    assert "from=wd1 to=wd504" in again.coverage.detail


def test_cache_is_dropped_when_the_config_is_corrected(fake_client):
    route_migration(fake_client)
    collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    fixed = dict(WM, wd_instance="wd504")
    res = collector().collect(target("workday", company="Walmart", **fixed), fake_client, ctx())
    assert res.coverage.status == "ok" and res.coverage.tenant_used is None


def test_redirect_to_another_host_is_followed_as_a_probe_hint(fake_client):
    fake_client.transport.add("POST", wm_url("wd1"), Reply(status=302, headers={"Location": "https://walmart.wd504.myworkdayjobs.com/en-US/WalmartExternal"}))
    fake_client.transport.add("GET", "https://walmart.wd504.myworkdayjobs.com/en-US/WalmartExternal", Reply(status=200, text="<html>landing</html>"))
    fake_client.transport.add("POST", wm_url("wd504"), jr(fx("workday_walmart_wd504_list.json")))
    res = collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    assert res.coverage.status == "tenant_migrated" and "to=wd504" in res.coverage.detail
    posts = [c for c in fake_client.transport.data_calls() if c.method == "POST"]
    assert len(posts) == 2  # the configured POST + exactly one probe (the redirect target)


def test_429_while_probing_stops_probing(fake_client):
    fake_client.transport.add("POST", wm_url("wd1"), Reply(status=422))
    fake_client.transport.add("POST", wm_url("wd5"), Reply(status=429))
    res = collector().collect(target("workday", company="Walmart", **WM), fake_client, ctx())
    assert res.coverage.status == "rate_limited"
    assert len(probe_hosts(fake_client)) <= 3  # no hammering after the first 429 (the client retries <= 3x)


def test_host_param_overrides_slug_and_instance(fake_client):
    fake_client.transport.add("POST", "https://careers.example.test/wday/cxs/acme/ext/jobs", jr({"total": 0, "jobPostings": []}))
    res = collector().collect(wd_target(host="careers.example.test"), fake_client, ctx())
    assert res.coverage.status == "empty"


def test_instance_order_is_the_documented_set():
    assert set(INSTANCE_ORDER) == {"wd1", "wd3", "wd5", "wd12", "wd103", "wd501", "wd504"}
    assert ats_workday.instance_of("walmart.wd504.myworkdayjobs.com") == "wd504"
