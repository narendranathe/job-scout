"""Stream 06: the golden set itself (>= 80 synthetic labelled roles) and its loader (offline)."""

import json
import re
from pathlib import Path

import pytest

from direct.evalkit import GOLDEN_PATH, PROFILE_PATH, THRESHOLDS_PATH
from direct.evalkit.golden import GoldenError, load_golden, parse_golden

ROLE = {"id": "x-1", "group": "g", "title": "Senior Data Engineer", "expect": {"verdict": "PASS"}}


def line(**over):
    d = json.loads(json.dumps(ROLE))
    for k, v in over.items():
        d[k] = v
    return json.dumps(d)


def test_golden_set_has_at_least_80_labelled_roles():
    g = load_golden()
    assert len(g.cases) >= 80
    assert all(c.verdict in {"PASS", "MAYBE", "LOW", "KNOCKOUT"} for c in g.cases)
    assert len({c.id for c in g.cases}) == len(g.cases)
    assert len({c.url for c in g.cases}) == len(g.cases)


def test_golden_set_covers_every_required_scenario():
    g = load_golden()
    groups = g.groups()
    for needed in ("lane_titles", "seniority_edges", "junior_manager_cuts", "sponsorship_phrasing", "comp_floor_edges",
                   "duplicates", "near_duplicates_distinct", "jd_language_mismatch", "applied_registry"):
        assert groups.get(needed, 0) >= 4, needed
    # the specific traps the brief calls out
    titles = {c.title for c in g.cases}
    assert any("Principal" in t for t in titles) and any("Intern" in t for t in titles)
    assert any(c.must_keep and c.group == "sponsorship_phrasing" for c in g.cases)  # negated phrasing
    assert any(c.comp_max == 77776 for c in g.cases) and any(c.comp_max == 77777 for c in g.cases)  # floor edge
    assert any(c.comp_currency == "EUR" for c in g.cases)
    assert any(c.dedupe == "DUP_SOURCE" for c in g.cases) and any(c.dedupe == "DUP_APPLIED" for c in g.cases)
    assert any(c.dedupe == "none" and c.group == "near_duplicates_distinct" for c in g.cases)
    assert sum(1 for c in g.cases if c.group == "jd_language_mismatch" and c.verdict == "MAYBE") >= 4


def test_golden_labels_every_expected_rule_code_from_the_reasons_vocabulary():
    g = load_golden()
    rules = {r for c in g.cases for r in c.reasons}
    assert {"KO_SPONSORSHIP_REFUSED", "KO_COMP_BELOW_FLOOR", "KO_SENIORITY_JUNIOR", "KO_SENIORITY_MANAGER",
            "KO_TITLE_REJECT_TERM", "KO_SENIORITY_ABOVE_MAX", "KO_SENIORITY_BELOW_MIN", "KO_HARD_GAP_REQUIRED",
            "KO_CLEARANCE_REQUIRED", "KO_CITIZENSHIP_REQUIRED", "KO_LOCATION_COUNTRY"} <= rules


def test_must_keep_cases_are_never_expected_to_be_knockouts():
    g = load_golden()
    assert sum(c.must_keep for c in g.cases) >= 20
    assert not [c.id for c in g.cases if c.must_keep and c.verdict == "KNOCKOUT"]


def test_duplicate_cases_have_a_canonical_copy_in_the_first_wave():
    g = load_golden()
    dups = [c for c in g.cases if c.dedupe == "DUP_SOURCE"]
    assert dups and all(c.wave == 1 for c in dups)
    for c in dups:
        assert any(o.company == c.company and o.wave == 0 for o in g.cases), c.id


# ------------------------------------------------------------------ R5 / A6: synthetic only


