"""``python -m direct calibrate`` - thresholds from synthetic labels (offline)."""

import json
import logging
import os
import stat
from datetime import datetime, timezone

import pytest

from direct import store
from direct.cli import main
from direct.config import ConfigError, load_candidate
from direct.models import NormalizedRole
from direct.scoring import calibration, labels
from direct.testing import SYNTHETIC_CANDIDATE

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
EMBEDDER = "fake-embedder-v1"


def add(conn, n, score, *, lane=True, embedder=EMBEDDER, title_only=False, scored=True):
    role = NormalizedRole(url=f"https://jobs.example.test/cal/{n}", company="ExampleCo", title=f"Data Engineer {n}",
                          location="Fakeville", ats="examplehub", description="")
    reasons = []
    if scored:
        reasons.append({"stage": "semantic", "rule": "SEM_PASS" if score >= 0.6 else "SEM_LOW", "detail": "x",
                        "score": score, "cosine": round(0.3 + 0.5 * score, 4), "embedder": embedder, "lane_title": lane})
    if title_only:
        reasons.append({"stage": "semantic", "rule": "SEM_TITLE_ONLY", "detail": "x", "embedder": embedder})
    store.upsert_role(conn, role, NOW, verdict="PASS" if score >= 0.6 else "LOW", score=score, status="new", reasons=reasons)
    return role.url


@pytest.fixture
def lab(tmp_path):
    return tmp_path / "labels.local.jsonl"


@pytest.fixture
def cand(tmp_path):
    p = tmp_path / "candidate.local.json"
    data = json.loads(json.dumps(SYNTHETIC_CANDIDATE))
    data["thresholds"] = {"pass": 0.62, "lane_floor": 0.35}
    data["_comment"] = "synthetic"
    p.write_text(json.dumps(data, indent=2), "utf-8")
    return p


def seed(conn, lab, keeps, skips, *, start=0, maybes=()):
    """Roles with the given scores, labelled keep / skip / maybe."""
    n = start
    for label, scores in (("keep", keeps), ("skip", skips), ("maybe", maybes)):
        for s in scores:
            labels.append_label(lab, add(conn, n, s), label, NOW)
            n += 1
    return n


def separable(n_each=20):
    keeps = [round(0.66 + 0.012 * i, 4) for i in range(n_each)]    # 0.66 .. 0.89
    skips = [round(0.20 + 0.017 * i, 4) for i in range(n_each)]    # 0.20 .. 0.52
    return keeps, skips


def run_cli(db_path, lab, cand, *extra):
    return main(["--db", db_path, "calibrate", "--labels", str(lab), "--candidate", str(cand), *extra])


# ------------------------------------------------------------------ refusal


