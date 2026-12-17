"""PRD #160 slice 3: every target is collectable or an explicit, reasoned gap."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from direct.collectors.base import CollectContext, discover_collectors
from direct.config import load_targets
from direct.models import Target
from direct.testing import FakeTransport
from direct.http import PoliteClient
from direct.testing import FakeClock

FIXTURES = Path(__file__).parent / "fixtures" / "breadth"
TRIAGED = json.loads((FIXTURES / "playwright_triage.json").read_text("utf-8"))["companies"]


@pytest.fixture(scope="module")
def targets():
    return load_targets()


@pytest.fixture(scope="module")
def collectors():
    return discover_collectors()


def test_the_triage_fixture_lists_28_distinct_companies():
    assert len(TRIAGED) == 28 and len(set(TRIAGED)) == 28


def test_no_target_still_names_an_ats_without_a_collector(targets, collectors):
    missing = sorted(f"{t.company} ({t.ats})" for t in targets if t.ats not in collectors)
    assert missing == []


def test_every_target_is_collectable_or_listed_with_a_reason(targets, collectors):
    problems = []
    for t in targets:
        if t.ats == "portal_unsupported":
            p = t.params
            if p.get("status") not in ("unsupported", "restricted"):
                problems.append(f"{t.company}: status {p.get('status')!r}")
            if not str(p.get("reason", "")).strip():
                problems.append(f"{t.company}: empty reason")
            if not re.match(r"^https?://", str(t.careers_url or "")):
                problems.append(f"{t.company}: no careers_url")
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(p.get("decided", ""))):
                problems.append(f"{t.company}: undated decision")
        elif not t.enabled:
            if not str(t.access.get("note", "")).strip() or not t.careers_url:
                problems.append(f"{t.company}: disabled without a note or careers_url")
        elif t.ats not in collectors:
            problems.append(f"{t.company}: ats {t.ats!r} has no collector")
    assert problems == []


@pytest.mark.parametrize("company", TRIAGED)
def test_each_former_playwright_target_is_triaged(company, targets, collectors):
    t = targets.get(company)
    assert t is not None, f"{company} disappeared from the target set"
    assert t.ats != "playwright"
    if t.ats == "portal_unsupported":
        assert t.params["reason"] and t.careers_url
    else:
        assert t.ats in collectors and (t.params.get("slug") or t.params.get("host"))


def test_unsupported_entries_make_no_request_and_report_the_gap_with_the_careers_url(targets, collectors):
    tr = FakeTransport()
    client = PoliteClient(tr, FakeClock(), cache=False, max_attempts=1)
    from datetime import datetime, timezone

    collector = collectors["portal_unsupported"][0]
    ctx = CollectContext(now=datetime(2026, 12, 17, tzinfo=timezone.utc))
    n = 0
    for t in targets:
        if t.ats != "portal_unsupported":
            continue
        res = collector.collect(t, client, ctx)
        n += 1
        assert res.roles == [] and res.coverage.status in ("unsupported", "restricted")
        assert t.careers_url in res.coverage.detail or (t.params.get("search_url") or "") in res.coverage.detail
    assert n >= 20 and tr.calls == []


def test_triaged_unsupported_targets_are_never_marked_collectable_by_accident(targets):
    for name in TRIAGED:
        t = targets.get(name)
        if t.ats == "portal_unsupported":
            assert t.params["status"] in ("unsupported", "restricted")

