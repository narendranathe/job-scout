"""07-A1: the coverage exporter on a seeded temp DB (offline)."""

import json

import pytest

from direct import store
from direct.exporters import coverage as cov
from direct.exporters._db import open_readonly
from direct.models import Target

from tests.direct.test_dashboard_support import NOW, RUN1, RUN2, add_role, coverage, entry, seed_runs, ts


@pytest.fixture
def seeded(tmp_db):
    seed_runs(tmp_db)
    return tmp_db


def build(conn, **kw):
    return cov.build_coverage(conn, NOW, **kw)


def by_company(doc):
    return {t["company"]: t for t in doc["targets"]}


def test_schema_version_and_top_level_keys(seeded):
    doc = build(seeded)
    assert doc["schema_version"] == cov.COVERAGE_EXPORT_SCHEMA_VERSION == 1
    assert doc["generated_at"] == "2026-12-16T12:00:00Z"
    assert {"latest_run", "health", "alarms", "targets", "funnel", "freshness", "posted_lag",
            "flags", "not_covered", "roles"} <= set(doc)
    json.dumps(doc)  # serialisable


def test_target_statuses_counts_and_deltas(seeded):
    t = by_company(build(seeded))
    assert t["Acme"]["status"] == "ok" and t["Acme"]["count"] == 12
    assert t["Acme"]["previous_count"] == 10 and t["Acme"]["delta"] == 2
    assert t["Gamma"]["delta"] == -6
    assert t["Beta"]["status"] == "rate_limited" and t["Beta"]["http_status"] == 429
    assert t["Beta"]["delta"] is None and t["Beta"]["previous_count"] == 40
    assert t["Zeta"]["status"] == "tenant_migrated" and t["Zeta"]["tenant_used"] == "wd1"
    assert t["Delta"]["status"] == "not_found" and t["Delta"]["http_status"] == 404
    assert t["Epsilon"]["status"] == "unsupported" and t["Epsilon"]["http_status"] is None


def test_last_ok_at_tracks_the_last_healthy_run(seeded):
    t = by_company(build(seeded))
    assert t["Acme"]["last_ok_at"] == RUN2          # healthy in the latest run
    assert t["Beta"]["last_ok_at"] == RUN1          # failing now, ok a run ago
    assert t["Epsilon"]["last_ok_at"] is None       # never collected
    assert t["Theta"]["last_ok_at"] is None


def test_target_missing_from_latest_run_is_flagged_not_dropped(seeded):
    t = by_company(build(seeded))
    assert t["Iota"]["in_latest_run"] is False and t["Iota"]["observed_at"] == RUN1
    assert t["Acme"]["in_latest_run"] is True


def test_previous_count_falls_back_to_the_prior_run(tmp_db):
    store.record_run(tmp_db, RUN1, coverage([entry("Acme", "greenhouse", count=7)]), 0, {}, mode="full")
    store.record_run(tmp_db, RUN2, coverage([entry("Acme", "greenhouse", count=9)]), 0, {}, mode="full")
    row = by_company(build(tmp_db))["Acme"]
    assert row["previous_count"] == 7 and row["delta"] == 2


def test_alarms_critical_first_with_every_kind(seeded):
    doc = build(seeded)
    kinds = {(a["kind"], a["company"]) for a in doc["alarms"]}
    assert ("new_failure", "Beta") in kinds
    assert ("count_drop", "Gamma") in kinds
    assert ("token_404", "Delta") in kinds
    assert ("tenant_migrated", "Zeta") in kinds
    assert ("failing", "Theta") in kinds            # blocked on its first appearance: still level-triggered
    severities = [a["severity"] for a in doc["alarms"]]
    assert severities == sorted(severities, key=lambda s: {"critical": 0, "warning": 1}[s])
    assert severities[0] == "critical"
    assert len({a["key"] for a in doc["alarms"]}) == len(doc["alarms"])   # no duplicates
    # neutral policy states are gaps, not alarms
    assert not any(a["company"] in ("Epsilon", "Kappa") for a in doc["alarms"])


