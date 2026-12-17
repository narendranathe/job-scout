"""stages/detail_fetch.py (order 15): only surviving Workday roles, capped, cached (A3)."""

import json


from direct import store
from direct.collectors.ats_workday import WorkdayCollector
from direct.models import NormalizedRole, PipelineRole
from direct.pipeline import run_sweep
from direct.stages.base import StageContext, discover_stages
from direct.stages.detail_fetch import DEFAULT_CAP, DetailFetchStage, resolve_cap
from direct.testing import Reply
from tests.direct.test_ats_support import NOW, ctx, fx, jr, target

HOST = "acme.wd5.myworkdayjobs.com"
DETAIL = f"https://{HOST}/wday/cxs/acme/ext/job/*"


def posting(n):
    return {"title": f"Data Engineer {n}", "externalPath": f"/job/Remote/Data-Engineer-{n}_R{n:04d}",
            "locationsText": "2 Locations", "postedOn": "Posted Today", "bulletFields": [f"R{n:04d}"]}


def wd_roles(client, n):
    client.transport.add("POST", f"https://{HOST}/wday/cxs/acme/ext/jobs",
                         jr({"total": n, "jobPostings": [posting(i) for i in range(1, n + 1)]}))
    tgt = target("workday", wd_instance="wd5", wd_board="ext")
    res = WorkdayCollector(lane_titles=["data engineer"]).collect(tgt, client, ctx())
    client.transport.calls.clear()
    return res.roles


def prs(roles, **kw):
    return [PipelineRole(r, is_new=True, **kw) for r in roles]


def stage_ctx(conn, client, candidate, **run_flags):
    return StageContext(conn=conn, candidate=candidate, client=client, now=NOW, run_flags=dict(run_flags))


def detail_calls(client):
    return [c for c in client.transport.data_calls() if c.method == "GET"]


def test_stage_is_discovered_at_the_reserved_order():
    stage = next(s for s in discover_stages() if s.name == "detail_fetch")
    assert stage.order == 15


def test_only_surviving_workday_roles_are_fetched(tmp_db, fake_client, synthetic_candidate):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    survivor, knocked, described = prs(wd_roles(fake_client, 3))
    knocked.set_verdict("KNOCKOUT", 0.0, stage="knockouts_title", rule="reject_term", detail="title")
    described.role.description = "already stored"
    other = PipelineRole(NormalizedRole(url="https://boards.example.test/1", company="Acme", title="Data Engineer",
                                        ats="greenhouse"), is_new=True)
    ctx_ = stage_ctx(tmp_db, fake_client, synthetic_candidate)
    out = DetailFetchStage().apply(ctx_, [survivor, knocked, described, other])
    assert len(out) == 4
    calls = detail_calls(fake_client)
    assert [c.path for c in calls] == ["/wday/cxs/acme/ext/job/Remote/Data-Engineer-1_R0001"]
    assert survivor.description.startswith("About the role") and "&amp;" not in survivor.description
    assert (knocked.description, described.description, other.description) == ("", "already stored", "")
    assert ctx_.cut_counts["detail_fetch.fetched"] == 1


def test_detail_fills_date_location_comp_and_hash(tmp_db, fake_client, synthetic_candidate):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    (pr,) = prs(wd_roles(fake_client, 1))
    before = pr.role.content_hash
    DetailFetchStage().apply(stage_ctx(tmp_db, fake_client, synthetic_candidate), [pr])
    role = pr.role
    assert role.posted_at == "2026-12-10T00:00:00Z"  # the employer startDate, not an estimate
    assert role.location == "San Jose, California, United States of America; New York City, New York, United States of America"
    assert (role.comp_min, role.comp_max) == (150000, 190000) and role.extra["comp_source"] == "text"
    assert role.content_hash != before  # description is part of the hash now
    assert role.extra["detail_fetched"] is True


def test_cap_is_respected_and_reported(tmp_db, fake_client, synthetic_candidate):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    roles = prs(wd_roles(fake_client, 5))
    ctx_ = stage_ctx(tmp_db, fake_client, synthetic_candidate, detail_fetch_cap=2)
    DetailFetchStage().apply(ctx_, roles)
    assert len(detail_calls(fake_client)) == 2
    assert ctx_.cut_counts["detail_fetch.skipped_cap"] == 3
    assert ctx_.run_flags["detail_fetch.skipped_cap"] == 3
    assert sum(1 for p in roles if p.flags.get("detail_fetch") == "skipped_cap") == 3
    assert any("cap 2 reached; 3 workday role(s)" in d for d in ctx_.degraded)


def test_new_roles_are_fetched_first_when_the_cap_bites(tmp_db, fake_client, synthetic_candidate):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    roles = prs(wd_roles(fake_client, 3))
    roles[0].is_new = False
    DetailFetchStage().apply(stage_ctx(tmp_db, fake_client, synthetic_candidate, detail_fetch_cap=2), roles)
    assert roles[0].flags.get("detail_fetch") == "skipped_cap" and roles[1].description and roles[2].description


def test_cap_defaults_to_150_and_honours_env_and_flags(tmp_db, fake_client, synthetic_candidate, monkeypatch):
    ctx_ = stage_ctx(tmp_db, fake_client, synthetic_candidate)
    assert resolve_cap(ctx_) == DEFAULT_CAP == 150
    monkeypatch.setenv("DIRECT_DETAIL_FETCH_CAP", "7")
    assert resolve_cap(ctx_) == 7
    assert resolve_cap(stage_ctx(tmp_db, fake_client, synthetic_candidate, detail_fetch_cap=3)) == 3
    monkeypatch.setenv("DIRECT_DETAIL_FETCH_CAP", "junk")
    assert resolve_cap(ctx_) == 150


