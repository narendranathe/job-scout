"""PRD #160 slice 2: ``verify-targets`` probes, budget, politeness, stale marking, schema."""

from __future__ import annotations

import copy
import json
from datetime import date, timedelta

import pytest

from direct import coverage_rules as rules
from direct.cli import main as cli_main
from direct.commands import verify_targets as vt
from direct.http import PoliteClient, USER_AGENT
from direct.models import COVERAGE_STATUSES, Target
from direct.testing import FakeClock, FakeTransport, Reply, reply

TODAY = date(2026, 12, 17)


def gh(company, slug, tier=2):
    return Target(company, "greenhouse", tier=tier, params={"slug": slug})


def client_for(transport, budget=None):
    return PoliteClient(transport, FakeClock(), cache=False, max_requests=budget, max_attempts=1)


def jobs(n):
    return {"jobs": [{"id": i, "title": f"t{i}"} for i in range(n)]}


GH = "https://boards-api.greenhouse.io/v1/boards/{}/jobs"


# --------------------------------------------------------------------------- ordering / filtering


def test_plan_order_puts_non_workday_first_then_tier_then_name():
    ts = [Target("W0", "workday", tier=0, params={}), Target("B", "greenhouse", tier=2),
          Target("A", "ashby", tier=1), Target("C", "greenhouse", tier=1), Target("a2", "greenhouse", tier=2)]
    assert [t.company for t in rules.plan_order(ts)] == ["A", "C", "a2", "B", "W0"]


def test_filter_targets_by_ats_tier_and_glob():
    ts = [Target("Acme Corp", "greenhouse", tier=0), Target("Beta", "workday", tier=1), Target("Acme Two", "ashby", tier=1)]
    names = lambda expr: sorted(t.company for t in vt.filter_targets(ts, expr))  # noqa: E731
    assert names(None) == ["Acme Corp", "Acme Two", "Beta"]
    assert names("workday") == ["Beta"]
    assert names("tier:1") == ["Acme Two", "Beta"]
    assert names("acme*") == ["Acme Corp", "Acme Two"]
    assert names("GREENHOUSE, beta") == ["Acme Corp", "Beta"]
    assert names("nothing") == []


# --------------------------------------------------------------------------- probes per ATS


def probe_result(target, reply_obj):
    probe = rules.build_probe(target)
    t = FakeTransport().add(probe.method, probe.url + "*", reply_obj)   # the data URL only; robots.txt answers 404
    c = client_for(t)
    res = c.request(probe.method, probe.url, params=probe.params, json=probe.json, headers=probe.headers)
    return rules.interpret_probe(target, probe, res), t


@pytest.mark.parametrize("target,body,expected", [
    (gh("A", "acme"), jobs(3), ("ok", 3)),
    (gh("A", "acme"), jobs(0), ("empty", 0)),
    (Target("A", "ashby", params={"slug": "acme"}), jobs(2), ("ok", 2)),
    (Target("A", "lever", params={"slug": "acme"}), [{"id": "1"}, {"id": "2"}], ("ok", 2)),
    (Target("A", "smartrecruiters", params={"slug": "acme"}), {"totalFound": 7, "content": []}, ("ok", 7)),
    (Target("A", "smartrecruiters", params={"slug": "acme"}), {"totalFound": 0, "content": []}, ("empty", 0)),
    (Target("A", "bamboohr", params={"slug": "acme"}), {"result": [{"id": 1}]}, ("ok", 1)),
    (Target("A", "workday", params={"slug": "acme", "wd_board": "ext", "host": "acme.wd5.myworkdayjobs.com"}),
     {"total": 120, "jobPostings": [{"title": "x"}]}, ("ok", 120)),
    (Target("A", "eightfold", params={"host": "careers.example.test", "domain": "example.test", "api": "pcsx"}),
     {"data": {"count": 9, "positions": [{}]}}, ("ok", 9)),
    (Target("A", "eightfold", params={"host": "careers.example.test", "domain": "example.test"}),
     {"count": 4, "positions": [{}]}, ("ok", 4)),
])
def test_probe_success_shapes(target, body, expected):
    out, t = probe_result(target, Reply(json=body))
    assert (out.status, out.count) == expected
    assert len(t.data_calls()) == 1