def test_golden_and_fixtures_contain_only_synthetic_data():
    """06-A6: no real registry / Notion data anywhere; every URL is on a reserved/example host
    or a public ATS host with an invented slug, and no personal identifiers appear."""
    allowed_hosts = re.compile(
        r"https?://(?:[a-z0-9.-]*\.)?(?:example\.test|greenhouse\.io|lever\.co|ashbyhq\.com|myworkdayjobs\.com|"
        r"myworkdaysite\.com|smartrecruiters\.com|notion\.so|linkedin\.com|indeed\.com|icims\.com|eightfold\.ai|"
        r"oraclecloud\.com|taleo\.net|workable\.com|bamboohr\.com|jobvite\.com)(?:[/:?#]|$)", re.I)
    roots = [GOLDEN_PATH, PROFILE_PATH, Path(__file__).parent / "fixtures" / "dedupe", Path(__file__).parent / "fixtures" / "eval"]
    files = []
    for root in roots:
        files += [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
    assert files
    for path in files:
        text = path.read_text("utf-8")
        assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text), f"email-like text in {path.name}"
        for url in re.findall(r"https?://[^\s\"'<>)\],]+", text):
            assert allowed_hosts.match(url), f"unexpected host in {path.name}: {url[:40]}"


def test_golden_urls_use_invented_company_slugs():
    g = load_golden()
    real_names = re.compile(r"paypal|walmart|palo ?alto|google|amazon|microsoft|meta\b|netflix|stripe|openai|anthropic", re.I)
    blob = json.dumps([vars(c) for c in g.cases], default=sorted) + json.dumps([vars(a) for a in g.applied])
    assert not real_names.search(blob)


def test_golden_file_has_no_candidate_facts_beyond_the_synthetic_profile():
    text = GOLDEN_PATH.read_text("utf-8").lower() + PROFILE_PATH.read_text("utf-8").lower()
    for marker in ("visa status", "h1b", "green card", "stem opt", "resume text"):
        assert marker not in text


def test_thresholds_file_is_well_formed():
    data = json.loads(THRESHOLDS_PATH.read_text("utf-8"))
    for key in ("min_cases", "rule_precision_min", "rule_recall_min", "false_knockout_rate_max", "pass_precision_min",
                "pass_recall_min", "dedupe_accuracy_min", "false_merges_max", "invariants_must_pass"):
        assert key in data
    assert data["false_knockout_rate_max"] == 0 and data["min_cases"] >= 80


# ------------------------------------------------------------------ parser


def test_parser_accepts_comments_and_blank_lines():
    g = parse_golden("# c\n\n" + line() + "\n")
    assert len(g.cases) == 1 and g.cases[0].company == "Example x-1"
    assert g.cases[0].url == "https://jobs.example.test/example-x-1/x-1"


@pytest.mark.parametrize("bad,msg", [
    ("not json", "not valid JSON"),
    ("[1]", "expected an object"),
    (json.dumps({"title": "t"}), "missing string 'id'"),
    (line(expect={"verdict": "MAYBE?"}), "expect.verdict"),
    (line(expect={"verdict": "KNOCKOUT"}), "must list its expected reason"),
    (line(expect={"verdict": "PASS", "reasons": ["KO_X"]}), "only KNOCKOUT"),
    (line(expect={"verdict": "KNOCKOUT", "reasons": ["NOT_KO"]}), "KO_ rule codes"),
    (line(expect={"verdict": "PASS", "dedupe": "maybe"}), "expect.dedupe"),
    (line(wave=2), "'wave'"),
    (json.dumps({"id": "a", "kind": "applied", "source": "email"}), "source"),
    (json.dumps({"id": "a", "kind": "weird"}), "unknown kind"),
])
def test_parser_rejects_malformed_lines_naming_the_line(bad, msg):
    with pytest.raises(GoldenError) as err:
        parse_golden(bad)
    assert msg in str(err.value) and "line 1" in str(err.value)


def test_parser_rejects_duplicate_ids_and_urls():
    with pytest.raises(GoldenError, match="duplicate id"):
        parse_golden(line() + "\n" + line())
    with pytest.raises(GoldenError, match="share a url"):
        parse_golden(line(url="https://jobs.example.test/a") + "\n" + line(id="x-2", url="https://jobs.example.test/a"))


def test_load_golden_reports_unreadable_files(tmp_path):
    with pytest.raises(GoldenError, match="cannot read"):
        load_golden(tmp_path / "missing.jsonl")
