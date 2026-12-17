"""Stream 02: portals.json parses, maps to collectors, and the decision doc is complete (A1, A5)."""

import json
import re
from pathlib import Path

import pytest

from direct.collectors.base import discover_collectors
from direct.config import load_targets
from direct.models import Target

ROOT = Path(__file__).resolve().parents[2] / "direct"
PORTALS = ROOT / "targets" / "portals.json"
DOC = ROOT / "docs" / "portals.md"

ATS_TYPES = ["Eightfold", "Oracle HCM", "Taleo", "iCIMS", "SuccessFactors", "Phenom", "Radancy"]
EMPLOYERS = ["Microsoft", "Amazon", "Google", "Meta", "Apple", "Uber", "Tesla", "JPMorgan Chase", "Goldman Sachs",
             "Morgan Stanley", "Bank of America", "Citi", "Wells Fargo", "Capital One"]
STATUSES = ("collect", "manual-only", "unsupported", "covered by stream 01")


def portal_targets() -> list[Target]:
    data = json.loads(PORTALS.read_text("utf-8"))
    rows = data["targets"] if isinstance(data, dict) else data
    return [Target.from_dict(t) for t in rows]


def test_portals_json_parses_with_unique_companies():
    targets = portal_targets()
    assert targets
    names = [t.company for t in targets]
    assert len(names) == len(set(names))
    for t in targets:
        assert t.ats and t.company and t.tier in (0, 1, 2, 3), t.company
        assert set(t.access) >= {"robots", "tos", "enabled", "note"}, t.company
        assert t.access["note"], t.company


def test_every_target_maps_to_a_registered_collector():
    registry = discover_collectors()
    for t in portal_targets():
        assert t.ats in registry, f"{t.company}: no collector registered for ats {t.ats!r}"
        assert t.ats in ("eightfold", "oracle_hcm", "sitemap_jsonld", "portal_unsupported"), t.company


def test_targets_load_through_the_foundation_merge_and_win_over_seed():
    targets = load_targets()
    for t in portal_targets():
        merged = targets.get(t.company)
        assert merged is not None and merged.ats == t.ats, t.company
    assert targets.get("Netflix").enabled and targets.get("Netflix").ats == "eightfold"  # overrides stream 01's disabled entry
    assert targets.get("Microsoft").ats == "eightfold"  # was a playwright seed entry
    # Stream 01's Workday targets that are not ours stay untouched.
    for name in ("PayPal", "Capital One", "Bank of America"):
        assert targets.get(name).ats == "workday", name


def test_collect_targets_have_verified_evidence_and_valid_params():
    for t in portal_targets():
        if t.ats == "portal_unsupported":
            assert t.params.get("status") in ("unsupported", "restricted"), t.company
            assert t.params.get("reason") and str(t.params.get("search_url", "")).startswith("https://"), t.company
            continue
        assert t.enabled, f"{t.company}: a collect target must be enabled (disable via local.json)"
        assert t.access["robots"].startswith("allowed"), t.company
        assert "verified 2026-12-16" in t.access["note"], t.company
        assert t.access["tos"] not in ("restricted", "disallowed", "manual-only"), t.company
        if t.ats == "eightfold":
            assert t.params["api"] in ("apply_v2", "pcsx") and t.params["host"] and t.params["domain"], t.company
        if t.ats == "sitemap_jsonld":
            assert t.params["sitemap_url"].startswith("https://"), t.company


def test_decision_status_matches_the_collector_choice():
    data = json.loads(PORTALS.read_text("utf-8"))["targets"]
    for row in data:
        decision = row["_decision"]
        assert decision in ("collect", "manual-only", "unsupported"), row["company"]
        assert (decision == "collect") == (row["ats"] != "portal_unsupported"), row["company"]
        if row["ats"] == "portal_unsupported":
            assert (decision == "manual-only") == (row["params"]["status"] == "restricted"), row["company"]


def _doc_rows() -> list[str]:
    return [ln for ln in DOC.read_text("utf-8").splitlines() if ln.startswith("| 2026-")]


def _cells(row: str) -> list[str]:
    return [c.strip() for c in row.strip().strip("|").split("|")]


@pytest.mark.parametrize("name", ATS_TYPES + EMPLOYERS)
def test_doc_has_a_dated_decision_row_with_status_and_evidence(name):
    rows = [_cells(r) for r in _doc_rows() if _cells(r)[1].lower().startswith(name.lower())]
    assert rows, f"docs/portals.md has no dated row for {name}"
    cells = rows[0]
    assert len(cells) == 5, name
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0]), name
    assert any(st in cells[2].lower() for st in STATUSES), f"{name}: no status in {cells[2]!r}"
    assert len(cells[-1]) >= 12, f"{name}: evidence cell is empty"


def test_doc_evidence_sections_quote_robots_and_terms_for_every_not_collected_portal():
    text = DOC.read_text("utf-8")
    for name in ("Amazon", "Google", "Meta", "Apple", "Uber", "Tesla", "Goldman Sachs", "JPMorgan Chase", "Citi"):
        m = re.search(rf"\* \*\*{re.escape(name)}\.\*\*(.*?)(?=\n\* \*\*|\n## )", text, re.S)
        assert m, f"no evidence paragraph for {name}"
        body = m.group(1).lower()
        assert "robots" in body or "robots.txt" in body, name
        assert "manual:" in body and "https://" in body, name


def test_doc_reports_live_request_count_within_budget():
    m = re.search(r"(\d+) requests were made through `PoliteClient`", DOC.read_text("utf-8"))
    assert m and int(m.group(1)) <= 80
