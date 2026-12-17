import copy
import json
from pathlib import Path

import pytest

from direct import config
from direct.config import ConfigError, candidate_from_dict, load_candidate, load_targets
from direct.testing import SYNTHETIC_CANDIDATE


def write(path: Path, obj) -> Path:
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path


def test_example_candidate_loads_flagged_as_example():
    cand = load_candidate()
    assert cand.is_example is True
    assert cand.source.endswith("candidate.example.json")
    assert cand.lane_titles and cand.thresholds.pass_ == 0.62


def test_example_file_has_comment_and_only_placeholder_markers():
    raw = json.loads(config.EXAMPLE_CANDIDATE_PATH.read_text("utf-8"))
    assert "candidate.local.json" in raw["_comment"]
    assert all(s.startswith("example-") for s in raw["skills"]["claimed"] + raw["skills"]["never_claim"]
               + raw["skills"]["hard_gaps"] + raw["skills"]["in_progress"])
    assert raw["profile_text_path"] is None and raw["registry_path"] is None


def test_env_path_wins_and_is_not_example(tmp_path, monkeypatch):
    path = write(tmp_path / "mine.json", SYNTHETIC_CANDIDATE)
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(path))
    cand = load_candidate()
    assert cand.is_example is False and cand.source == str(path)
    assert cand.skills.never_claim == ["fakeskill-never"]


def test_missing_env_path_falls_back_to_example(monkeypatch, tmp_path):
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(tmp_path / "nope.json"))
    assert load_candidate().is_example is True


