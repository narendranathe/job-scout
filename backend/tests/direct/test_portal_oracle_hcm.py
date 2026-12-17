"""Stream 02: Oracle HCM Candidate Experience collector (offline fixtures)."""

from urllib.parse import parse_qs, urlsplit

import pytest

from direct.collectors.base import discover_collectors
from direct.collectors.portal_oracle_hcm import OracleHcmCollector
from direct.models import Target
from direct.pipeline import run_sweep
from direct.testing import Reply
from tests.direct.test_portal_support import ctx, disallow_robots, json_reply, refuse_all

HOST = "hcm.example.test"
LIST = f"https://{HOST}/hcmRestApi/resources/latest/recruitingCEJobRequisitions[?]*"


def tgt(**params):
    base = {"host": HOST, "site": "CX_TEST", "queries": ["data engineer"]}
    base.update(params)
    return Target("Sample Bank", "oracle_hcm", params=base)


def run(client, target):
    return OracleHcmCollector().collect(target, client, ctx())


def test_registered():
    assert any(isinstance(c, OracleHcmCollector) for c in discover_collectors()["oracle_hcm"])


def test_happy(fake_client):
    fake_client.transport.add("GET", LIST, json_reply("oracle_hcm_list.json"))
    res = run(fake_client, tgt())
    assert res.coverage.status == "ok" and res.coverage.count == 2
    assert "skipped_invalid=1" in res.coverage.detail  # the blank title
    r = {x.external_id: x for x in res.roles}[f"oracle_hcm:{HOST}:9001"]
    assert r.url == f"https://{HOST}/hcmUI/CandidateExperience/en/sites/CX_TEST/job/9001"
    assert r.title == "Senior Data Engineer" and r.posted_at == "2026-12-15T00:00:00Z"
    assert r.location == "Faketown, TL, Testland; Otherville, Testland"  # de-duplicated
    assert r.remote is True and (r.comp_min, r.comp_max) == (140000, 190000)
    assert r.extra["description_is_summary"] is True and r.company == "Sample Bank"
    other = {x.external_id: x for x in res.roles}[f"oracle_hcm:{HOST}:9002"]
    assert other.remote is False and other.description == "" and other.comp_min is None


def test_request_shape(fake_client):
    fake_client.transport.add("GET", LIST, json_reply("oracle_hcm_list.json"))
    run(fake_client, tgt(queries=['data "engineer", x;y'], limit=10))
    call = fake_client.transport.data_calls()[0]
    q = parse_qs(urlsplit(call.url).query)
    assert q["onlyData"] == ["true"]
    finder = q["finder"][0]
    assert finder.startswith("findReqs;siteNumber=CX_TEST,limit=10,offset=0,keyword=")
    assert '"engineer"' not in finder and "," not in finder.split("keyword=", 1)[1].split(",sortBy")[0]  # no injection


def test_empty(fake_client):
    fake_client.transport.add("GET", LIST, json_reply("oracle_hcm_empty.json"))
    res = run(fake_client, tgt())
    assert res.roles == [] and res.coverage.status == "empty"


def test_403_blocked(fake_client):
    refuse_all(fake_client.transport, HOST, 403)
    res = run(fake_client, tgt())
    assert res.coverage.status == "blocked" and len(fake_client.transport.data_calls()) == 1


def test_429_rate_limited(fake_client):
    refuse_all(fake_client.transport, HOST, 429, **{"Retry-After": "3"})
    assert run(fake_client, tgt()).coverage.status == "rate_limited"


@pytest.mark.parametrize("body", [b"<html>outage</html>", b'{"items": "x"}', b'{"foo": 1}', b'{"items":[{"requisitionList":"x"}]}'])
def test_malformed(fake_client, body):
    fake_client.transport.add("GET", LIST, Reply(status=200, body=body, headers={"Content-Type": "application/json"}))
    res = run(fake_client, tgt())
    assert res.roles == [] and res.coverage.status == "error" and "malformed" in res.coverage.detail


def test_302_outage_page_is_not_ok(fake_client):
    """A tenant that redirects every request to an outage page must not look like 'no jobs'."""
    fake_client.transport.add("GET", f"https://{HOST}/robots.txt", Reply(status=302, headers={"Location": "https://x.test/outage"}))
    res = run(fake_client, tgt())
    assert res.coverage.status == "robots_disallowed" and fake_client.transport.data_calls() == []


def test_robots_disallow_zero_data_requests(fake_client):
    disallow_robots(fake_client.transport, HOST)
    res = run(fake_client, tgt())
    assert res.coverage.status == "robots_disallowed" and fake_client.transport.data_calls() == []


def test_pagination_complete_and_cap(fake_client):
    tr = fake_client.transport
    tr.add("GET", LIST, json_reply("oracle_hcm_page1.json"), json_reply("oracle_hcm_page2.json"))
    res = run(fake_client, tgt(limit=2))
    assert res.coverage.status == "ok" and res.coverage.count == 4
    offsets = [parse_qs(urlsplit(c.url).query)["finder"][0] for c in tr.data_calls()]
    assert "offset=0" in offsets[0] and "offset=2" in offsets[1]


def test_pagination_cap_hit_is_partial(fake_client):
    fake_client.transport.add("GET", LIST, json_reply("oracle_hcm_page1.json"), json_reply("oracle_hcm_page2.json"))
    res = run(fake_client, tgt(limit=2, max_pages=1))
    assert res.coverage.status == "error" and "cap_hit" in res.coverage.detail and len(res.roles) == 2


@pytest.mark.parametrize("params", [{"host": "x/y"}, {"site": ""}, {"site": "a b"}, {"lang": "!!"}])
def test_invalid_params_make_no_request(fake_client, params):
    res = run(fake_client, tgt(**params))
    assert res.coverage.status == "error" and fake_client.transport.calls == []


def test_sweep_integration(tmp_db, fake_client, synthetic_candidate, fixed_now):
    fake_client.transport.add("GET", LIST, json_reply("oracle_hcm_list.json"))
    res = run_sweep(tmp_db, [tgt()], [OracleHcmCollector()], [], fake_client, synthetic_candidate, fixed_now)
    assert res.coverage["targets"][0]["status"] == "ok" and res.coverage["summary"]["roles_seen"] == 2
