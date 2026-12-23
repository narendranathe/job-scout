"""``python -m direct calibrate --target-pass-count N`` - a cut-off chosen by count (offline).

Synthetic data only: roles are ``ExampleCo`` rows on ``jobs.example.test`` with made-up
scores; the profile file holds placeholder values plus SECRET-style sentinels.
"""

import json
import logging
import os
import stat
from datetime import datetime, timezone

import pytest

from direct import store
from direct.cli import main
from direct.config import load_candidate
from direct.models import NormalizedRole
from direct.scoring import calibration, labels
from direct.testing import SYNTHETIC_CANDIDATE

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
EMBEDDER = "fake-embedder-v1"
SENTINEL_TITLE = "SECRET-TITLE-Quantum Plumber"
SENTINEL_COMPANY = "SECRET-COMPANY-Initech"
SENTINEL_HOST = "secret-host.example.test"


def add(conn, n, score, *, verdict=None, lane=True, embedder=EMBEDDER, title_only=False, scored=True,
        closed=False, title=None, company="ExampleCo", host="jobs.example.test"):
    role = NormalizedRole(url=f"https://{host}/count/{n}", company=company, title=title or f"Data Engineer {n}",
                          location="Fakeville", ats="examplehub", description="")
    reasons = []
    if scored:
        reasons.append({"stage": "semantic", "rule": "SEM_PASS" if score >= 0.6 else "SEM_LOW", "detail": "x",
                        "score": score, "cosine": round(0.3 + 0.5 * score, 4), "embedder": embedder, "lane_title": lane})
    if title_only:
        reasons.append({"stage": "semantic", "rule": "SEM_TITLE_ONLY", "detail": "x", "embedder": embedder})
    store.upsert_role(conn, role, NOW, verdict=verdict or ("PASS" if score >= 0.6 else "LOW"), score=score,
                      status="new", reasons=reasons)
    if closed:
        conn.execute("UPDATE roles SET closed_at = ?, status = 'closed' WHERE url = ?", ("2026-12-15T00:00:00Z", role.url))
    return role.url


def fill(conn, scores, *, start=0, **kw):
    for i, s in enumerate(scores):
        add(conn, start + i, s, **kw)
    return start + len(scores)


@pytest.fixture
def cand(tmp_path):
    p = tmp_path / "candidate.local.json"
    data = json.loads(json.dumps(SYNTHETIC_CANDIDATE))
    data["thresholds"] = {"pass": 0.62, "lane_floor": 0.35}
    data["_comment"] = "synthetic"
    p.write_text(json.dumps(data, indent=2), "utf-8")
    os.chmod(p, 0o600)
    return p


@pytest.fixture
def labels_path(tmp_path, monkeypatch):
    """Point the labels default at a path that must stay absent; any read or write of labels fails."""
    p = tmp_path / "must-not-exist" / "labels.local.jsonl"
    monkeypatch.setenv("DIRECT_LABELS_PATH", str(p))

    def boom(*a, **k):
        raise AssertionError("--target-pass-count must not touch the labels file")

    for name in ("load_labels", "append_label", "default_path", "select_roles"):
        monkeypatch.setattr(labels, name, boom)
    return p


def thousandths(n, low=0.300):
    """n distinct scores low, low+0.001, ... (3 decimals)."""
    return [round(low + 0.001 * i, 3) for i in range(n)]


def run_cli(db_path, cand, *extra):
    return main(["--db", db_path, "calibrate", "--candidate", str(cand), *extra])


def report_json(capsys):
    out = capsys.readouterr().out
    return json.loads(out.split("\n(report only")[0])


# ------------------------------------------------------------------ the numbers


def test_report_counts_on_distinct_scores(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))                       # 0.300 .. 0.699
    assert run_cli(db_path, cand, "--target-pass-count", "40", "--json") == 0
    rep = report_json(capsys)
    assert rep["eligible"] == 400 and rep["target"] == 40
    assert rep["proposed_pass"] == 0.66                  # smallest 3-decimal t with <= 40 roles at or above it
    assert rep["passing_proposed"] == 40
    assert rep["proposed_lane_floor"] == 0.58            # the role at rank 3 * 40 = 120 scores 0.580
    assert rep["current_pass"] == 0.62 and rep["passing_current"] == 80
    assert rep["current_lane_floor"] == 0.35
    assert rep["warnings"] == [] and rep["takes_all"] is False