def test_health_banner_levels(seeded, tmp_db, tmp_path):
    doc = build(seeded)
    assert doc["health"]["level"] == "red" and doc["health"]["critical"] >= 2
    # a clean, recent run on the real profile is green
    from direct import store as st
    clean = st.open_db(tmp_path / "clean.db")
    st.record_run(clean, RUN2, coverage([entry("Acme", "greenhouse", count=3)], roles_seen=3, verdicts={"PASS": 1}),
                  1, {}, finished_at=RUN2, mode="full")
    assert cov.build_coverage(clean, NOW)["health"]["level"] == "green"
    # degraded or example-profile runs are amber
    amber = st.open_db(tmp_path / "amber.db")
    st.record_run(amber, RUN2, coverage([entry("Acme", "greenhouse", count=3)],
                                        flags={"candidate_is_example": False, "degraded": ["semantic: x"]}),
                  0, {}, finished_at=RUN2, mode="full")
    d = cov.build_coverage(amber, NOW)
    assert d["health"]["level"] == "amber" and d["flags"]["degraded"] == ["semantic: x"]


def test_flags_surface_example_profile_and_degraded(seeded):
    flags = build(seeded)["flags"]
    assert flags["candidate_is_example"] is True
    assert flags["degraded"] == ["semantic: embedder missing"]


def test_no_runs_is_a_critical_alarm_not_a_crash(tmp_db):
    doc = build(tmp_db)
    assert doc["latest_run"] is None and doc["funnel"] is None and doc["targets"] == []
    assert [a["kind"] for a in doc["alarms"]] == ["no_runs"]
    assert doc["health"]["level"] == "red"


def test_stale_run_alarm(seeded):
    doc = cov.build_coverage(seeded, NOW, stale_hours=3)   # last run finished 6h before NOW
    assert any(a["kind"] == "stale_run" for a in doc["alarms"])
    assert not any(a["kind"] == "stale_run" for a in build(seeded)["alarms"])


def test_funnel_arithmetic(seeded):
    f = build(seeded)["funnel"]
    assert f["collected"] == 100
    assert f["cuts"]["dedupe"] == 8 and f["after_dedupe"] == 92 == f["collected"] - f["cuts"]["dedupe"]
    assert f["cuts"]["knockouts"] == 30                      # KNOCKOUT verdicts are counted as-is
    assert f["after_knockouts"] == 62 == f["after_dedupe"] - f["cuts"]["knockouts"]
    assert f["scored"] == 55 and f["PASS"] == 5 and f["MAYBE"] == 10
    assert f["unscored"] == 7 == f["after_knockouts"] - f["scored"]
    assert f["scored"] <= f["after_knockouts"] <= f["after_dedupe"] <= f["collected"]
    assert f["reranked"] == 12 and f["cuts"]["collect_dropped"] == 2
    assert f["run_id"] == 2


def test_funnel_uses_real_dedupe_counters_and_ignores_restored(tmp_db):
    # the dedupe stage leaves verdicts untouched: 5 real knockouts, 6 duplicates that kept PASS/LOW
    store.record_run(tmp_db, RUN2, coverage([entry("Acme", "greenhouse", count=100)], roles_seen=100,
                                            verdicts={"KNOCKOUT": 5, "PASS": 10, "LOW": 85}), 10,
                     {"dedupe.DUP_APPLIED": 2, "dedupe.DUP_SOURCE": 4, "dedupe.restored": 7}, mode="full")
    f = build(tmp_db)["funnel"]
    assert f["cuts"]["dedupe"] == 6 and f["after_dedupe"] == 94
    assert f["cuts"]["knockouts"] == 5 and f["after_knockouts"] == 89
    assert f["scored"] == 89 and f["scored"] <= f["after_knockouts"] and f["unscored"] == 0


def test_funnel_never_goes_negative_on_odd_counters(tmp_db):
    store.record_run(tmp_db, RUN2, coverage([entry("Acme", "greenhouse", count=2)], roles_seen=2,
                                            verdicts={"KNOCKOUT": 5}), 0, {"dedupe.DUP_SOURCE": 9}, mode="full")
    f = build(tmp_db)["funnel"]
    assert f["after_dedupe"] == 0 and f["after_knockouts"] == 0 and f["cuts"]["knockouts"] == 0


