"""Stream 02: Eightfold collector (offline fixtures, both public APIs)."""

import pytest

from direct.collectors.base import discover_collectors
from direct.collectors.portal_eightfold import EightfoldCollector
from direct.models import Target
from direct.pipeline import run_sweep
from direct.testing import Reply
from tests.direct.test_portal_support import (
    ctx, disallow_robots, fx_text, json_reply, refuse_all,
)

HOST = "careers.example.test"
V2_LIST = f"https://{HOST}/api/apply/v2/jobs[?]*"  # [?] = a literal ? in an fnmatch glob
V2_DETAIL = f"https://{HOST}/api/apply/v2/jobs/"
PCSX_LIST = f"https://{HOST}/api/pcsx/search[?]*"
PCSX_DETAIL = f"https://{HOST}/api/pcsx/position_details[?]*"


def tgt(api="apply_v2", **params):
    base = {"host": HOST, "domain": "example.test", "api": api, "queries": ["data engineer"], "detail_limit": 30}
    base.update(params)
    return Target("Example Corp", "eightfold", params=base)


def route_v2(tr):
    tr.add("GET", V2_LIST, json_reply("eightfold_apply_v2_list.json"))
    for pid in (1001, 1002, 1003):
        tr.add("GET", f"{V2_DETAIL}{pid}[?]*", json_reply(f"eightfold_apply_v2_detail_{pid}.json"))


def run(tr_client, target):
    return EightfoldCollector().collect(target, tr_client, ctx())


def test_registered_under_eightfold():
    assert any(isinstance(c, EightfoldCollector) for c in discover_collectors()["eightfold"])


def test_happy_apply_v2(fake_client):
    route_v2(fake_client.transport)
    res = run(fake_client, tgt())
    assert res.coverage.status == "ok" and res.coverage.count == 3
    assert "skipped_invalid=2" in res.coverage.detail
    roles = {r.url: r for r in res.roles}
    r1 = roles[f"https://{HOST}/careers/job/1001"]
    assert r1.company == "Example Corp" and r1.ats == "eightfold"
    assert r1.title == "Senior Data Engineer, Platform" and r1.remote is True
    assert r1.posted_at == "2026-11-30T00:53:20Z"  # t_create, never invented
    assert (r1.comp_min, r1.comp_max) == (150000, 210000) and r1.extra["comp_source"] == "text"
    assert "fakeskill-a" in r1.description
    assert r1.external_id == f"eightfold:{HOST}:1001"
    r2 = roles[f"https://{HOST}/careers/job/1002"]
    assert r2.location == "Faketown, Testland; Otherville, Testland" and r2.remote is False
    assert r2.comp_min is None  # an hourly range is not an annual comp
    r3 = roles[f"https://{HOST}/careers/job/1003"]
    assert r3.posted_at is None and r3.remote is None  # missing dates stay None


def test_happy_pcsx(fake_client):
    tr = fake_client.transport
    tr.add("GET", PCSX_LIST, json_reply("eightfold_pcsx_list.json"))
    tr.add("GET", PCSX_DETAIL, Reply(status=200, body=b"{}", headers={"Content-Type": "application/json"}))
    res = run(fake_client, tgt("pcsx", sort_by="timestamp"))
    assert res.coverage.status == "ok" and res.coverage.count == 2
    by_id = {r.external_id: r for r in res.roles}
    assert by_id[f"eightfold:{HOST}:2001"].posted_at == "2026-12-12T18:26:40Z"  # postedTs
    assert by_id[f"eightfold:{HOST}:2002"].remote is True
    search = [c for c in tr.data_calls() if "/api/pcsx/search" in c.url][0]
    assert "sort_by=timestamp" in search.url and "domain=example.test" in search.url
    assert not any("/api/apply" in c.url for c in tr.data_calls())  # never the other API


def test_pcsx_detail_fills_description_and_comp(fake_client):
    tr = fake_client.transport
    tr.add("GET", PCSX_LIST, json_reply("eightfold_pcsx_list.json"))
    tr.add("GET", f"https://{HOST}/api/pcsx/position_details[?]position_id=2001*", json_reply("eightfold_pcsx_detail_2001.json"))
    tr.add("GET", f"https://{HOST}/api/pcsx/position_details[?]position_id=2002*", json_reply("eightfold_pcsx_detail_2002.json"))
    res = run(fake_client, tgt("pcsx"))
    r = next(r for r in res.roles if r.external_id.endswith(":2001"))
    assert (r.comp_min, r.comp_max) == (120000, 180000) and "warehouse" in r.description
    assert r.content_hash  # refreshed with the description


@pytest.mark.parametrize("api,pattern,name", [
    ("apply_v2", V2_LIST, "eightfold_apply_v2_empty.json"),
    ("pcsx", PCSX_LIST, "eightfold_pcsx_empty.json"),
])
def test_empty_is_empty_not_ok(fake_client, api, pattern, name):
    fake_client.transport.add("GET", pattern, json_reply(name))
    res = run(fake_client, tgt(api))
    assert res.roles == [] and res.coverage.status == "empty"


def test_403_is_blocked_without_fallback_to_other_api(fake_client):
    refuse_all(fake_client.transport, HOST, 403)
    res = run(fake_client, tgt("apply_v2"))
    assert res.roles == [] and res.coverage.status == "blocked" and res.coverage.http_status == 403
    assert len(fake_client.transport.data_calls()) == 1  # one refusal, nothing else tried
    assert not any("pcsx" in c.url for c in fake_client.transport.calls)