def test_sitemap_probe_counts_included_urls_and_reports_malformed():
    t = Target("A", "sitemap_jsonld", params={"sitemap_url": "https://jobs.example.test/sitemap.xml", "url_include": ["/jobs/"]})
    xml = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           '<url><loc>https://jobs.example.test/jobs/1</loc></url><url><loc>https://jobs.example.test/about</loc></url>'
           '<url><loc>https://jobs.example.test/jobs/2</loc></url></urlset>')
    out, _ = probe_result(t, Reply(text=xml))
    assert (out.status, out.count) == ("ok", 2)
    bad, _ = probe_result(t, Reply(text="<html>not a sitemap</html>"))
    assert bad.status == "error" and "malformed" in bad.detail


@pytest.mark.parametrize("reply_obj,status", [
    (Reply(status=404), "not_found"),
    (Reply(status=410), "not_found"),
    (Reply(status=403, text="forbidden"), "blocked"),
    (Reply(status=429, headers={"Retry-After": "120"}), "rate_limited"),
    (Reply(status=500), "error"),
    (Reply(exc=__import__("direct.http", fromlist=["x"]).TransportTimeout("slow")), "timeout"),
    (Reply(text="{not json"), "error"),
    (Reply(json={"unexpected": True}), "error"),
])
def test_probe_failure_and_malformed_statuses(reply_obj, status):
    out, _ = probe_result(gh("A", "acme"), reply_obj)
    assert out.status == status and out.status in COVERAGE_STATUSES


def test_workday_422_says_the_tenant_may_have_moved():
    t = Target("A", "workday", params={"slug": "acme", "wd_board": "ext", "host": "acme.wd5.myworkdayjobs.com"})
    out, _ = probe_result(t, Reply(status=422, json={}))
    assert out.status == "error" and "moved" in out.detail


def test_bamboohr_redirect_to_marketing_site_is_not_found():
    t = Target("A", "bamboohr", params={"slug": "acme"})
    probe = rules.build_probe(t)
    tr = FakeTransport().add("GET", probe.url, Reply(status=302, headers={"Location": "https://www.bamboohr.com/"}))
    tr.add("GET", "https://www.bamboohr.com/", Reply(text="<html>marketing</html>"))
    res = client_for(tr).request("GET", probe.url, headers=probe.headers)
    assert rules.interpret_probe(t, probe, res).status == "not_found"


def test_no_probe_for_playwright_and_missing_params():
    assert rules.build_probe(Target("A", "playwright", params={"slug": "x"})) is None
    assert rules.build_probe(Target("A", "greenhouse", params={})) is None
    assert rules.build_probe(Target("A", "workday", params={"slug": "x"})) is None


def test_slug_is_url_quoted_but_an_already_encoded_slug_is_not_double_encoded():
    p = rules.build_probe(gh("A", "a/b?c"))
    assert p.url == "https://boards-api.greenhouse.io/v1/boards/a%2Fb%3Fc/jobs"
    # a real target config stores 'Superhuman%20Platform%20Inc' already encoded (the collector uses it as is)
    q = rules.build_probe(Target("A", "ashby", params={"slug": "Superhuman%20Platform%20Inc"}))
    assert q.url.endswith("/job-board/Superhuman%20Platform%20Inc")


# --------------------------------------------------------------------------- verify(): budget, politeness