def test_cache_hit_avoids_a_second_request(tmp_db, fake_client, synthetic_candidate):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    first = prs(wd_roles(fake_client, 2))
    DetailFetchStage().apply(stage_ctx(tmp_db, fake_client, synthetic_candidate), first)
    assert len(detail_calls(fake_client)) == 2
    fake_client.transport.calls.clear()
    fresh = prs(wd_roles_again(fake_client, 2))  # same postings seen again, no description from the list
    ctx_ = stage_ctx(tmp_db, fake_client, synthetic_candidate)
    DetailFetchStage().apply(ctx_, fresh)
    assert detail_calls(fake_client) == []  # served from the content-hash cache
    assert ctx_.cut_counts["detail_fetch.cache_hit"] == 2 and "detail_fetch.fetched" not in ctx_.cut_counts
    assert all(p.description and p.role.posted_at for p in fresh)


def wd_roles_again(client, n):
    tgt = target("workday", wd_instance="wd5", wd_board="ext")
    return WorkdayCollector(lane_titles=["data engineer"]).collect(tgt, client, ctx()).roles


def test_cache_misses_when_the_posting_changed(tmp_db, fake_client, synthetic_candidate):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    (pr,) = prs(wd_roles(fake_client, 1))
    DetailFetchStage().apply(stage_ctx(tmp_db, fake_client, synthetic_candidate), [pr])
    fake_client.transport.calls.clear()
    (again,) = prs(wd_roles_again(fake_client, 1))
    again.role.title = "Data Engineer (renamed)"
    again.role.refresh_hash()
    DetailFetchStage().apply(stage_ctx(tmp_db, fake_client, synthetic_candidate), [again])
    assert len(detail_calls(fake_client)) == 1


def test_rate_limit_halts_the_host_for_the_rest_of_the_run(tmp_db, fake_client, synthetic_candidate):
    fake_client.transport.add("GET", DETAIL, Reply(status=429, text="<html>Just a moment...</html>"))
    roles = prs(wd_roles(fake_client, 4))
    ctx_ = stage_ctx(tmp_db, fake_client, synthetic_candidate)
    DetailFetchStage().apply(ctx_, roles)
    assert len(detail_calls(fake_client)) == 1  # one refusal, nothing else, nothing worked around
    assert ctx_.cut_counts["detail_fetch.host_halted"] == 4
    assert all(p.description == "" for p in roles)
    assert any("halted for acme.wd5.myworkdayjobs.com (rate_limited)" in d for d in ctx_.degraded)


def test_404_and_malformed_detail_are_counted_and_do_not_stop_the_stage(tmp_db, fake_client, synthetic_candidate):
    fake_client.transport.add("GET", DETAIL, Reply(status=404), Reply(status=200, text="not json"),
                              jr(fx("workday_detail_synthetic.json")))
    roles = prs(wd_roles(fake_client, 3))
    ctx_ = stage_ctx(tmp_db, fake_client, synthetic_candidate)
    DetailFetchStage().apply(ctx_, roles)
    assert ctx_.cut_counts["detail_fetch.not_found"] == 1 and ctx_.cut_counts["detail_fetch.error"] == 1
    assert [bool(p.description) for p in roles] == [False, False, True]


def test_roles_without_endpoint_coordinates_are_counted_not_fetched(tmp_db, fake_client, synthetic_candidate):
    bare = PipelineRole(NormalizedRole(url="https://x.example.test/1", company="Acme", title="Data Engineer",
                                       ats="workday"), is_new=True)
    ctx_ = stage_ctx(tmp_db, fake_client, synthetic_candidate)
    DetailFetchStage().apply(ctx_, [bare])
    assert ctx_.cut_counts["detail_fetch.no_endpoint"] == 1 and fake_client.transport.calls == []


def test_stage_inside_a_sweep_persists_description_and_posted_at(tmp_db, fake_client, synthetic_candidate, fixed_now):
    from direct.stages.base import Stage

    class Knock(Stage):
        name, order = "knockouts_title", 10

        def apply(self, ctx, roles):
            for pr in roles:
                if pr.title.endswith("2"):
                    pr.set_verdict("KNOCKOUT", 0.0, stage=self.name, rule="t", detail="x")
            return roles

    fake_client.transport.add("POST", f"https://{HOST}/wday/cxs/acme/ext/jobs",
                              jr({"total": 2, "jobPostings": [posting(1), posting(2)]}))
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    res = run_sweep(tmp_db, [target("workday", wd_instance="wd5", wd_board="ext")],
                    [WorkdayCollector(lane_titles=["data engineer"])], [Knock(), DetailFetchStage()],
                    fake_client, synthetic_candidate, fixed_now)
    rows = {r["title"]: r for r in store.list_roles(tmp_db, limit=10)}
    assert rows["Data Engineer 1"]["description"].startswith("About the role")
    assert rows["Data Engineer 1"]["posted_at"] == "2026-12-10T00:00:00Z"
    assert rows["Data Engineer 2"]["description"] in ("", None)  # knocked out: not fetched
    assert res.cut_counts["detail_fetch.fetched"] == 1 and len(detail_calls(fake_client)) == 1
    assert rows["Data Engineer 1"]["first_seen_at"] == "2026-12-16T12:00:00Z"
