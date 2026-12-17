"""PRD #160 slice 5: the decision-first rule for Taleo, iCIMS, SuccessFactors, Phenom and Radancy."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from direct.collectors.base import discover_collectors

DOC = Path(__file__).resolve().parents[2] / "direct" / "docs" / "portals.md"
VENDORS = {
    "Taleo": ("taleo",),
    "iCIMS": ("icims",),
    "SuccessFactors": ("successfactors",),
    "Phenom": ("phenom",),
    "Radancy": ("radancy", "talentbrew"),
}
ALLOWED = ("collect", "manual-only", "unsupported")


def section5_rows() -> dict:
    text = DOC.read_text("utf-8")
    start = text.index("## 5. ATS vendors, second pass")
    block = text[start:]
    rows = {}
    for line in block.splitlines():
        if line.startswith("| 2026-") or re.match(r"^\| \d{4}-\d{2}-\d{2} \|", line):
            cells = [c.strip() for c in line.strip("|").split("|")]
            rows[cells[1].split(" /")[0]] = cells
    return rows


@pytest.fixture(scope="module")
def rows():
    return section5_rows()


def test_every_vendor_has_a_dated_decision_row(rows):
    assert set(rows) == set(VENDORS)
    for name, cells in rows.items():
        assert len(cells) == 6, name
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0]), name
        assert cells[2].split(" ")[0] in ALLOWED, f"{name}: status {cells[2]!r}"


def test_every_row_cites_robots_evidence_and_a_terms_url(rows):
    for name, cells in rows.items():
        robots, terms = cells[4], cells[5]
        assert "robots.txt" in robots and ("HTTP" in robots or "not reachable" in robots), name
        assert re.search(r"https://\S+", terms), f"{name}: no terms URL"
        assert len(terms) > 60, f"{name}: terms evidence is too thin"


def test_a_vendor_collector_exists_only_with_a_collect_decision_and_its_fixtures(rows):
    registry = discover_collectors()
    tests_dir = Path(__file__).parent
    for name, aliases in VENDORS.items():
        built = [a for a in aliases if a in registry]
        decision = rows[name][2].split(" ")[0]
        if built:
            assert decision == "collect", f"{name}: collector registered but the decision is {decision}"
            assert (tests_dir / f"test_breadth_{aliases[0]}.py").exists(), f"{name}: no collector tests"
        else:
            assert decision != "collect", f"{name}: decision says collect but no collector is registered"


def test_the_doc_says_how_many_collectors_were_built():
    assert "five documented decisions, zero new collectors" in " ".join(DOC.read_text("utf-8").split())