def test_budget_is_a_hard_cap_on_transport_calls_robots_included():
    tr = FakeTransport()
    tr.add_json("GET", GH.format("*"), jobs(1))
    targets = [gh(f"Co{i}", f"co{i}") for i in range(10)]
    doc = rules.empty_verified(TODAY)
    c = client_for(tr, budget=4)
    rep = vt.verify(targets, c, doc, TODAY)
    assert len(tr.calls) == 4                       # 1 robots.txt + 3 probes
    assert c.total_requests == 4 == rep.requests
    assert rep.budget_exhausted and len(rep.checked) == 3 and len(rep.not_checked) == 7
    assert sorted(rep.not_checked) == sorted(t.company for t in targets if t.company not in rep.checked)
    assert all(rules.entry_for(doc, n) is None for n in rep.not_checked)   # unreached targets keep no result


def test_robots_txt_is_fetched_once_per_host_and_disallow_is_honored():
    tr = FakeTransport()
    tr.add("GET", "https://boards-api.greenhouse.io/robots.txt", Reply(text="User-agent: *\nDisallow: /v1/boards/closed/\n"))
    tr.add_json("GET", GH.format("*"), jobs(2))
    targets = [gh("Open", "open"), gh("Closed", "closed"), gh("Open2", "open2")]
    doc = rules.empty_verified(TODAY)
    rep = vt.verify(targets, client_for(tr, budget=20), doc, TODAY)
    status = {t["company"]: t["_verified"]["status"] for t in doc["targets"]}
    assert status == {"Open": "ok", "Closed": "robots_disallowed", "Open2": "ok"}
    assert sum(1 for c in tr.calls if c.path == "/robots.txt") == 1
    assert [c.url for c in tr.data_calls() if "closed" in c.url] == []      # no data request for a disallowed path
    assert rep.requests == 3


def test_a_429_stops_that_host_and_is_never_retried():
    tr = FakeTransport()
    tr.add("GET", GH.format("hot"), Reply(status=429, headers={"Retry-After": "1"}))
    tr.add_json("GET", GH.format("*"), jobs(1))
    tr.add_json("GET", "https://api.ashbyhq.com/posting-api/job-board/*", jobs(5))
    targets = [gh("Hot", "hot", tier=0), gh("Later", "later", tier=1), Target("Other", "ashby", tier=2, params={"slug": "o"})]
    doc = rules.empty_verified(TODAY)
    c = client_for(tr, budget=30)
    rep = vt.verify(targets, c, doc, TODAY)
    res = {t["company"]: t["_verified"] for t in doc["targets"]}
    assert res["Hot"]["status"] == "rate_limited"
    assert res["Later"]["status"] == "skipped" and res["Later"]["skip_reason"] == "host_rate_limited"
    assert res["Other"]["status"] == "ok" and res["Other"]["count"] == 5      # other hosts carry on
    assert [c_.url for c_ in tr.calls if c_.url == GH.format("hot")] == [GH.format("hot")]   # exactly one attempt
    assert not [c_ for c_ in tr.calls if "later" in c_.url]
    assert rep.stopped_hosts == ["boards-api.greenhouse.io"]
    assert c.clock.total_slept < 5                                            # no Retry-After style waiting


def test_requests_use_only_the_honest_generic_user_agent_and_a_per_host_pause():
    tr = FakeTransport().add_json("GET", GH.format("*"), jobs(1))
    c = client_for(tr)
    vt.verify([gh("A", "a"), gh("B", "b"), gh("C", "c")], c, rules.empty_verified(TODAY), TODAY)
    assert {call.headers["User-Agent"] for call in tr.calls} == {USER_AGENT}
    assert not any(k.lower() in ("cookie", "authorization") for call in tr.calls for k in call.headers)
    assert c.clock.total_slept >= 2.0          # 1 req/s/host: three requests to one host