def test_refuses_with_fewer_than_30_labels(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(15)
    seed(tmp_db, lab, keeps[:15], skips[:14])     # 29 labels
    assert len(labels.load_labels(lab)) == 29
    assert run_cli(db_path, lab, cand, "--write") == 1
    out = capsys.readouterr().out
    assert "refused" in out and "at least 30" in out
    assert load_candidate(cand).thresholds.pass_ == 0.62          # untouched
    assert not list(cand.parent.glob("*.bak-*"))


def test_thirty_labels_are_accepted(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(15)
    seed(tmp_db, lab, keeps, skips)
    assert run_cli(db_path, lab, cand) == 0


def test_refuses_without_both_classes(tmp_db, db_path, lab, cand, capsys):
    keeps, _ = separable(30)
    seed(tmp_db, lab, keeps, [])
    assert run_cli(db_path, lab, cand) == 1
    assert "keep and 5 skip" in capsys.readouterr().out


# ------------------------------------------------------------------ round trip


def test_round_trip_reproduces_known_good_thresholds(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    assert run_cli(db_path, lab, cand, "--json") == 0
    rep = json.loads(capsys.readouterr().out.split("\n(dry run")[0])
    assert max(skips) < rep["proposed_pass"] <= min(keeps)         # the known-good separating band
    assert rep["at_proposed"]["fscore"] == 1.0
    assert rep["at_proposed"]["precision"] == 1.0 and rep["at_proposed"]["recall"] == 1.0
    assert rep["proposed_lane_floor"] <= rep["proposed_pass"]
    # the current 0.62 pass threshold sits inside the band too, so it scores 1.0 as well
    assert rep["at_current"]["fscore"] == 1.0
    assert rep["counts_proposed"] == {"PASS": 20, "MAYBE": 20, "LOW": 0}     # all lane titles: skips are MAYBE
    assert rep["holdout"]["available"] is True


def test_write_updates_thresholds_with_backup_and_keeps_other_keys(tmp_db, db_path, lab, cand, capsys):
    # known-good pass threshold 0.75 (keeps >= 0.76, skips <= 0.70), current config says 0.62
    keeps = [round(0.76 + 0.006 * i, 4) for i in range(20)]
    skips = [round(0.30 + 0.02 * i, 4) for i in range(20)]
    seed(tmp_db, lab, keeps, skips + [0.70])
    original = cand.read_text("utf-8")
    assert run_cli(db_path, lab, cand, "--write", "--force") == 0     # 41 labels warn (below 50); --write needs --force
    new = load_candidate(cand)
    assert 0.70 < new.thresholds.pass_ <= 0.76
    assert new.thresholds.lane_floor <= new.thresholds.pass_
    data = json.loads(cand.read_text("utf-8"))
    assert data["_comment"] == "synthetic" and data["lane_titles"] == SYNTHETIC_CANDIDATE["lane_titles"]
    backups = list(cand.parent.glob("candidate.local.json.bak-*"))
    assert len(backups) == 1 and backups[0].read_text("utf-8") == original
    assert "backup:" in capsys.readouterr().out


def test_dry_run_changes_nothing(tmp_db, db_path, lab, cand):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    before = cand.read_text("utf-8")
    assert run_cli(db_path, lab, cand) == 0
    assert cand.read_text("utf-8") == before and not list(cand.parent.glob("*.bak-*"))


def test_write_needs_an_existing_candidate_file(tmp_db, db_path, lab, tmp_path, capsys, monkeypatch):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    missing = tmp_path / "nope.local.json"
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(missing))       # load falls back to the tracked example
    assert main(["--db", db_path, "calibrate", "--labels", str(lab), "--write"]) == 2
    assert "not written" in capsys.readouterr().out
    assert not missing.exists()


def test_write_thresholds_validates_before_touching_the_file(cand):
    before = cand.read_text("utf-8")
    with pytest.raises(ConfigError):
        calibration.write_thresholds(cand, 1.5, 0.3, NOW)
    assert cand.read_text("utf-8") == before and not list(cand.parent.glob("*.bak-*"))


def test_backups_never_collide(cand):
    calibration.write_thresholds(cand, 0.7, 0.4, NOW)
    calibration.write_thresholds(cand, 0.71, 0.41, NOW)
    assert len(list(cand.parent.glob("candidate.local.json.bak-*"))) == 2


def _spy_temp_file(monkeypatch, tmp_name):
    """Record how the temp file is created and its mode just before it replaces the target."""
    seen = {"opens": [], "replace_modes": []}
    real_open, real_replace = os.open, os.replace

    def spy_open(path, flags, mode=0o777, **kw):
        if os.fspath(path).endswith(tmp_name):
            seen["opens"].append((flags, mode))
        return real_open(path, flags, mode, **kw)

    def spy_replace(src, dst, **kw):
        seen["replace_modes"].append(stat.S_IMODE(os.stat(src).st_mode))
        return real_replace(src, dst, **kw)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "replace", spy_replace)
    return seen


def test_temp_file_is_owner_only_from_creation_under_a_permissive_umask(cand, monkeypatch):
    os.chmod(cand, 0o600)
    seen = _spy_temp_file(monkeypatch, "candidate.local.json.tmp")
    old_umask = os.umask(0o022)
    try:
        calibration.write_thresholds(cand, 0.7, 0.4, NOW)
    finally:
        os.umask(old_umask)
    assert len(seen["opens"]) == 1
    flags, mode = seen["opens"][0]
    assert flags & os.O_EXCL and flags & os.O_CREAT and flags & os.O_WRONLY
    assert mode == 0o600                                    # created owner-only, before any content is written
    assert seen["replace_modes"] == [0o600]
    assert seen["replace_modes"][0] & 0o077 == 0            # no group or other bits
    assert stat.S_IMODE(os.stat(cand).st_mode) == 0o600
    assert not list(cand.parent.glob("*.tmp"))


def test_temp_file_takes_the_targets_wider_mode_and_keeps_it(cand, monkeypatch):
    os.chmod(cand, 0o640)
    seen = _spy_temp_file(monkeypatch, "candidate.local.json.tmp")
    old_umask = os.umask(0o022)
    try:
        calibration.write_thresholds(cand, 0.7, 0.4, NOW)
    finally:
        os.umask(old_umask)
    assert seen["opens"][0][1] == 0o600
    assert seen["replace_modes"] == [0o640]
    assert stat.S_IMODE(os.stat(cand).st_mode) == 0o640


def test_a_failed_replace_leaves_no_temp_file_and_the_target_untouched(cand, monkeypatch):
    before = cand.read_bytes()

    def deny(*a, **k):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(os, "replace", deny)
    with pytest.raises(PermissionError):
        calibration.write_thresholds(cand, 0.7, 0.4, NOW)
    assert cand.read_bytes() == before
    assert not list(cand.parent.glob("*.tmp"))


def test_a_stale_temp_file_from_an_earlier_crash_does_not_block_writing(cand):
    stale = cand.with_name(cand.name + ".tmp")
    stale.write_text("left over from a crashed run", "utf-8")
    os.chmod(stale, 0o666)
    calibration.write_thresholds(cand, 0.7, 0.4, NOW)
    assert not stale.exists()
    assert load_candidate(cand).thresholds.pass_ == 0.7


# ------------------------------------------------------------------ the report


def test_report_has_holdout_table_counts_and_warns_on_few_labels(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    run_cli(db_path, lab, cand)
    out = capsys.readouterr().out
    assert "hold-out check" in out and "held-out" in out
    assert "precision" in out and "recall" in out and "F-score" in out
    assert "PASS" in out and "MAYBE" in out and "LOW" in out
    assert "<- proposed pass" in out
    assert "WARNING: only 40 labels" in out          # below 50: no overstated confidence


def test_holdout_is_always_reported_even_when_small(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(15)
    seed(tmp_db, lab, keeps, skips)
    run_cli(db_path, lab, cand)
    assert "hold-out check" in capsys.readouterr().out


def test_holdout_split_is_deterministic_and_partitions(tmp_db):
    samples = [calibration.Sample(f"u{i}", "keep", 0.5, 0.5, True, "e", False) for i in range(200)]
    a, b = calibration.split_holdout(samples)
    assert len(a) + len(b) == 200 and 40 < len(b) < 80
    assert calibration.split_holdout(samples) == (a, b)


def test_noisy_overlapping_labels_get_wide_interval_or_overfit_warning():
    import random

    rng = random.Random(7)
    samples = []
    for i in range(80):   # heavily overlapping classes
        keep = i % 2 == 0
        samples.append(calibration.Sample(f"u{i}", "keep" if keep else "skip",
                                          round(rng.uniform(0.4, 0.8) + (0.04 if keep else 0), 4), None, True, "e", False))
    rep = calibration.calibrate(samples, n_labels=80, current_pass=0.62, current_lane_floor=0.35)
    assert rep.at_proposed.fscore < 0.9
    assert rep.warnings, "overlapping classes must not be reported without any caution"


def test_excludes_title_only_maybe_other_embedders_and_unscored(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(15)
    n = seed(tmp_db, lab, keeps, skips)
    labels.append_label(lab, add(tmp_db, n, 0.1, title_only=True), "keep", NOW)      # title-only: left out
    labels.append_label(lab, add(tmp_db, n + 1, 0.1, embedder="other"), "keep", NOW)   # other embedder
    labels.append_label(lab, add(tmp_db, n + 2, 0.5, scored=False), "skip", NOW)       # never scored
    labels.append_label(lab, add(tmp_db, n + 3, 0.5), "maybe", NOW)                    # maybe: ignored
    assert run_cli(db_path, lab, cand, "--json") == 0
    rep = json.loads(capsys.readouterr().out.split("\n(dry run")[0])
    assert rep["n_labels"] == 34 and rep["n_used"] == 30
    assert rep["excluded"] == {"not stored or not semantically scored": 1, "title-only scores": 1,
                               "another embedder": 1, "maybe (ignored)": 1}
    assert max(skips) < rep["proposed_pass"] <= min(keeps)        # the stray 0.1 keeps did not drag it down


def test_maybe_as_keep_moves_the_threshold(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(15)
    seed(tmp_db, lab, keeps, skips, maybes=[0.58, 0.60, 0.62, 0.64])
    run_cli(db_path, lab, cand, "--json")
    ignore = json.loads(capsys.readouterr().out.split("\n(dry run")[0])["proposed_pass"]
    run_cli(db_path, lab, cand, "--json", "--maybe-as", "keep")
    as_keep = json.loads(capsys.readouterr().out.split("\n(dry run")[0])["proposed_pass"]
    assert as_keep < ignore


def test_hash_embedder_is_flagged(tmp_db, db_path, lab, cand, capsys):
    keeps, skips = separable(15)
    n = 0
    for label, scores in (("keep", keeps), ("skip", skips)):
        for s in scores:
            labels.append_label(lab, add(tmp_db, n, s, embedder="hash-ngram-v1"), label, NOW)
            n += 1
    run_cli(db_path, lab, cand)
    assert "hash stand-in" in capsys.readouterr().out


# ------------------------------------------------------------------ privacy


def test_output_and_logs_carry_no_urls_or_titles(tmp_db, db_path, lab, cand, capsys, caplog):
    keeps, skips = separable(20)
    seed(tmp_db, lab, keeps, skips)
    with caplog.at_level(logging.DEBUG):
        run_cli(db_path, lab, cand, "--write", "--force")             # 40 labels warn; --force keeps the write path covered
    out = capsys.readouterr().out
    assert "jobs.example.test" not in out and "Data Engineer" not in out
    assert [r for r in caplog.records if "jobs.example.test" in r.getMessage()] == []


def test_gitignore_covers_labels_candidate_and_backups():
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    for name in ("labels.local.jsonl", "candidate.local.json", "candidate.local.json.bak-20261216T120000Z"):
        res = subprocess.run(["git", "check-ignore", "-q", f"backend/direct/{name}"], cwd=root)
        assert res.returncode == 0, name


def test_label_loop_to_calibrate_round_trip(tmp_db, db_path, lab, cand, capsys):
    """Piped stdin through the real label loop, then calibrate on what it recorded."""
    import io

    truth = {}
    for i in range(36):
        keep = i % 2 == 0
        score = round(0.70 + 0.005 * i, 4) if keep else round(0.25 + 0.005 * i, 4)
        truth[add(tmp_db, i, score)] = "k" if keep else "s"
    queue = labels.select_roles(tmp_db, lab)
    answers = "".join(truth[r["url"]] + "\n" for r in queue)
    result = labels.label_session(tmp_db, lab, io.StringIO(answers), io.StringIO(), now=NOW)
    assert result.labelled == 36
    capsys.readouterr()
    assert run_cli(db_path, lab, cand, "--json", "--write", "--force") == 0      # 36 labels warn; --write needs --force
    out = capsys.readouterr().out
    rep = json.loads(out[:out.index("\nwrote")].split("\n(dry run")[0])
    assert 0.25 + 0.005 * 35 < rep["proposed_pass"] <= 0.70
    assert load_candidate(cand).thresholds.pass_ == rep["proposed_pass"]


# ------------------------------------------------------------------ lane floor rule


def _samples(keeps, skips, maybes=()):
    out, n = [], 0
    for label, scores in (("keep", keeps), ("skip", skips), ("maybe", maybes)):
        for s in scores:
            out.append(calibration.Sample(f"u{n}", label, s, None, True, "e", False))
            n += 1
    return out


def test_lane_floor_equals_pass_on_cleanly_separable_labels():
    keeps = [round(0.70 + 0.005 * i, 3) for i in range(20)]
    skips = [round(0.30 + 0.005 * i, 3) for i in range(20)]
    rep = calibration.calibrate(_samples(keeps, skips), n_labels=40, current_pass=0.62, current_lane_floor=0.35)
    assert 0.40 < rep.proposed_pass < 0.70
    assert rep.proposed_lane_floor == rep.proposed_pass


def test_lane_floor_drops_to_keep_maybe_roles_scoring_below_pass():
    keeps = [round(0.70 + 0.005 * i, 3) for i in range(20)]
    skips = [round(0.30 + 0.005 * i, 3) for i in range(20)]
    maybes = [round(0.45 + 0.004 * i, 3) for i in range(10)]     # below the fitted pass, above every skip
    rep = calibration.calibrate(_samples(keeps, skips, maybes), n_labels=50, current_pass=0.62,
                                current_lane_floor=0.35, maybe_as="ignore")
    keep_maybe = keeps + maybes
    assert rep.proposed_lane_floor < rep.proposed_pass
    kept = sum(1 for s in keep_maybe if s >= rep.proposed_lane_floor) / len(keep_maybe)
    assert kept >= 0.95
    higher = [t for t in calibration.candidate_thresholds(keep_maybe + [rep.proposed_pass])
              if rep.proposed_lane_floor < t <= rep.proposed_pass]
    assert all(sum(1 for s in keep_maybe if s >= t) / len(keep_maybe) < 0.95 for t in higher)
