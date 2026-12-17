"""PRD #161 slice 1: the candidate travels in CollectContext (no config workaround)."""

import json
from datetime import datetime, timezone

from direct import pipeline, store
from direct.collectors.ats_workday import WorkdayCollector
from direct.collectors.base import CollectContext, CollectResult, Collector, make_coverage
from direct.models import Target
from direct.testing import Reply, make_candidate

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
ACME = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/ext/jobs"


def _target():
    return Target("Acme", "workday", tier=1, params={"slug": "acme", "wd_board": "ext", "wd_instance": "wd5"})


def _bodies(client):
    return [c.json for c in client.transport.data_calls() if c.method == "POST"]


def test_candidate_defaults_to_none_and_is_additive():
    ctx = CollectContext(now=NOW)
    assert ctx.candidate is None and ctx.mode == "full" and ctx.flags == {}


def test_workday_search_terms_come_from_ctx_candidate(fake_client, monkeypatch, tmp_path):
    # a candidate file on disk must NOT be consulted any more
    other = tmp_path / "cand.json"
    other.write_text(json.dumps({"lane_titles": ["from disk"]}))
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(other))
    cand = make_candidate(lane_titles=["fake lane one", "fake lane two"])
    fake_client.transport.add("POST", ACME, Reply(status=200, json={"total": 0, "jobPostings": []}))
    res = WorkdayCollector().collect(_target(), fake_client, CollectContext(now=NOW, candidate=cand))
    assert [b["searchText"] for b in _bodies(fake_client)] == ["fake lane one", "fake lane two"]
    assert "(candidate)" in res.coverage.detail


def test_workday_without_candidate_uses_the_fallback_term_not_the_disk(fake_client, monkeypatch, tmp_path):
    other = tmp_path / "cand.json"
    other.write_text(json.dumps({"lane_titles": ["from disk"]}))
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(other))
    fake_client.transport.add("POST", ACME, Reply(status=200, json={"total": 0, "jobPostings": []}))
    res = WorkdayCollector().collect(_target(), fake_client, CollectContext(now=NOW))
    assert [b["searchText"] for b in _bodies(fake_client)] == ["data engineer"]
    assert "(fallback)" in res.coverage.detail


class _Spy(Collector):
    seen = []

    def collect(self, target, client, ctx):
        _Spy.seen.append(ctx.candidate)
        return CollectResult([], make_coverage(target, "empty"))


def test_run_sweep_hands_the_candidate_to_collectors(tmp_db, fake_client):
    _Spy.seen = []
    _Spy.ats = "spy"
    cand = make_candidate()
    pipeline.run_sweep(tmp_db, [Target("Spy Co", "spy", tier=1)], {"spy": [_Spy()]}, [], fake_client, cand, NOW)
    assert _Spy.seen == [cand]
