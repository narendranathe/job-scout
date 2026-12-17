"""Every ATS collector against the same behaviour matrix (A1): happy path,
empty board, 404, 429, 403, malformed JSON, timeout, 5xx, robots, missing slug,
and the coverage status each yields.  All offline (FakeTransport)."""

import pytest

from direct.collectors.ats_ashby import AshbyCollector
from direct.collectors.ats_bamboohr import BambooHRCollector
from direct.collectors.ats_greenhouse import GreenhouseCollector
from direct.collectors.ats_lever import LeverCollector
from direct.collectors.ats_smartrecruiters import SmartRecruitersCollector
from direct.collectors.ats_workday import WorkdayCollector
from direct.testing import Reply, timeout_reply
from tests.direct.test_ats_support import ctx, fx, jr, target

WD_URL = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/ext/jobs"

SPECS = {
    "greenhouse": dict(
        make=GreenhouseCollector, target=lambda: target("greenhouse"), method="GET",
        url="https://boards-api.greenhouse.io/v1/boards/acme/jobs*", host="boards-api.greenhouse.io",
        ok=lambda: [jr(fx("greenhouse_board.json"))], empty=lambda: [jr({"jobs": [], "meta": {"total": 0}})],
        expected=3, bad_shape=lambda: [jr({"nope": 1})]),
    "lever": dict(
        make=LeverCollector, target=lambda: target("lever"), method="GET",
        url="https://api.lever.co/v0/postings/acme*", host="api.lever.co",
        ok=lambda: [jr(fx("lever_page1.json")), jr(fx("lever_page2.json")), jr([])],
        empty=lambda: [jr([])], expected=2, bad_shape=lambda: [jr({"not": "a list"})]),
    "ashby": dict(
        make=AshbyCollector, target=lambda: target("ashby"), method="GET",
        url="https://api.ashbyhq.com/posting-api/job-board/acme*", host="api.ashbyhq.com",
        ok=lambda: [jr(fx("ashby_board.json"))], empty=lambda: [jr({"jobs": []})],
        expected=4, bad_shape=lambda: [jr({"jobs": "x"})]),
    "smartrecruiters": dict(
        make=SmartRecruitersCollector, target=lambda: target("smartrecruiters"), method="GET",
        url="https://api.smartrecruiters.com/v1/companies/acme/postings*", host="api.smartrecruiters.com",
        ok=lambda: [jr(fx("smartrecruiters_page1.json")), jr(fx("smartrecruiters_page2.json"))],
        empty=lambda: [jr({"offset": 0, "limit": 100, "totalFound": 0, "content": []})],
        expected=3, bad_shape=lambda: [jr({"content": None})]),
    "bamboohr": dict(
        make=BambooHRCollector, target=lambda: target("bamboohr"), method="GET",
        url="https://acme.bamboohr.com/careers/list", host="acme.bamboohr.com",
        ok=lambda: [jr(fx("bamboohr_list.json"))], empty=lambda: [jr({"meta": {"totalCount": 0}, "result": []})],
        expected=3, bad_shape=lambda: [jr({"result": "x"})]),
    "workday": dict(
        make=lambda: WorkdayCollector(lane_titles=["data engineer"]),
        target=lambda: target("workday", wd_instance="wd5", wd_board="ext"), method="POST",
        url=WD_URL, host="acme.wd5.myworkdayjobs.com",
        ok=lambda: [jr(fx("workday_paypal_list.json"))], empty=lambda: [jr({"total": 0, "jobPostings": []})],
        expected=5, bad_shape=lambda: [jr({"jobPostings": None})]),
}
NAMES = sorted(SPECS)


EXTRA_ROUTES = {
    # detail pages / tenant probes the collector may legitimately make
    "bamboohr": [("GET", "https://acme.bamboohr.com/careers/*/detail", 404)],
    "workday": [("POST", "https://acme.wd*.myworkdayjobs.com/*", 404)],
}


def run(name, client, replies, **target_overrides):
    spec = SPECS[name]
    client.transport.add(spec["method"], spec["url"], *replies)
    for method, pattern, status in EXTRA_ROUTES.get(name, []):
        client.transport.add(method, pattern, Reply(status=status))
    tgt = spec["target"]()
    tgt.params.update(target_overrides)
    return spec["make"]().collect(tgt, client, ctx())


