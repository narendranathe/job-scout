"""``calibrate --write`` refuses when the report carried warnings, unless ``--force`` (offline).

Both modes: the label-based fit and ``--target-pass-count``.  Synthetic data only.
"""

import json
import os
import stat
from datetime import datetime, timezone

import pytest

from direct.cli import main
from direct.config import load_candidate
from direct.testing import SYNTHETIC_CANDIDATE
from tests.direct.test_calibrate_by_count import fill, thousandths
from tests.direct.test_honest_calibrate import seed

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def cand(tmp_path):
    p = tmp_path / "candidate.local.json"
    data = json.loads(json.dumps(SYNTHETIC_CANDIDATE))
    data["thresholds"] = {"pass": 0.62, "lane_floor": 0.35}
    p.write_text(json.dumps(data, indent=2), "utf-8")
    os.chmod(p, 0o600)
    return p


@pytest.fixture
def lab(tmp_path):
    return tmp_path / "labels.local.jsonl"


def by_labels(db_path, lab, cand, *extra):
    return main(["--db", db_path, "calibrate", "--labels", str(lab), "--candidate", str(cand), *extra])


def by_count(db_path, cand, n, *extra):
    return main(["--db", db_path, "calibrate", "--candidate", str(cand), "--target-pass-count", str(n), *extra])


def separable(n_each):
    keeps = [round(0.66 + 0.004 * i, 4) for i in range(n_each)]
    skips = [round(0.20 + 0.012 * i, 4) for i in range(n_each)]
    return keeps, skips


def warning_lines(out):
    return [ln for ln in out.splitlines() if ln.strip().startswith("WARNING")]


# ------------------------------------------------------------------ label-based mode


def test_label_mode_refuses_to_write_on_warnings(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)                                   # 40 labels: "only 40 labels" warning
    before = cand.read_bytes()
    assert by_labels(db_path, lab, cand, "--write") == 1
    out = capsys.readouterr().out
    assert len(warning_lines(out)) >= 1                               # the report did print the warning
    assert "not written" in out and "--force" in out
    assert f"{len(warning_lines(out))} warning" in out                # says how many
    assert "more labels, or more roles from a sweep" in out           # label mode may ask for labels
    assert cand.read_bytes() == before and not list(cand.parent.glob("*.bak-*"))


def test_label_mode_force_overrides_the_refusal(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    assert by_labels(db_path, lab, cand, "--write", "--force") == 0
    out = capsys.readouterr().out
    assert warning_lines(out) and "wrote thresholds.pass" in out and "backup:" in out
    assert load_candidate(cand).thresholds.pass_ != 0.62
    assert len(list(cand.parent.glob("candidate.local.json.bak-*"))) == 1


def test_label_mode_writes_without_force_when_the_report_is_clean(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(30)                                      # 60 labels, cleanly separated
    seed(tmp_db, lab, keeps, skips)
    assert by_labels(db_path, lab, cand) == 0
    clean = capsys.readouterr().out
    assert not warning_lines(clean), clean                             # the premise: this report is clean
    assert by_labels(db_path, lab, cand, "--write") == 0
    assert "wrote thresholds.pass" in capsys.readouterr().out


def test_label_mode_json_output_is_guarded_too(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    before = cand.read_bytes()
    assert by_labels(db_path, lab, cand, "--json", "--write") == 1
    assert "--force" in capsys.readouterr().out and cand.read_bytes() == before


def test_force_without_write_is_a_plain_report(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    before = cand.read_bytes()
    assert by_labels(db_path, lab, cand, "--force") == 0
    assert "dry run" in capsys.readouterr().out and cand.read_bytes() == before


def test_missing_candidate_file_is_still_exit_two_before_the_guard(tmp_db, db_path, lab, tmp_path, capsys, monkeypatch):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(tmp_path / "nope.local.json"))
    assert main(["--db", db_path, "calibrate", "--labels", str(lab), "--write"]) == 2
    assert "does not exist" in capsys.readouterr().out


# ------------------------------------------------------------------ --target-pass-count


def test_count_mode_refuses_to_write_on_warnings(tmp_db, db_path, cand, capsys):
    fill(tmp_db, thousandths(150))                                    # fewer than 300: "the cut-off is noisy"
    before = cand.read_bytes()
    assert by_count(db_path, cand, 10, "--write") == 1
    out = capsys.readouterr().out
    assert len(warning_lines(out)) == 1 and "1 warning" in out and "--force" in out and "not written" in out
    refusal = out.split("not written", 1)[1]
    assert "more roles from a sweep" in refusal and "label" not in refusal   # no labels in count mode
    assert cand.read_bytes() == before and not list(cand.parent.glob("*.bak-*"))


def test_count_mode_counts_every_warning(tmp_db, db_path, cand, capsys):
    fill(tmp_db, thousandths(150))
    assert by_count(db_path, cand, 100, "--write") == 1               # noisy AND most roles would pass
    out = capsys.readouterr().out
    assert len(warning_lines(out)) == 2 and "2 warnings" in out


def test_count_mode_force_overrides_the_refusal(tmp_db, db_path, cand, capsys):
    fill(tmp_db, thousandths(150))
    assert by_count(db_path, cand, 10, "--write", "--force") == 0
    out = capsys.readouterr().out
    assert len(warning_lines(out)) == 1 and "wrote thresholds.pass" in out
    new = load_candidate(cand)
    assert new.thresholds.pass_ == 0.44 and new.thresholds.lane_floor <= new.thresholds.pass_
    assert stat.S_IMODE(os.stat(cand).st_mode) == 0o600


def test_count_mode_writes_without_force_when_clean(tmp_db, db_path, cand, capsys):
    fill(tmp_db, thousandths(400))
    assert by_count(db_path, cand, 40, "--write") == 0
    out = capsys.readouterr().out
    assert not warning_lines(out) and "wrote thresholds.pass 0.660" in out


def test_count_mode_json_is_guarded_too(tmp_db, db_path, cand, capsys):
    fill(tmp_db, thousandths(150))
    before = cand.read_bytes()
    assert by_count(db_path, cand, 10, "--json", "--write") == 1
    assert "--force" in capsys.readouterr().out and cand.read_bytes() == before


def test_count_mode_report_only_with_warnings_is_still_exit_zero(tmp_db, db_path, cand, capsys):
    fill(tmp_db, thousandths(150))
    assert by_count(db_path, cand, 10) == 0
    assert "report only" in capsys.readouterr().out
