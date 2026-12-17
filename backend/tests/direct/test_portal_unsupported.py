"""Stream 02: the unsupported/restricted reporting collector (A3)."""

import json
from pathlib import Path

import pytest

from direct.collectors.base import discover_collectors
from direct.collectors.portal_unsupported import UnsupportedPortalCollector
from direct.config import load_targets
from direct.models import COVERAGE_STATUSES, Target
from direct.pipeline import run_sweep
from tests.direct.test_portal_support import ctx

PORTALS = Path(__file__).resolve().parents[2] / "direct" / "targets" / "portals.json"


def unsupported_targets():
    data = json.loads(PORTALS.read_text("utf-8"))["targets"]
    return [Target.from_dict(t) for t in data if t["ats"] == "portal_unsupported"]


def test_registered():
    assert any(isinstance(c, UnsupportedPortalCollector) for c in discover_collectors()["portal_unsupported"])


@pytest.mark.parametrize("status", ["unsupported", "restricted"])
def test_reports_status_reason_and_url_without_any_request(fake_client, status):
    t = Target("Acme", "portal_unsupported", params={"status": status, "reason": "no public feed",
                                                     "search_url": "https://careers.example.test/search", "decided": "2026-12-16"})
    res = UnsupportedPortalCollector().collect(t, fake_client, ctx())
    assert res.roles == [] and res.coverage.status == status
    assert "reason=no public feed" in res.coverage.detail
    assert "manual_check=https://careers.example.test/search" in res.coverage.detail and "decided=2026-12-16" in res.coverage.detail
    assert fake_client.transport.calls == []


@pytest.mark.parametrize("params", [{}, {"status": "ok"}, {"status": "empty"}, {"status": 5}, {"status": "blocked"}])
def test_never_ok_or_empty(fake_client, params):
    res = UnsupportedPortalCollector().collect(Target("Acme", "portal_unsupported", params=params), fake_client, ctx())
    assert res.coverage.status == "unsupported" and res.coverage.status not in ("ok", "empty")


def test_falls_back_to_careers_url(fake_client):
    t = Target("Acme", "portal_unsupported", careers_url="https://c.example.test/", params={"status": "restricted"})
    assert "manual_check=https://c.example.test/" in UnsupportedPortalCollector().collect(t, fake_client, ctx()).coverage.detail


def test_every_manual_portal_yields_explicit_gap_in_a_real_sweep(tmp_db, fake_client, synthetic_candidate, fixed_now):
    targets = unsupported_targets()
    assert {t.company for t in targets} >= {"Amazon", "Google", "Meta", "Apple", "Uber", "Tesla", "Goldman Sachs",
                                            "JP Morgan Chase", "Citi"}
    res = run_sweep(tmp_db, targets, {"portal_unsupported": [UnsupportedPortalCollector()]}, [], fake_client,
                    synthetic_candidate, fixed_now)
    entries = {e["company"]: e for e in res.coverage["targets"]}
    for t in targets:
        e = entries[t.company]
        assert e["status"] in ("unsupported", "restricted"), t.company
        assert e["status"] == t.params["status"], t.company
        assert e["count"] == 0 and "reason=" in e["detail"] and "manual_check=https://" in e["detail"], t.company
    assert res.coverage["summary"]["roles_seen"] == 0
    assert fake_client.transport.calls == []  # not one request for a portal we do not collect
    for status in {e["status"] for e in entries.values()}:
        assert status in COVERAGE_STATUSES


def test_manual_targets_are_enabled_so_the_gap_is_visible_but_not_marked_restricted_by_the_pipeline():
    # tos 'manual-only' (not 'restricted'/'disallowed') makes the pipeline call the collector, which adds the
    # reason and the careers URL to the coverage entry instead of a bare "tos=restricted; no request made".
    for t in load_targets():
        if t.ats == "portal_unsupported":
            assert t.enabled and not t.restricted, t.company