@pytest.mark.parametrize("name", NAMES)
def test_happy_path(name, fake_client):
    res = run(name, fake_client, SPECS[name]["ok"]())
    assert res.coverage.status == "ok", res.coverage.detail
    assert res.coverage.count == SPECS[name]["expected"] == len(res.roles)
    assert res.coverage.http_status == 200
    for role in res.roles:
        assert role.url.startswith("https://") and role.title and role.company == "Acme"
        assert role.ats == name
        assert role.external_id and role.external_id.startswith(f"{name}:acme:")
    assert len({r.url for r in res.roles}) == len(res.roles)


@pytest.mark.parametrize("name", NAMES)
def test_empty_board_is_empty_not_ok(name, fake_client):
    res = run(name, fake_client, SPECS[name]["empty"]())
    assert (res.coverage.status, res.coverage.count, res.roles) == ("empty", 0, [])


@pytest.mark.parametrize("name", NAMES)
def test_404_is_not_found(name, fake_client):
    res = run(name, fake_client, [Reply(status=404)])
    assert res.coverage.status == "not_found" and res.roles == []
    assert res.coverage.http_status == 404


@pytest.mark.parametrize("name", NAMES)
def test_429_is_rate_limited_and_is_not_retried_aggressively(name, fake_client):
    res = run(name, fake_client, [Reply(status=429, headers={"Retry-After": "120"})])
    assert res.coverage.status == "rate_limited"
    # the client's policy: at most 3 attempts, then the host is left alone
    spec = SPECS[name]
    assert len(fake_client.transport.calls_to(spec["host"])) <= 4  # 3 attempts (+ robots.txt)


@pytest.mark.parametrize("name", NAMES)
def test_403_is_blocked(name, fake_client):
    res = run(name, fake_client, [Reply(status=403)])
    assert res.coverage.status == "blocked"
    assert len(fake_client.transport.data_calls()) == 1  # no retry, no workaround


@pytest.mark.parametrize("name", NAMES)
def test_malformed_json_is_error(name, fake_client):
    res = run(name, fake_client, [Reply(status=200, text="<html>not json</html>",
                                         headers={"Content-Type": "application/json"})])
    assert res.coverage.status == "error"
    assert "malformed JSON" in res.coverage.detail or "unexpected" in res.coverage.detail


@pytest.mark.parametrize("name", NAMES)
def test_unexpected_shape_is_error(name, fake_client):
    res = run(name, fake_client, SPECS[name]["bad_shape"]())
    assert res.coverage.status == "error" and res.roles == []


@pytest.mark.parametrize("name", NAMES)
def test_timeout_and_5xx_are_distinct(name, fake_client, tmp_path):
    res = run(name, fake_client, [timeout_reply()])
    assert res.coverage.status == "timeout"


@pytest.mark.parametrize("name", NAMES)
def test_5xx_is_error(name, fake_client):
    res = run(name, fake_client, [Reply(status=503)])
    assert res.coverage.status == "error" and res.coverage.http_status == 503


@pytest.mark.parametrize("name", NAMES)
def test_robots_disallow_means_no_data_request(name, fake_client):
    spec = SPECS[name]
    fake_client.transport.add("GET", f"https://{spec['host']}/robots.txt",
                              Reply(status=200, text="User-agent: *\nDisallow: /\n"))
    res = run(name, fake_client, spec["ok"]())
    assert res.coverage.status == "robots_disallowed"
    assert fake_client.transport.data_calls() == []


@pytest.mark.parametrize("name", NAMES)
def test_missing_slug_is_a_reported_error_without_requests(name, fake_client):
    spec = SPECS[name]
    tgt = spec["target"]()
    tgt.params.pop("slug")
    res = spec["make"]().collect(tgt, fake_client, ctx())
    assert res.coverage.status == "error" and "slug" in res.coverage.detail
    assert fake_client.transport.calls == []


@pytest.mark.parametrize("name", NAMES)
def test_collectors_never_set_first_seen_at(name, fake_client):
    """A6: first_seen_at belongs to the store; collectors neither carry nor invent it."""
    res = run(name, fake_client, SPECS[name]["ok"]())
    for role in res.roles:
        assert "first_seen_at" not in role.to_dict()
        assert "first_seen_at" not in role.extra
        assert role.posted_at is None or role.posted_at.endswith("Z")