def test_funnel_falls_back_to_target_counts_without_summary(tmp_db):
    c = coverage([entry("Acme", "greenhouse", count=4), entry("Beta", "ashby", count=6)])
    del c["summary"]["roles_seen"]
    store.record_run(tmp_db, RUN2, c, 0, {}, mode="full")
    assert build(tmp_db)["funnel"]["collected"] == 10


def test_freshness_uses_first_seen_at_with_exact_bucket_edges(tmp_db):
    hours = {"a": 0.5, "b": 1.0, "c": 5.99, "d": 6.0, "e": 23.99, "f": 24.0, "g": 72.0, "h": 168.0,
             "i": 719.0, "j": 720.0, "k": 5000.0, "l": -1.0}
    for name, h in hours.items():
        # posted_at is deliberately far older than first_seen: it must NOT move a role between buckets
        add_role(tmp_db, f"https://x.test/{name}", first_seen_hours_ago=h, verdict="PASS" if name in "abc" else "MAYBE"
                 if name in "de" else "UNSCORED", posted_hours_before_seen=5000)
    add_role(tmp_db, "https://x.test/closed", first_seen_hours_ago=0.2, closed=True)
    fr = build(tmp_db)["freshness"]
    assert fr["basis"] == "first_seen_at" and fr["total"] == len(hours)
    got = {b["label"]: b["all"] for b in fr["buckets"]}
    assert got == {"<1h": 2,     # 0.5h and the clamped future timestamp
                   "1-6h": 2,    # 1.0h (edge belongs to the upper bucket) and 5.99h
                   "6-24h": 2,   # 6.0h and 23.99h
                   "1-3d": 1,    # 24.0h
                   "3-7d": 1,    # 72.0h
                   "7-30d": 2,   # 168.0h and 719h
                   ">30d": 2}    # 720.0h and 5000h
    assert fr["buckets"][0]["min_hours"] == 0 and fr["buckets"][0]["max_hours"] == 1
    assert fr["buckets"][-1]["max_hours"] is None
    by = {b["label"]: (b["PASS"], b["MAYBE"]) for b in fr["buckets"]}
    assert by["<1h"] == (1, 0) and by["1-6h"] == (2, 0) and by["6-24h"] == (0, 2)


def test_posted_at_lag_is_a_separate_summary(tmp_db):
    # lag = first_seen_at - posted_at (hours); one role has no posted_at, one is posted "in the future"
    for name, lag in {"a": 0.5, "b": 2.0, "c": 30.0, "d": 100.0, "e": -3.0}.items():
        add_role(tmp_db, f"https://x.test/{name}", first_seen_hours_ago=10, posted_hours_before_seen=lag)
    add_role(tmp_db, "https://x.test/nopost", first_seen_hours_ago=10)
    lag = build(tmp_db)["posted_lag"]
    assert lag["basis"] == "first_seen_at - posted_at"
    assert lag["n"] == 5 and lag["missing_posted_at"] == 1 and lag["negative"] == 1
    assert lag["median_hours"] == 2.0 and lag["max_hours"] == 100.0 and lag["p90_hours"] == 100.0
    counts = {b["label"]: b["count"] for b in lag["buckets"]}
    assert counts == {"before first seen": 1, "<1h": 1, "1-6h": 1, "6-24h": 0, "1-3d": 1, ">3d": 1}


def test_posted_lag_without_data(tmp_db):
    lag = build(tmp_db)["posted_lag"]
    assert lag["n"] == 0 and lag["median_hours"] is None and lag["p90_hours"] is None


def test_not_covered_lists_gaps_with_careers_links(seeded):
    configured = [
        Target("Epsilon", "playwright", careers_url="https://careers.example.test/epsilon"),
        Target("Theta", "greenhouse", careers_url="javascript:alert(1)"),      # not a link we will render
        Target("Kappa", "greenhouse", careers_url="https://careers.example.test/kappa"),
        Target("Never", "workday", careers_url="https://careers.example.test/never"),
        Target("Acme", "greenhouse"),
    ]
    doc = build(seeded, targets=configured)
    gaps = {g["company"]: g for g in doc["not_covered"]}
    assert set(gaps) == {"Epsilon", "Theta", "Kappa", "Never"}
    assert gaps["Epsilon"]["status"] == "unsupported" and gaps["Epsilon"]["careers_url"].startswith("https://")
    assert gaps["Theta"]["status"] == "blocked" and gaps["Theta"]["careers_url"] is None
    assert gaps["Kappa"]["status"] == "restricted"
    assert gaps["Never"]["status"] == "never_swept" and gaps["Never"]["observed_at"] is None
    assert all(g["reason"] for g in gaps.values())
    assert by_company(doc)["Epsilon"]["careers_url"] == "https://careers.example.test/epsilon"