def test_text_report_lines(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    assert run_cli(db_path, cand, "--target-pass-count", "40") == 0
    out = capsys.readouterr().out
    assert "400 eligible" in out
    assert "current" in out and "0.620" in out and "0.350" in out
    assert "proposed" in out and "0.660" in out and "0.580" in out
    assert "40 of 400" in out and "80 of 400" in out
    assert "WARNING" not in out
    assert out.rstrip().splitlines()[-1] == "(report only: nothing was changed. Use --write.)"


def test_ties_make_the_actual_count_lower_than_the_target(tmp_db, db_path, cand, capsys, labels_path):
    # 10 at 0.9, 30 at 0.8, 280 at 0.5: no 3-decimal cut-off keeps exactly 25
    fill(tmp_db, [0.9] * 10 + [0.8] * 30 + [0.5] * 280)
    assert run_cli(db_path, cand, "--target-pass-count", "25", "--json") == 0
    rep = report_json(capsys)
    assert rep["proposed_pass"] == 0.801 and rep["passing_proposed"] == 10      # not 25
    assert rep["proposed_lane_floor"] == 0.5                                     # rank 75 scores 0.5
    assert run_cli(db_path, cand, "--target-pass-count", "25") == 0
    assert "10 of 320" in capsys.readouterr().out                                # the report prints the real count


def test_target_exactly_at_a_tie_boundary(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, [0.9] * 10 + [0.8] * 30 + [0.5] * 280)
    assert run_cli(db_path, cand, "--target-pass-count", "40", "--json") == 0
    rep = report_json(capsys)
    assert rep["proposed_pass"] == 0.501 and rep["passing_proposed"] == 40


def test_four_decimal_scores_use_the_next_three_decimal_value(tmp_db, db_path, cand, capsys, labels_path):
    scores = [round(0.5 + 0.0007 * i, 4) for i in range(300)]       # 0.5000 .. 0.7093 step 0.0007
    fill(tmp_db, scores)
    assert run_cli(db_path, cand, "--target-pass-count", "30", "--json") == 0
    rep = report_json(capsys)
    ordered = sorted(scores, reverse=True)
    boundary = ordered[30]                                           # the first role that must fail
    assert rep["proposed_pass"] > boundary
    assert round(rep["proposed_pass"] - 0.001, 3) <= boundary        # and no smaller 3-decimal value works
    assert rep["passing_proposed"] == sum(1 for s in scores if s >= rep["proposed_pass"]) <= 30


def test_target_equal_to_eligible_passes_everything(tmp_db, db_path, cand, capsys, labels_path):
    scores = [round(0.4004 + 0.003 * i, 4) for i in range(100)]
    fill(tmp_db, scores)
    assert run_cli(db_path, cand, "--target-pass-count", "100", "--json") == 0
    rep = report_json(capsys)
    assert rep["takes_all"] is True
    assert rep["proposed_pass"] == 0.4 and rep["passing_proposed"] == 100        # lowest score 0.4004 rounded DOWN
    assert rep["proposed_lane_floor"] == 0.4
    assert run_cli(db_path, cand, "--target-pass-count", "100") == 0
    assert "every eligible role passes" in capsys.readouterr().out


def test_pure_function_takes_everything_at_the_eligible_count_and_refuses_above_it():
    rows = [(f"u{i}", 0.5 + 0.001 * i, None, True, "e", False) for i in range(120)]
    rep = calibration.calibrate_by_count(rows, target=120, current_pass=0.62, current_lane_floor=0.35, embedder="e")
    assert rep.takes_all and rep.passing_proposed == 120 and rep.proposed_pass == 0.5
    assert rep.proposed_lane_floor <= rep.proposed_pass
    for bad in (121, 0, -1):
        with pytest.raises(calibration.CalibrationRefused):
            calibration.calibrate_by_count(rows, target=bad, current_pass=0.62, current_lane_floor=0.35)


def test_lane_floor_is_never_above_the_pass_and_uses_rank_three_n(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    assert run_cli(db_path, cand, "--target-pass-count", "100", "--json") == 0
    rep = report_json(capsys)
    assert rep["proposed_pass"] == 0.6                                # top 100 = 0.600 .. 0.699
    assert rep["proposed_lane_floor"] == 0.4                          # rank min(300, 400) = 300 -> 0.400
    assert rep["proposed_lane_floor"] <= rep["proposed_pass"]


def test_a_tie_at_the_very_top_cannot_be_cut(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, [1.0] * 150 + [0.5] * 150)
    assert run_cli(db_path, cand, "--target-pass-count", "20") == 1
    assert "refused" in capsys.readouterr().out


# ------------------------------------------------------------------ refusals and usage errors


@pytest.mark.parametrize("n", ["0", "-4"])
def test_target_below_one_is_refused(n, tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    assert run_cli(db_path, cand, f"--target-pass-count={n}") == 1
    assert "refused" in capsys.readouterr().out


def test_target_above_eligible_is_refused(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(150))
    assert run_cli(db_path, cand, "--target-pass-count", "151") == 1
    assert "150 eligible" in capsys.readouterr().out


def test_non_integer_target_is_a_usage_error(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    with pytest.raises(SystemExit) as exc:
        run_cli(db_path, cand, "--target-pass-count", "2.5")
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        run_cli(db_path, cand, "--target-pass-count", "many")
    assert exc.value.code == 2


def test_fewer_than_100_eligible_roles_is_refused(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(99))
    assert run_cli(db_path, cand, "--target-pass-count", "10") == 1
    out = capsys.readouterr().out
    assert "refused" in out and "run a sweep first" in out and "99 eligible" in out


def test_exactly_100_eligible_roles_is_accepted(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(100))
    assert run_cli(db_path, cand, "--target-pass-count", "10") == 0


def test_a_missing_database_is_refused_and_not_created(tmp_path, cand, capsys, labels_path):
    missing = tmp_path / "no-such.db"
    assert run_cli(str(missing), cand, "--target-pass-count", "10") == 1
    assert "run a sweep first" in capsys.readouterr().out
    assert not missing.exists()


def _make_unusable_db(kind, path):
    if kind == "empty":
        path.write_bytes(b"")
    elif kind == "junk":
        path.write_bytes(b"this is not a sqlite database, just junk bytes\n" * 400)
    else:                                                  # "no-roles-table": SQLite, but not a direct database
        import sqlite3

        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE unrelated (x INTEGER)")
        conn.commit()
        conn.close()


@pytest.mark.parametrize("kind", ["empty", "junk", "no-roles-table"])
def test_an_unusable_database_file_is_refused_like_a_missing_one(kind, tmp_path, cand, capsys, labels_path):
    bad = tmp_path / "not-a-direct.db"
    _make_unusable_db(kind, bad)
    before = bad.read_bytes()
    assert run_cli(str(bad), cand, "--target-pass-count", "10") == 1
    captured = capsys.readouterr()
    assert captured.out.strip() == "calibrate refused: no readable database with scored roles: run a sweep first"
    assert "Traceback" not in captured.err
    assert bad.read_bytes() == before                      # never created, migrated or modified


@pytest.mark.parametrize("extra", [["--maybe-as", "keep"], ["--maybe-as", "ignore"], ["--include-title-only"],
                                   ["--labels", "somewhere.jsonl"]])
def test_label_flags_are_rejected_with_a_target(extra, tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    with pytest.raises(SystemExit) as exc:
        run_cli(db_path, cand, "--target-pass-count", "40", *extra)
    assert exc.value.code == 2
    assert "not allowed with argument --target-pass-count" in capsys.readouterr().err


def test_label_flags_still_work_without_a_target(tmp_db, db_path, cand, tmp_path, capsys):
    # label-based mode keeps its flags (and the refusal for too few labels) when no target is given
    lab = tmp_path / "labels.local.jsonl"
    assert main(["--db", db_path, "calibrate", "--labels", str(lab), "--candidate", str(cand),
                 "--maybe-as", "keep", "--include-title-only"]) == 1
    assert "at least 30" in capsys.readouterr().out


def test_unreadable_candidate_file_is_exit_two(tmp_db, db_path, tmp_path, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    broken = tmp_path / "broken.local.json"
    broken.write_text("{not json", "utf-8")
    assert run_cli(db_path, broken, "--target-pass-count", "40") == 2
    assert "cannot run" in capsys.readouterr().out


# ------------------------------------------------------------------ eligibility (shared with label mode)


def test_eligibility_leaves_out_closed_knocked_out_unscored_title_only_and_other_embedders(
        tmp_db, db_path, cand, capsys, labels_path):
    n = fill(tmp_db, thousandths(120))                                   # 120 usable
    n = fill(tmp_db, [0.9, 0.91], start=n, closed=True)                  # closed: not counted anywhere
    n = fill(tmp_db, [0.95] * 3, start=n, verdict="KNOCKOUT")            # knocked out
    n = fill(tmp_db, [0.95] * 2, start=n, verdict="UNSCORED")            # unscored
    n = fill(tmp_db, [0.95] * 4, start=n, scored=False, verdict="MAYBE")  # never semantically scored
    n = fill(tmp_db, [0.95] * 5, start=n, title_only=True)               # scored from the title alone
    n = fill(tmp_db, [0.95] * 6, start=n, embedder="other-embedder")     # another embedder
    assert run_cli(db_path, cand, "--target-pass-count", "20", "--json") == 0
    rep = report_json(capsys)
    assert rep["eligible"] == 120 and rep["embedder"] == EMBEDDER
    assert rep["excluded"] == {"knocked out or unscored": 5, "no semantic score": 4,
                               "title-only scores": 5, "another embedder": 6}
    assert rep["proposed_pass"] == 0.4                                    # only the 120 usable roles count
    assert run_cli(db_path, cand, "--target-pass-count", "20") == 0
    assert "left out: knocked out or unscored 5, no semantic score 4, title-only scores 5, another embedder 6" \
        in capsys.readouterr().out


def test_the_most_common_embedder_wins(tmp_db, db_path, cand, capsys, labels_path):
    n = fill(tmp_db, thousandths(130), embedder="model-a")
    fill(tmp_db, thousandths(40), start=n, embedder="model-b")
    assert run_cli(db_path, cand, "--target-pass-count", "10", "--json") == 0
    rep = report_json(capsys)
    assert rep["embedder"] == "model-a" and rep["eligible"] == 130 and rep["excluded"]["another embedder"] == 40


def test_label_mode_and_count_mode_share_one_embedder_rule():
    assert calibration.most_common_embedder(["b", "a", "a", "b"]) == "a"          # tie: the smaller name
    assert calibration.most_common_embedder(["x", "y", "y"]) == "y"
    assert calibration.most_common_embedder([]) is None


# ------------------------------------------------------------------ warnings


def test_few_eligible_roles_warn_that_the_cut_off_is_noisy(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(299))
    assert run_cli(db_path, cand, "--target-pass-count", "20") == 0
    out = capsys.readouterr().out
    assert any(line.startswith("WARNING:") and "the cut-off is noisy" in line for line in out.splitlines())
    fill(tmp_db, thousandths(1, low=0.7), start=299)                    # 300 roles: no longer noisy
    assert run_cli(db_path, cand, "--target-pass-count", "20") == 0
    assert "noisy" not in capsys.readouterr().out


def test_a_large_share_warns_that_most_roles_would_pass(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    assert run_cli(db_path, cand, "--target-pass-count", "100") == 0           # exactly 25 percent: no warning
    assert "WARNING" not in capsys.readouterr().out
    assert run_cli(db_path, cand, "--target-pass-count", "101") == 0           # more than 25 percent
    out = capsys.readouterr().out
    assert any(line.startswith("WARNING:") and "most roles would pass" in line for line in out.splitlines())


def test_json_warnings_are_listed(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(150))
    assert run_cli(db_path, cand, "--target-pass-count", "100", "--json") == 0
    warnings = report_json(capsys)["warnings"]
    assert len(warnings) == 2 and any("noisy" in w for w in warnings) and any("most roles would pass" in w for w in warnings)


# ------------------------------------------------------------------ report only / --write


def test_report_mode_writes_nothing_and_never_touches_labels(tmp_db, db_path, cand, tmp_path, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    before = cand.read_bytes()
    rows_before = tmp_db.execute("SELECT COUNT(*) FROM roles").fetchone()[0]
    assert run_cli(db_path, cand, "--target-pass-count", "40") == 0
    assert cand.read_bytes() == before
    assert not list(cand.parent.glob("*.bak-*")) and not list(cand.parent.glob("*.tmp"))
    assert not labels_path.exists() and not labels_path.parent.exists()
    assert tmp_db.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == rows_before


def test_write_updates_both_keys_with_backup_and_keeps_everything_else(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    original = cand.read_text("utf-8")
    assert run_cli(db_path, cand, "--target-pass-count", "40", "--write") == 0
    new = load_candidate(cand)
    assert new.thresholds.pass_ == 0.66 and new.thresholds.lane_floor == 0.58
    data = json.loads(cand.read_text("utf-8"))
    expected = json.loads(original)
    expected["thresholds"] = {"pass": 0.66, "lane_floor": 0.58}
    assert data == expected                                                  # every other key survives
    backups = list(cand.parent.glob("candidate.local.json.bak-*"))
    assert len(backups) == 1 and backups[0].read_text("utf-8") == original
    assert stat.S_IMODE(os.stat(cand).st_mode) == 0o600                      # file mode kept
    out = capsys.readouterr().out
    assert backups[0].name in out and "wrote thresholds.pass 0.660" in out and "lane_floor 0.580" in out
    assert "report only" not in out
    assert not labels_path.exists()


def test_write_keeps_a_wider_file_mode_too(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(400))
    os.chmod(cand, 0o640)
    assert run_cli(db_path, cand, "--target-pass-count", "40", "--write") == 0
    assert stat.S_IMODE(os.stat(cand).st_mode) == 0o640


def test_write_needs_an_existing_candidate_file(tmp_db, db_path, tmp_path, capsys, monkeypatch, labels_path):
    fill(tmp_db, thousandths(400))
    missing = tmp_path / "nope.local.json"
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(missing))                # load falls back to the tracked example
    assert main(["--db", db_path, "calibrate", "--target-pass-count", "40", "--write"]) == 2
    assert "not written" in capsys.readouterr().out
    assert not missing.exists()


def test_write_failure_is_exit_two(tmp_db, db_path, cand, capsys, monkeypatch, labels_path):
    fill(tmp_db, thousandths(400))

    def deny(*a, **k):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(calibration, "write_thresholds", deny)
    assert run_cli(db_path, cand, "--target-pass-count", "40", "--write") == 2
    assert "not written" in capsys.readouterr().out


def test_refusal_never_writes(tmp_db, db_path, cand, capsys, labels_path):
    fill(tmp_db, thousandths(50))
    before = cand.read_bytes()
    assert run_cli(db_path, cand, "--target-pass-count", "10", "--write") == 1
    assert cand.read_bytes() == before and not list(cand.parent.glob("*.bak-*"))


# ------------------------------------------------------------------ privacy


def test_no_title_company_url_or_profile_value_in_any_output(tmp_db, db_path, tmp_path, capsys, caplog, labels_path):
    secret = json.loads(json.dumps(SYNTHETIC_CANDIDATE))
    secret["lane_titles"] = ["SECRET-LANE-TITLE"]
    secret["skills"]["claimed"] = ["SECRET-SKILL"]
    secret["comp"]["currency"] = "SEC"
    secret["profile_text_path"] = str(tmp_path / "SECRET-resume-text.txt")
    secret["thresholds"] = {"pass": 0.62, "lane_floor": 0.35}
    cand = tmp_path / "secret-candidate.local.json"
    cand.write_text(json.dumps(secret, indent=2), "utf-8")
    for i, score in enumerate(thousandths(400)):
        add(tmp_db, i, score, title=SENTINEL_TITLE, company=SENTINEL_COMPANY, host=SENTINEL_HOST)
    outputs = []
    with caplog.at_level(logging.DEBUG):
        for argv, expected in ((["--target-pass-count", "40"], 0), (["--target-pass-count", "40", "--json"], 0),
                               (["--target-pass-count", "40", "--write"], 0), (["--target-pass-count", "1000"], 1),
                               (["--target-pass-count", "0"], 1)):
            code = main(["--db", db_path, "calibrate", "--candidate", str(cand), *argv])
            captured = capsys.readouterr()
            outputs.append(captured.out + captured.err)
            assert code == expected
    blob = "\n".join(outputs) + "\n".join(r.getMessage() for r in caplog.records)
    for needle in (SENTINEL_TITLE, SENTINEL_COMPANY, SENTINEL_HOST, "SECRET-", "Data Engineer", "ExampleCo",
                   "jobs.example.test", "fakeskill", "resume"):
        assert needle not in blob, needle
    assert "wrote thresholds" in blob