def test_disabled_restricted_and_unprobeable_targets_make_no_request():
    tr = FakeTransport()
    ts = [Target("Off", "greenhouse", params={"slug": "off"}, access={"enabled": False}),
          Target("Restricted", "greenhouse", params={"slug": "r"}, access={"tos": "restricted"}),
          Target("PW", "playwright", params={"slug": "pw"}),
          Target("Unsup", "portal_unsupported", params={"reason": "x"})]
    doc = rules.empty_verified(TODAY)
    rep = vt.verify(ts, client_for(tr, budget=5), doc, TODAY)
    assert tr.calls == [] and rep.requests == 0
    res = {t["company"]: t["_verified"] for t in doc["targets"]}
    assert {k: v["skip_reason"] for k, v in res.items()} == {
        "Off": "disabled", "Restricted": "restricted", "PW": "no_probe", "Unsup": "no_probe"}
    assert all(v["status"] == "skipped" for v in res.values())


# --------------------------------------------------------------------------- stale marking / re-check


def result(status="ok", checked_on="2026-12-01", **kw):
    return {"status": status, "checked_on": checked_on, "requests": 1, **kw}


def test_results_go_stale_after_thirty_days():
    assert not rules.is_stale(result(checked_on="2026-11-17"), TODAY)         # exactly 30 days
    assert rules.is_stale(result(checked_on="2026-11-16"), TODAY)
    assert rules.is_stale(None, TODAY) and rules.is_stale(result(checked_on="garbage"), TODAY)


def test_by_design_skips_never_go_stale_but_rate_limit_skips_do():
    assert not rules.is_stale(result("skipped", "2025-01-01", skip_reason="no_probe"), TODAY)
    assert rules.is_stale(result("skipped", "2025-01-01", skip_reason="host_rate_limited"), TODAY)


def test_fresh_results_are_skipped_unless_forced_and_stale_or_transient_ones_are_rechecked():
    tr = FakeTransport().add_json("GET", GH.format("*"), jobs(1))
    fresh, stale, transient = gh("Fresh", "f"), gh("Stale", "s"), gh("Transient", "t")
    doc = rules.empty_verified(TODAY)
    for tgt, res in ((fresh, result(checked_on="2026-12-10")), (stale, result(checked_on="2026-10-01")),
                     (transient, result("rate_limited", "2026-12-16"))):
        rules.entry_for(doc, tgt.company, create=True)["_verified"] = res
    rep = vt.verify([fresh, stale, transient], client_for(tr, budget=20), doc, TODAY)
    assert sorted(rep.checked) == ["Stale", "Transient"] and rep.skipped_fresh == ["Fresh"]
    rep2 = vt.verify([fresh], client_for(FakeTransport().add_json("GET", GH.format("*"), jobs(1)), budget=5),
                     doc, TODAY, force=True)
    assert rep2.checked == ["Fresh"]


# --------------------------------------------------------------------------- the results file and its schema


def verified_doc():
    doc = rules.empty_verified(TODAY)
    vt.verify([gh("A", "a"), Target("PW", "playwright", params={})],
              client_for(FakeTransport().add_json("GET", GH.format("*"), jobs(2)), budget=9), doc, TODAY)
    return doc


def test_output_validates_against_the_schema_and_round_trips(tmp_path):
    doc = verified_doc()
    assert rules.validate_verified(doc) == []
    path = tmp_path / "verified.json"
    path.write_text(rules.dump_verified(doc), "utf-8")
    assert rules.load_verified(path) == json.loads(rules.dump_verified(doc))
    assert rules.dump_verified(json.loads(path.read_text("utf-8"))) == path.read_text("utf-8")   # deterministic


@pytest.mark.parametrize("mutate,fragment", [
    (lambda d: d["targets"][0]["_verified"].update(status="great"), "is not one of"),
    (lambda d: d["targets"][0]["_verified"].update(checked_on="17/12/2026"), "does not match"),
    (lambda d: d["targets"][0]["_verified"].pop("requests"), "missing required key 'requests'"),
    (lambda d: d["targets"][0]["_verified"].update(count=-1), "below 0"),
    (lambda d: d["targets"][0].update(surprise=1), "unexpected key"),
    (lambda d: d["targets"].append({"company": d["targets"][0]["company"]}), "duplicate company"),
    (lambda d: d.pop("hosts"), "missing required key 'hosts'"),
    (lambda d: d.update(schema_version=2), "is not one of"),
])
def test_schema_rejects_malformed_documents(mutate, fragment):
    doc = copy.deepcopy(verified_doc())
    mutate(doc)
    errors = rules.validate_verified(doc)
    assert errors and any(fragment in e for e in errors), errors