def test_not_covered_without_configured_targets_uses_the_db_only(seeded):
    assert {g["company"] for g in build(seeded)["not_covered"]} == {"Epsilon", "Theta", "Kappa"}


def test_latest_run_summary(seeded):
    info = build(seeded)["latest_run"]
    assert info["id"] == 2 and info["mode"] == "full" and info["age_hours"] == 6.0
    assert info["errors"] == {"count": 1, "by_kind": {"collector": 1}}
    assert info["requests"] == 7 and info["status_counts"]["ok"] == 2


def test_role_counts(tmp_db):
    add_role(tmp_db, "https://x.test/1", verdict="PASS")
    add_role(tmp_db, "https://x.test/2", verdict="MAYBE")
    add_role(tmp_db, "https://x.test/3", verdict="PASS", closed=True)
    assert build(tmp_db)["roles"] == {"total": 3, "open": 2, "by_verdict": {"MAYBE": 1, "PASS": 1}}


def test_document_contains_no_candidate_or_free_text_role_data(seeded):
    add_role(seeded, "https://x.test/1", verdict="PASS", reasons=[{"stage": "s", "rule": "r", "detail": "SECRET-DETAIL"}])
    assert "SECRET-DETAIL" not in json.dumps(build(seeded))


def test_size_guard_keeps_the_document_under_the_limit(tmp_db):
    targets = [entry(f"Company {i:04d}", "greenhouse", count=i % 50, previous_count=3,
                     detail="d" * 300) for i in range(2500)]
    targets += [entry(f"Blocked {i}", "workday", status="blocked", http_status=403, detail="x" * 300) for i in range(20)]
    store.record_run(tmp_db, RUN2, coverage(targets, roles_seen=10), 0, {}, finished_at=RUN2, mode="full")
    doc = build(tmp_db)
    size = len(cov.dump_json(doc).encode("utf-8"))
    assert size < cov.MAX_DOCUMENT_BYTES
    assert doc["truncated"] is True and doc["targets_omitted"] > 0
    names = {t["company"] for t in doc["targets"]}
    assert all(f"Blocked {i}" in names for i in range(20))       # problems survive trimming
    assert len([a for a in doc["alarms"] if a["kind"] == "failing"]) == 20


def test_small_documents_are_untouched(seeded):
    doc = build(seeded)
    assert "truncated" not in doc and "targets_omitted" not in doc
    assert len(cov.dump_json(doc)) < 20_000


def test_write_coverage_is_atomic_and_refuses_oversize(seeded, tmp_path):
    path = cov.write_coverage(build(seeded), tmp_path / "out" / "direct-coverage.json")
    assert json.loads(path.read_text("utf-8"))["schema_version"] == 1
    assert not list((tmp_path / "out").glob("*.tmp"))
    with pytest.raises(ValueError):
        cov.write_coverage({"blob": "x" * (cov.MAX_DOCUMENT_BYTES + 1)}, tmp_path / "big.json")


def test_readonly_open_never_creates_or_writes(tmp_path):
    missing = tmp_path / "nope.db"
    assert open_readonly(missing) is None and not missing.exists()
    assert cov.coverage_from_path(missing) is None


def test_readonly_connection_rejects_writes(seeded, db_path):
    ro = open_readonly(db_path)
    try:
        with pytest.raises(Exception):
            ro.execute("DELETE FROM roles")
        assert cov.build_coverage(ro, NOW)["schema_version"] == 1
    finally:
        ro.close()


def test_empty_database_file_without_tables(tmp_path):
    import sqlite3
    path = tmp_path / "bare.db"
    sqlite3.connect(path).close()
    doc = cov.coverage_from_path(path, now=NOW)
    assert doc["alarms"][0]["kind"] == "no_runs" and doc["roles"]["total"] == 0
