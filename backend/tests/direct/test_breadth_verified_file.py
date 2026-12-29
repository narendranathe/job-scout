"""The tracked targets/verified.json (live results, robots hosts, ToS review dates)."""

from __future__ import annotations

import json
from datetime import date

import pytest

from direct import coverage_rules as rules
from direct.config import load_targets


@pytest.fixture(scope="module")
def targets():
    return load_targets()

@pytest.fixture(scope="module")
def verified():
    path = rules.VERIFIED_PATH
    return json.loads(path.read_text("utf-8"))


def test_tracked_verified_file_validates_against_the_schema(verified):
    assert rules.validate_verified(verified) == []
    assert rules.load_verified() == verified


def test_verified_file_has_a_result_for_every_target_and_no_stranger(verified, targets):
    names = {t.company for t in targets}
    in_file = {t["company"] for t in verified["targets"]}
    assert in_file == names


def test_verified_results_are_consistent_with_the_target_set(verified, targets):
    by = {t["company"]: t["_verified"] for t in verified["targets"]}
    for t in targets:
        v = by[t.company]
        if not t.enabled:
            assert v["status"] == "skipped" and v["skip_reason"] == "disabled", t.company
        elif rules.build_probe(t) is None or t.ats in rules.NO_PROBE_ATS:
            assert v["status"] == "skipped" and v["skip_reason"] == "no_probe", t.company
        else:
            assert v["probe"] == rules.build_probe(t).label, t.company
            assert v["status"] != "skipped" or v["skip_reason"] == "host_rate_limited", t.company


def test_the_first_verification_pass_is_dated_and_budgeted(verified):
    probed = [t["_verified"] for t in verified["targets"] if t["_verified"]["status"] != "skipped" or t["_verified"]["skip_reason"] == "host_rate_limited"]
    # Dated, and not before the first pass.  Re-running ``verify-targets`` refreshes some of
    # the dates, so an exact "2026-12-17" would fail the moment anyone refreshes a result.
    assert probed and all(date.fromisoformat(v["checked_on"]) >= date(2026, 12, 17) for v in probed)
    assert not [v for v in probed if v["status"] not in rules.VERIFY_STATUSES]


def test_results_are_fresh_on_the_day_and_stale_thirty_days_later(verified):
    results = [t["_verified"] for t in verified["targets"]]
    assert not any(rules.is_stale(r, date(2026, 12, 17)) for r in results)
    assert not any(rules.is_stale(r, date(2027, 1, 16)) for r in results)             # day 30
    stale = [r for r in results if rules.is_stale(r, date(2027, 1, 17))]
    assert stale and all(r["skip_reason"] not in ("disabled", "restricted", "no_probe") for r in stale)


def test_no_host_is_recorded_with_drift_in_the_tracked_file(verified):
    assert [h for h, r in verified["hosts"].items() if r.get("drift")] == []


def test_tos_review_dates_are_present_for_reviewed_targets_and_fresh_today(verified, targets):
    by = {t["company"]: t for t in verified["targets"]}
    for t in targets:
        reviewed = by[t.company].get("_compliance", {}).get("tos_reviewed_on")
        if t.access.get("tos") != "unreviewed":
            assert reviewed, t.company
    flags = rules.compliance_flags(targets, date(2026, 12, 17), verified)
    assert "tos_review_stale" not in flags.get("compliance", {})
    later = rules.compliance_flags(targets, date(2027, 6, 20), verified)
    assert later["compliance"]["tos_review_stale"]["count"] > 0