def test_explicit_missing_path_is_an_error(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_candidate(tmp_path / "nope.json")


def test_local_candidate_file_is_gitignored():
    import subprocess

    root = Path(__file__).resolve().parents[3]
    res = subprocess.run(["git", "check-ignore", "backend/direct/candidate.local.json"],
                         cwd=root, capture_output=True, text=True)
    assert res.returncode == 0, "candidate.local.json must be gitignored"
    gi = (root / ".gitignore").read_text()
    for entry in ("backend/direct/direct.db*", "backend/direct/.cache/", "backend/direct/targets/local.json",
                  "frontend/public/direct-coverage.json", "frontend/public/direct-roles/"):
        assert entry in gi


def test_strict_validation_messages():
    base = copy.deepcopy(SYNTHETIC_CANDIDATE)

    def bad(mutator, match):
        data = copy.deepcopy(base)
        mutator(data)
        with pytest.raises(ConfigError, match=match):
            candidate_from_dict(data, source="x.json")

    bad(lambda d: d.update(lane_titel=["x"]), r"lane_titel: unknown key")
    bad(lambda d: d["comp"].update(target="lots"), r"comp\.target: expected a number")
    bad(lambda d: d["seniority"].update(min="wizard"), r"seniority\.min")
    bad(lambda d: d["seniority"].update(min="staff", max="senior"), r"min must not be above max")
    bad(lambda d: d.update(lane_titles=[]), r"lane_titles")
    bad(lambda d: d.update(lane_titles="data engineer"), r"lane_titles: expected a list")
    bad(lambda d: d["thresholds"].update({"pass": 1.5}), r"thresholds\.pass")
    bad(lambda d: d["thresholds"].update(lane_floor=0.9), r"lane_floor must not exceed pass")
    bad(lambda d: d["locations"].update(allow_remote="yes"), r"locations\.allow_remote: expected true/false")
    bad(lambda d: d["skills"].update(never_claim=["FAKESKILL-A"]), r"both claimed and never_claim")
    bad(lambda d: d["models"].update(embedder="gpt"), r"models\.embedder")
    bad(lambda d: d["comp"].update(target=10, relaxed_floor=20), r"relaxed_floor must not exceed target")
    bad(lambda d: d.pop("lane_titles"), r"lane_titles: required key is missing")
    bad(lambda d: d["skills"].update(claimed=[1]), r"skills\.claimed\[0\]")
    with pytest.raises(ConfigError, match="x.json"):
        candidate_from_dict({"lane_titles": ["a"], "bogus": 1}, source="x.json")


def test_invalid_json_gives_line_number(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{\n  \"lane_titles\": [\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid JSON"):
        load_candidate(p)


def test_minimal_candidate_uses_defaults():
    cand = candidate_from_dict({"lane_titles": ["data engineer"]})
    assert cand.comp.currency == "USD" and cand.models.embedder == "fastembed"


# ------------------------------------------------------------------ targets --


def target(company, ats="greenhouse", **kw):
    return {"company": company, "ats": ats, **kw}


def test_target_merge_precedence_seed_ats_portals_local(tmp_path):
    write(tmp_path / "seed.json", {"targets": [
        target("A", params={"slug": "a-seed"}, tier=2),
        target("B", params={"slug": "b"}),
        target("C", params={"slug": "c"}),
    ]})
    write(tmp_path / "ats.json", [target("A", params={"slug": "a-ats", "extra": 1}), target("D", "lever", params={"slug": "d"})])
    write(tmp_path / "portals.json", {"targets": [target("A", tier=1), target("E", "eightfold", params={"host": "e.example.test"})]})
    write(tmp_path / "zzz-other.json", [target("B", tier=0)])
    write(tmp_path / "local.json", [target("A", access={"enabled": False, "note": "mine"}), target("C", "workday", params={"slug": "c2"})])
    ts = load_targets(tmp_path)
    a = ts.get("A")
    assert a.params == {"slug": "a-ats", "extra": 1}  # ats beat seed, params merged key-wise
    assert a.tier == 1  # portals beat ats/seed
    assert a.enabled is False and a.access["note"] == "mine" and a.access["tos"] == "unreviewed"
    assert ts.get("B").tier == 0  # other files sit between portals and local
    assert ts.get("C").ats == "workday" and ts.get("C").params == {"slug": "c2"}  # ats change replaces params
    assert [t.company for t in ts] == ["A", "B", "C", "D", "E"]
    assert ts.sources["A"] == "seed,ats,portals,local"
    by = ts.by_ats()
    assert {t.company for t in by["eightfold"]} == {"E"} and {t.company for t in by["lever"]} == {"D"}
    assert "A" not in [t.company for t in ts.enabled()]


def test_target_validation_errors(tmp_path):
    for bad, match in (
        ([{"company": "", "ats": "x"}], "company"),
        ([{"company": "A"}], "ats"),
        ([target("A", tier=9)], "tier"),
        ([target("A", params=[1])], "params"),
        ([target("A", access={"enabled": "no"})], "enabled"),
        ([target("A", access={"mystery": 1})], "access keys"),
        ([target("A", bogus=1)], "unknown key"),
        ([target("A"), target("A")], "duplicate"),
    ):
        d = tmp_path / str(abs(hash(match)))
        d.mkdir(exist_ok=True)
        write(d / "seed.json", bad)
        with pytest.raises(ConfigError, match=match):
            load_targets(d)


def test_real_targets_dir_loads_and_covers_companies_py():
    from config.companies import COMPANIES

    ts = load_targets()
    names = {t.company for t in ts}
    non_pw = [c["name"] for c in COMPANIES if c["ats"] != "playwright"]
    assert len(non_pw) > 100
    assert set(non_pw) <= names
    pw = [c["name"] for c in COMPANIES if c["ats"] == "playwright"]
    # a playwright entry in companies.py stays playwright unless the portals file
    # deliberately overrides it with a direct (eightfold, sitemap) or documented
    # unsupported-portal target
    # (PRD #160: the ats layer may also convert one to an ATS target found by triage)
    assert all(ts.get(n).ats == "playwright" or {"ats", "portals"} & set(ts.sources[n].split(",")) for n in pw)
    assert all(ts.get(n) is not None for n in pw)
    for name, wd in (("PayPal", "wd1"), ("Palo Alto Networks", "wd5"), ("Walmart", "wd504")):
        t = ts.get(name)
        assert t is not None and t.ats == "workday" and t.params["wd_instance"] == wd
    assert ts.get("PayPal").params["wd_board"] == "jobs"
    assert ts.get("Palo Alto Networks").params["wd_board"] == "panwexternalcareers"
    assert ts.get("Walmart").params["wd_board"] == "WalmartExternal"
    assert ts.get("Walmart").params["host"] == "walmart.wd504.myworkdayjobs.com"


def test_seed_is_deterministic_and_matches_file():
    assert config.generate_seed() == config.generate_seed()
    on_disk = json.loads((config.TARGETS_DIR / "seed.json").read_text("utf-8"))["targets"]
    assert on_disk == config.generate_seed(), "seed.json is stale: run python -m direct seed-targets"


def test_seed_targets_command_writes_file(tmp_path):
    from direct.cli import main

    out = tmp_path / "seed.json"
    assert main(["seed-targets", "--out", str(out)]) == 0
    assert json.loads(out.read_text("utf-8"))["targets"] == config.generate_seed()