def test_429_is_rate_limited_and_stops(fake_client):
    refuse_all(fake_client.transport, HOST, 429, **{"Retry-After": "7"})
    res = run(fake_client, tgt(queries=["data engineer", "ai engineer"]))
    assert res.coverage.status == "rate_limited"
    assert not any("ai+engineer" in c.url for c in fake_client.transport.calls)  # second query never sent


@pytest.mark.parametrize("body", [b"<html>nope</html>", b'{"positions": "x"}', b'{"foo": 1}', b"[]"])
def test_malformed_is_error(fake_client, body):
    fake_client.transport.add("GET", V2_LIST, Reply(status=200, body=body, headers={"Content-Type": "application/json"}))
    res = run(fake_client, tgt())
    assert res.roles == [] and res.coverage.status == "error" and "malformed" in res.coverage.detail


def test_robots_disallow_sends_zero_data_requests(fake_client):
    disallow_robots(fake_client.transport, HOST)
    res = run(fake_client, tgt())
    assert res.coverage.status == "robots_disallowed"
    assert fake_client.transport.data_calls() == []


def test_not_found_is_not_found(fake_client):
    refuse_all(fake_client.transport, HOST, 404)
    assert run(fake_client, tgt()).coverage.status == "not_found"


def test_cap_hit_is_partial_never_ok(fake_client):
    pages = [
        {"positions": [{"id": 1, "name": "Data Engineer A"}, {"id": 2, "name": "Data Engineer B"}], "count": 6},
        {"positions": [{"id": 3, "name": "Data Engineer C"}, {"id": 4, "name": "Data Engineer D"}], "count": 6},
    ]
    fake_client.transport.add("GET", V2_LIST, *[Reply(status=200, json=p) for p in pages])
    res = run(fake_client, tgt(max_pages=2, detail_limit=0))
    assert res.coverage.status == "error" and "cap_hit" in res.coverage.detail
    assert len(res.roles) == 4  # what was found is still returned


def test_failure_mid_pagination_keeps_roles_but_not_ok(fake_client):
    fake_client.transport.add("GET", V2_LIST,
                              Reply(status=200, json={"positions": [{"id": 1, "name": "Data Engineer A"}], "count": 9}),
                              Reply(status=403, text="no"))
    res = run(fake_client, tgt(detail_limit=0))
    assert res.coverage.status == "blocked" and [r.title for r in res.roles] == ["Data Engineer A"]


def test_multiple_queries_dedupe_by_id(fake_client):
    fake_client.transport.add("GET", V2_LIST, json_reply("eightfold_apply_v2_list.json"))
    res = run(fake_client, tgt(queries=["data engineer", "ml engineer"], detail_limit=0))
    assert res.coverage.count == 3 and "queries=2" in res.coverage.detail


def test_details_are_cached_between_runs(fake_client):
    tr = fake_client.transport
    route_v2(tr)
    run(fake_client, tgt())
    first = len([c for c in tr.data_calls() if "/api/apply/v2/jobs/" in c.url])
    assert first == 3
    res = run(fake_client, tgt())
    second = len([c for c in tr.data_calls() if "/api/apply/v2/jobs/" in c.url])
    assert second == first  # no new detail request: cached by content marker
    assert "detail_cached=3" in res.coverage.detail
    assert any("fakeskill-a" in r.description for r in res.roles)


def test_detail_limit_is_reported_not_silent(fake_client):
    route_v2(fake_client.transport)
    res = run(fake_client, tgt(detail_limit=1))
    assert "detail_fetched=1" in res.coverage.detail and "detail_skipped_cap=2" in res.coverage.detail
    assert res.coverage.status == "ok"  # missing descriptions do not make the list partial


def test_detail_429_halts_detail_fetching_only(fake_client):
    tr = fake_client.transport
    tr.add("GET", V2_LIST, json_reply("eightfold_apply_v2_list.json"))
    tr.add("GET", f"{V2_DETAIL}*", Reply(status=429, headers={"Retry-After": "5"}, text="slow down"))
    res = run(fake_client, tgt())
    assert res.coverage.status == "ok" and res.coverage.count == 3
    assert "detail_halted=rate_limited" in res.coverage.detail
    assert len([c for c in tr.data_calls() if "/api/apply/v2/jobs/" in c.url]) <= 3


@pytest.mark.parametrize("params", [
    {"host": ""}, {"host": "https://x.test"}, {"host": "a.test/evil"}, {"domain": ""}, {"api": "graphql"},
])
def test_invalid_params_are_error_with_zero_requests(fake_client, params):
    res = run(fake_client, tgt(**params))
    assert res.coverage.status == "error" and "invalid_params" in res.coverage.detail
    assert fake_client.transport.calls == []


def test_inside_a_sweep_company_matches_and_first_seen_is_kept(tmp_db, fake_client, synthetic_candidate, fixed_now):
    route_v2(fake_client.transport)
    target = tgt()
    res = run_sweep(tmp_db, [target], {"eightfold": [EightfoldCollector()]}, [], fake_client, synthetic_candidate, fixed_now)
    assert res.coverage["targets"][0]["status"] == "ok"
    assert res.coverage["summary"]["roles_seen"] == 3
    assert "collect.company_rewritten" not in (res.cut_counts or {})


def test_sample_text_fixtures_have_no_real_company_data():
    text = fx_text("eightfold_apply_v2_list.json") + fx_text("eightfold_pcsx_list.json")
    assert "example.test" in text and "netflix" not in text.lower() and "microsoft" not in text.lower()
