"""PRD #160 slice 4: robots.txt drift, the ToS review clock, and their alarms."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path

import pytest

from direct import coverage_rules as rules
from direct.commands import verify_targets as vt
from direct.http import PoliteClient
from direct.models import Target
from direct.scheduler import alarms
from direct.testing import FakeClock, FakeTransport, Reply

from tests.direct.test_scheduler_support import NOW, FakeChannel, Sleeps, add_run, cov_target, hours_ago

FIX = Path(__file__).parent / "fixtures" / "breadth"
HOST = "boards-api.greenhouse.io"
D1, D2, D3 = date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 15)


def robots(name):
    return (FIX / name).read_text("utf-8")


def gh(company, slug="acme"):
    return Target(company, "greenhouse", tier=1, params={"slug": slug})


PATHS = {"Acme": ["/v1/boards/acme/jobs"]}


# --------------------------------------------------------------------------- digest


def test_digest_ignores_comments_blank_lines_crlf_and_trailing_space():
    assert rules.robots_digest(robots("robots_allow.txt")) == rules.robots_digest(robots("robots_allow_reformatted.txt"))
    assert rules.robots_digest(robots("robots_allow.txt")) != rules.robots_digest(robots("robots_allow_extra_rule.txt"))


# --------------------------------------------------------------------------- record_host_robots


def rec(doc, text, day, status=200, paths=PATHS):
    return rules.record_host_robots(doc, HOST, status, text, paths, day)


def test_first_record_is_the_decision_hash():
    doc = rules.empty_verified(D1)
    r = rec(doc, robots("robots_allow.txt"), D1)
    assert r["robots_status"] == "fetched" and r["decided_on"] == "2026-12-01" and r["drift"] is None
    assert r["robots_sha256"] == rules.robots_digest(robots("robots_allow.txt")) and r["disallowed_paths"] == []


def test_reformatted_robots_is_not_a_change():
    doc = rules.empty_verified(D1)
    rec(doc, robots("robots_allow.txt"), D1)
    r = rec(doc, robots("robots_allow_reformatted.txt"), D2)
    assert r["changed_on"] is None and r["decided_on"] == "2026-12-01" and r["checked_on"] == "2026-12-08"


def test_a_benign_change_moves_the_decision_hash_without_drift():
    doc = rules.empty_verified(D1)
    rec(doc, robots("robots_allow.txt"), D1)
    r = rec(doc, robots("robots_allow_extra_rule.txt"), D2)
    assert r["drift"] is None and r["changed_on"] == "2026-12-08" and r["decided_on"] == "2026-12-08"
    assert r["robots_sha256"] == rules.robots_digest(robots("robots_allow_extra_rule.txt"))


def test_a_change_to_disallow_a_collected_path_raises_drift_and_keeps_the_decision_hash():
    doc = rules.empty_verified(D1)
    first = rec(doc, robots("robots_allow.txt"), D1)["robots_sha256"]
    r = rec(doc, robots("robots_disallow_collected.txt"), D2)
    assert r["drift"] == {"detected_on": "2026-12-08", "disallowed_paths": ["/v1/boards/acme/jobs"],
                          "companies": ["Acme"], "current_sha256": rules.robots_digest(robots("robots_disallow_collected.txt"))}
    assert r["robots_sha256"] == first and r["disallowed_paths"] == ["/v1/boards/acme/jobs"]
    assert rules.validate_verified(doc) == []


def test_drift_persists_unchanged_then_clears_when_the_path_is_allowed_again():
    doc = rules.empty_verified(D1)
    rec(doc, robots("robots_allow.txt"), D1)
    rec(doc, robots("robots_disallow_collected.txt"), D2)
    again = rec(doc, robots("robots_disallow_collected.txt"), D3)
    assert again["drift"]["detected_on"] == "2026-12-08"                  # raised once, not re-dated
    cleared = rec(doc, robots("robots_allow.txt"), D3)
    assert cleared["drift"] is None and cleared["disallowed_paths"] == []


def test_a_host_that_disallowed_from_the_start_is_not_drift_but_lists_the_paths():
    doc = rules.empty_verified(D1)
    r = rec(doc, robots("robots_disallow_collected.txt"), D1)
    assert r["drift"] is None and r["disallowed_paths"] == ["/v1/boards/acme/jobs"]


@pytest.mark.parametrize("status", [500, 503, 429, 0])
def test_an_unreachable_robots_never_changes_the_decision_or_raises_drift(status):
    doc = rules.empty_verified(D1)
    before = dict(rec(doc, robots("robots_allow.txt"), D1))
    r = rec(doc, "", D2, status=status)
    assert r["robots_status"] == "unreachable" and r["robots_sha256"] == before["robots_sha256"] and r["drift"] is None


def test_a_missing_robots_file_means_no_rules():
    doc = rules.empty_verified(D1)
    r = rec(doc, "", D1, status=404)
    assert r["robots_status"] == "absent" and r["robots_sha256"] is None and r["disallowed_paths"] == []


# --------------------------------------------------------------------------- recorder + verify-targets


def client_with(transport, budget=20):
    recorder = rules.RobotsRecorder(transport)
    return recorder, PoliteClient(recorder, FakeClock(), cache=False, max_requests=budget, max_attempts=1)


def gh_transport(robots_name):
    tr = FakeTransport()
    tr.add("GET", f"https://{HOST}/robots.txt", Reply(text=robots(robots_name)))
    tr.add("GET", f"https://{HOST}/v1/boards/*", Reply(json={"jobs": [{"id": 1}]}))
    return tr


def test_verify_records_the_robots_hash_the_client_acted_on_without_an_extra_request():
    doc = rules.empty_verified(D1)
    tr = gh_transport("robots_allow.txt")
    recorder, client = client_with(tr)
    targets = [gh("Acme")]
    vt.verify(targets, client, doc, D1)
    assert vt.record_robots(doc, recorder, targets, D1) == 1
    assert len([c for c in tr.calls if c.path == "/robots.txt"]) == 1 and client.total_requests == 2
    assert doc["hosts"][HOST]["robots_sha256"] == rules.robots_digest(robots("robots_allow.txt"))


def test_robots_only_costs_one_request_per_host_and_detects_the_drift_then_the_client_refuses():
    doc = rules.empty_verified(D1)
    targets = [gh("Acme"), gh("Acme Two", "two")]
    rec1, c1 = client_with(gh_transport("robots_allow.txt"))
    assert vt.check_robots(targets, c1, D1) == [] and c1.total_requests == 1
    vt.record_robots(doc, rec1, targets, D1)
    assert doc["hosts"][HOST]["drift"] is None
    # the host's robots.txt changes: one request per host again, drift recorded for both targets
    rec2, c2 = client_with(gh_transport("robots_disallow_collected.txt"))
    vt.check_robots(targets, c2, D2)
    vt.record_robots(doc, rec2, targets, D2)
    drift = doc["hosts"][HOST]["drift"]
    assert drift["companies"] == ["Acme", "Acme Two"] and c2.total_requests == 1
    # and the polite client itself would not fetch the path any more (live enforcement, R3)
    res = c2.get(f"https://{HOST}/v1/boards/acme/jobs")
    assert res.robots_disallowed


def test_robots_only_stops_at_the_budget():
    targets = [Target("A", "greenhouse", params={"slug": "a"}), Target("B", "ashby", params={"slug": "b"})]
    tr = FakeTransport()
    _, client = client_with(tr, budget=1)
    assert vt.check_robots(targets, client, D1) == ["boards-api.greenhouse.io"]     # api.ashbyhq.com sorts first
    assert len(tr.calls) == 1


def test_disabled_and_restricted_targets_do_not_define_hosts_or_paths():
    ts = [Target("Off", "greenhouse", params={"slug": "o"}, access={"enabled": False}),
          Target("R", "ashby", params={"slug": "r"}, access={"tos": "restricted"}),
          Target("PW", "portal_unsupported", params={})]
    assert rules.paths_by_host(ts) == {}


def test_mark_tos_reviewed_stamps_the_date_without_requests():
    doc = rules.empty_verified(D1)
    vt.mark_tos_reviewed(doc, [gh("Acme")], D2)
    assert rules.entry_for(doc, "Acme")["_compliance"] == {"tos_reviewed_on": "2026-12-08"}
    assert rules.validate_verified(doc) == []


# --------------------------------------------------------------------------- compliance flags and the 180-day clock


def doc_with(reviewed_on, checked_on="2026-12-10", status="ok", drift=None):
    doc = rules.empty_verified(D3)
    e = rules.entry_for(doc, "Acme", create=True)
    e["_verified"] = {"status": status, "checked_on": checked_on, "requests": 1, "probe": "greenhouse.jobs",
                      "http_status": 200, "count": 3, "skip_reason": None, "detail": ""}
    e["_compliance"] = {"tos_reviewed_on": reviewed_on}
    if drift:
        doc["hosts"][HOST] = {"robots_status": "fetched", "robots_sha256": "a" * 64, "checked_on": "2026-12-10",
                              "decided_on": "2026-12-01", "changed_on": "2026-12-10", "disallowed_paths": ["/v1/"],
                              "drift": {"detected_on": "2026-12-10", "disallowed_paths": ["/v1/"], "companies": ["Acme"],
                                        "current_sha256": None}}
    assert rules.validate_verified(doc) == []
    return doc


NOW_DT = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


def test_tos_review_goes_stale_after_180_days_exactly():
    fresh = date(2026, 12, 17) - timedelta(days=180)
    flags = rules.compliance_flags([gh("Acme")], NOW_DT, doc_with(fresh.isoformat()))
    assert "tos_review_stale" not in flags.get("compliance", {})
    old = date(2026, 12, 17) - timedelta(days=181)
    flags = rules.compliance_flags([gh("Acme")], NOW_DT, doc_with(old.isoformat()))
    assert flags["compliance"]["tos_review_stale"] == {"count": 1, "companies": ["Acme"]}


def test_unreviewed_targets_are_counted_not_flagged_stale():
    flags = rules.compliance_flags([gh("Acme")], NOW_DT, doc_with(None))
    assert flags["compliance"] == {"tos_unreviewed": 1}


def test_stale_verification_and_drift_appear_in_the_flags():
    flags = rules.compliance_flags([gh("Acme")], NOW_DT, doc_with("2026-12-01", checked_on="2026-10-01", drift=True))
    c = flags["compliance"]
    assert c["verification_stale"] == {"count": 1, "oldest_checked_on": "2026-10-01"}
    assert c["robots_drift"] == [{"host": HOST, "companies": ["Acme"], "paths": ["/v1/"]}]


def test_targets_outside_the_file_and_disabled_targets_add_no_noise():
    assert rules.compliance_flags([gh("Other")], NOW_DT, doc_with(None)) == {}
    off = Target("Acme", "greenhouse", params={"slug": "a"}, access={"enabled": False})
    assert rules.compliance_flags([off], NOW_DT, doc_with(None, drift=True)) == {}


def test_no_document_means_no_flags(tmp_path, monkeypatch):
    monkeypatch.setenv(rules.VERIFIED_PATH_ENV, str(tmp_path / "missing.json"))
    assert rules.compliance_flags([gh("Acme")], NOW_DT) == {}


def test_the_pipeline_records_compliance_in_run_coverage_from_the_verified_file(tmp_db, fake_client, synthetic_candidate,
                                                                                tmp_path, monkeypatch):
    from direct.pipeline import run_sweep

    path = tmp_path / "verified.json"
    path.write_text(rules.dump_verified(doc_with("2025-01-01", drift=True)), "utf-8")
    monkeypatch.setenv(rules.VERIFIED_PATH_ENV, str(path))
    res = run_sweep(tmp_db, [gh("Acme")], {}, [], fake_client, synthetic_candidate, NOW_DT)
    c = res.coverage["flags"]["compliance"]
    assert c["tos_review_stale"]["companies"] == ["Acme"] and c["robots_drift"][0]["host"] == HOST


def test_a_missing_or_broken_verified_file_never_breaks_a_sweep(tmp_db, fake_client, synthetic_candidate, tmp_path, monkeypatch):
    from direct.pipeline import run_sweep

    for content in (None, "{not json"):
        path = tmp_path / "v.json"
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(content, "utf-8")
        monkeypatch.setenv(rules.VERIFIED_PATH_ENV, str(path))
        res = run_sweep(tmp_db, [gh("Acme")], {}, [], fake_client, synthetic_candidate, NOW_DT)
        assert "compliance" not in res.coverage["flags"]


# --------------------------------------------------------------------------- the alarms


def tick(conn, at=NOW):
    ch = FakeChannel()
    out = alarms.run_alarms(conn, at, [ch.sender], env={}, sleep=Sleeps(), out=StringIO())
    return out, ch


def run_with_compliance(conn, block, when=1):
    add_run(conn, hours_ago(when), [cov_target("Acme")], flags={"compliance": block})


def test_robots_drift_raises_a_critical_alarm_once_and_resolves_when_it_clears(tmp_db):
    run_with_compliance(tmp_db, {"robots_drift": [{"host": HOST, "companies": ["Acme"], "paths": ["/v1/"]}]})
    out, ch = tick(tmp_db)
    a = out.active[f"robots_drift:{HOST}"]
    assert a.severity == "critical" and "now disallows a collected path" in a.title
    assert "Acme" in a.detail and "/v1/" in a.detail
    out2, ch2 = tick(tmp_db, NOW + timedelta(hours=1))
    assert ch2.messages == []                                   # de-duplicated
    add_run(tmp_db, NOW + timedelta(minutes=90), [cov_target("Acme")], flags={})
    out3, ch3 = tick(tmp_db, NOW + timedelta(hours=2))
    assert f"robots_drift:{HOST}" not in out3.active and any("RESOLVED" in m for m in ch3.messages)


def test_tos_and_verification_staleness_alarms(tmp_db):
    run_with_compliance(tmp_db, {"tos_review_stale": {"count": 2, "companies": ["A", "B"]},
                                 "verification_stale": {"count": 5, "oldest_checked_on": "2026-10-01"},
                                 "tos_unreviewed": 90})
    out, _ = tick(tmp_db)
    assert out.active["tos_review_stale"].severity == "warning" and "180" in out.active["tos_review_stale"].title
    assert out.active["verification_stale"].severity == "info"
    assert "tos_unreviewed" not in " ".join(out.active)         # informational count, never an alarm


def test_no_compliance_block_no_compliance_alarms(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("Acme")])
    assert not [k for k in tick(tmp_db)[0].active if k.startswith(("robots_drift", "tos_", "verification_"))]