def test_load_verified_never_raises_and_distrusts_invalid_files(tmp_path):
    assert rules.load_verified(tmp_path / "missing.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", "utf-8")
    assert rules.load_verified(bad) is None
    bad.write_text(json.dumps({"schema_version": 1}), "utf-8")
    assert rules.load_verified(bad) is None


# --------------------------------------------------------------------------- the CLI


def routes(tmp_path):
    (tmp_path / "routes.json").write_text(json.dumps([
        {"method": "GET", "url": "https://boards-api.greenhouse.io/v1/boards/*/jobs",
         "json": {"jobs": [{"id": 1, "title": "x"}]}},
    ]), "utf-8")
    return tmp_path


def test_cli_respects_the_budget_and_writes_a_valid_file(tmp_path, capsys):
    out = tmp_path / "v.json"
    code = cli_main(["verify-targets", "--budget", "3", "--only", "greenhouse", "--fixtures-dir", str(routes(tmp_path)),
                     "--out", str(out)])
    assert code == 0
    text = capsys.readouterr().out
    assert "requests=3/3" in text and "budget exhausted" in text
    doc = json.loads(out.read_text("utf-8"))
    assert rules.validate_verified(doc) == []
    probed = [t for t in doc["targets"] if t["_verified"]["status"] != "skipped"]
    assert len(probed) == 2 and all(t["_verified"]["status"] == "ok" for t in probed)


def test_cli_dry_run_writes_nothing_and_rejects_a_bad_budget(tmp_path, capsys):
    out = tmp_path / "v.json"
    assert cli_main(["verify-targets", "--budget", "2", "--only", "greenhouse", "--dry-run",
                     "--fixtures-dir", str(routes(tmp_path)), "--out", str(out)]) == 0
    assert not out.exists()
    assert cli_main(["verify-targets", "--budget", "0", "--out", str(out)]) == 2
    assert cli_main(["verify-targets", "--budget", "5", "--only", "no-such-target", "--out", str(out)]) == 2


def test_mark_tos_reviewed_needs_an_explicit_only_and_stamps_just_those_targets(tmp_path, capsys):
    out = tmp_path / "v.json"
    # No --only: refused, nothing written.  A blanket stamp would claim a human review of every target.
    assert cli_main(["verify-targets", "--mark-tos-reviewed", "--out", str(out)]) == 2
    assert "needs --only" in capsys.readouterr().out
    assert not out.exists()

    assert cli_main(["verify-targets", "--mark-tos-reviewed", "--only", "Anthropic", "--out", str(out)]) == 0
    doc = json.loads(out.read_text("utf-8"))
    assert rules.validate_verified(doc) == []
    stamped = [t["company"] for t in doc["targets"] if (t.get("_compliance") or {}).get("tos_reviewed_on")]
    assert stamped == ["Anthropic"]


def test_a_missing_fixtures_dir_is_a_config_error_not_a_traceback(tmp_path, capsys):
    code = cli_main(["verify-targets", "--budget", "2", "--only", "greenhouse",
                     "--fixtures-dir", str(tmp_path / "nope"), "--out", str(tmp_path / "v.json")])
    assert code == 2
    assert "fixtures" in capsys.readouterr().out.lower()


def test_verified_file_is_written_through_a_temp_file_and_leaves_none_behind(tmp_path):
    target = tmp_path / "v.json"
    vt._write_atomic(target, '{"a": 1}\n')
    assert json.loads(target.read_text("utf-8")) == {"a": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["v.json"]
