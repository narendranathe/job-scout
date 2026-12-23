"""``requirements-direct.txt`` lists what a live ``sweep`` imports (offline, reads the two files only)."""

import re
from pathlib import Path

from direct.safe import doctor_checks as dc

BACKEND = Path(__file__).resolve().parents[2]
DIRECT_TXT = BACKEND / "requirements-direct.txt"
RUNTIME_TXT = BACKEND / "requirements.txt"


def requirement_lines(path):
    """name -> (version spec, trailing comment) for every requirement line."""
    out = {}
    for raw in path.read_text("utf-8").splitlines():
        body, _, comment = raw.partition("#")
        m = re.match(r"^\s*([A-Za-z0-9_.\-]+)\s*(.*?)\s*$", body)
        if m:
            out[m.group(1).lower()] = (m.group(2), comment.strip())
    return out


def test_live_sweeps_get_requests_from_requirements_direct():
    direct = requirement_lines(DIRECT_TXT)
    assert "requests" in direct, "a live sweep imports requests (the real HTTP transport)"
    spec, comment = direct["requests"]
    assert spec == requirement_lines(RUNTIME_TXT)["requests"][0] == ">=2.31.0"      # the same spec as requirements.txt
    assert "live sweep" in comment and "import" in comment


def test_the_other_optional_packages_are_still_listed():
    assert {"sqlite-vec", "fastembed", "mcp", "pyyaml", "requests"} <= set(requirement_lines(DIRECT_TXT))


def test_doctor_reads_the_requests_minimum_like_any_other():
    assert ("requests", "2.31.0") in dc._requirement_minimums(DIRECT_TXT)
