"""Stream 06: the eval runner, its metrics, thresholds and the CLI exit code (offline).

Tests that execute the real stage chain are marked ``needs_stages`` (skipped with
the missing stage named while stream 03 is absent)."""

import json

import pytest

from direct.cli import main
from direct.evalkit import simulate as S
from direct.evalkit.golden import Case, parse_golden
from direct.evalkit.metrics import evaluate, observed_rules
from direct.evalkit.runner import (
    ThresholdsError,
    check_thresholds,
    format_report,
    load_thresholds,
    run_eval,
)
from tests.direct.test_eval_support import default_report, needs_stages

# ------------------------------------------------------------------ metrics (pure)


def case(id, verdict, reasons=(), dedupe=None, must_keep=False, group="g"):
    return Case(id=id, group=group, company=f"C {id}", title="Senior Data Engineer", verdict=verdict,
                reasons=frozenset(reasons), dedupe=dedupe, must_keep=must_keep, url=f"https://jobs.example.test/{id}")


def row(verdict, rules=(), score=0.5):
    return {"verdict": verdict, "score": score, "status": "new", "reasons": [{"stage": "s", "rule": r, "detail": ""} for r in rules]}


def test_metrics_perfect_run():
    cases = [case("a", "KNOCKOUT", ["KO_X"]), case("b", "PASS"), case("c", "LOW")]
    m = evaluate(cases, {"a": row("KNOCKOUT", ["KO_X"]), "b": row("PASS"), "c": row("LOW")})
    assert m.verdict_accuracy == 1.0 and m.pass_precision == m.pass_recall == 1.0
    assert m.rules["KO_X"].precision == m.rules["KO_X"].recall == 1.0
    assert m.false_knockout_rate == 0 and m.failures == []


def test_metrics_missed_knockout_hurts_rule_recall():
    m = evaluate([case("a", "KNOCKOUT", ["KO_X"])], {"a": row("PASS")})
    assert m.rules["KO_X"].recall == 0.0 and m.missed_knockouts == ["a"] and m.pass_fp == 1


def test_metrics_wrong_rule_hurts_precision_and_recall():
    m = evaluate([case("a", "KNOCKOUT", ["KO_X"])], {"a": row("KNOCKOUT", ["KO_Y"])})
    assert m.rules["KO_X"].recall == 0.0 and m.rules["KO_Y"].precision == 0.0
    assert [f.id for f in m.failures] == ["a"]


def test_metrics_false_knockout_rate_is_over_must_keep_cases():
    cases = [case("a", "PASS", must_keep=True), case("b", "PASS", must_keep=True), case("c", "LOW")]
    m = evaluate(cases, {"a": row("KNOCKOUT", ["KO_X"]), "b": row("PASS"), "c": row("LOW")})
    assert m.must_keep_total == 2 and m.must_keep_false_knockouts == ["a"] and m.false_knockout_rate == 0.5
    assert m.false_knockouts == ["a"] and m.false_knockout_rate_all == pytest.approx(1 / 3)


def test_metrics_pass_precision_and_recall():
    cases = [case("a", "PASS"), case("b", "PASS"), case("c", "MAYBE")]
    m = evaluate(cases, {"a": row("PASS"), "b": row("MAYBE"), "c": row("PASS")})
    assert (m.pass_tp, m.pass_fp, m.pass_fn) == (1, 1, 1)
    assert m.pass_precision == 0.5 and m.pass_recall == 0.5


def test_metrics_dedupe_accuracy_false_and_missed_merges():
    cases = [case("a", "PASS", dedupe="DUP_SOURCE"), case("b", "PASS", dedupe="none"), case("c", "PASS", dedupe="DUP_APPLIED"),
             case("d", "PASS")]
    rows = {"a": row("PASS", ["DUP_SOURCE"]), "b": row("PASS", ["DUP_SOURCE"]), "c": row("PASS"), "d": row("PASS", ["DUP_APPLIED"])}
    m = evaluate(cases, rows)
    assert m.dedupe_total == 3 and m.dedupe_correct == 1
    assert sorted(m.false_merges) == ["b", "d"] and m.missed_merges == ["c"]


def test_metrics_a_vanished_role_is_a_failure():
    m = evaluate([case("a", "PASS")], {})
    assert m.failures[0].got == "MISSING" and m.verdict_correct == 0


def test_observed_rules_only_counts_ko_and_dup_families():
    r = row("KNOCKOUT", ["KO_A", "SEM_PASS", "DUP_SOURCE", "TITLE_NOT_LANE"])
    assert observed_rules(r) == {"KO_A", "DUP_SOURCE"}


# ------------------------------------------------------------------ thresholds (pure)


def test_check_thresholds_reports_each_violation():
    m = evaluate([case("a", "KNOCKOUT", ["KO_X"], must_keep=False), case("b", "PASS", must_keep=True)],
                 {"a": row("PASS"), "b": row("KNOCKOUT", ["KO_Z"])})
    out = check_thresholds(m, [], {"min_cases": 5, "rule_recall_min": 0.9, "false_knockout_rate_max": 0.0,
                                   "pass_recall_min": 0.9, "min_cases_per_group": {"zz": 1}})
    text = "\n".join(out)
    assert "min_cases" in text and "KO_X recall" in text and "false-knockout rate on must_keep" in text
    assert "PASS recall" in text and "group 'zz'" in text


def test_check_thresholds_failed_invariants_fail_the_run():
    from direct.evalkit.invariants import InvariantResult

    out = check_thresholds(evaluate([], {}), [InvariantResult("x", False, "broke")], {"invariants_must_pass": True})
    assert out == ["invariant x failed: broke"]
    assert check_thresholds(evaluate([], {}), [InvariantResult("x", False, "broke")], {"invariants_must_pass": False}) == []


def test_load_thresholds_validates(tmp_path):
    assert load_thresholds()["min_cases"] >= 80 and "_comment" not in load_thresholds()
    bad = tmp_path / "t.json"
    bad.write_text("[1]")
    with pytest.raises(ThresholdsError):
        load_thresholds(bad)
    with pytest.raises(ThresholdsError):
        load_thresholds(tmp_path / "missing.json")


# ------------------------------------------------------------------ the real chain


@needs_stages
def test_packaged_golden_set_meets_the_packaged_thresholds():
    report = default_report()
    assert report.passed, report.violations
    m = report.metrics
    assert m.total >= 80
    assert len(m.must_keep_false_knockouts) == 0 and m.false_knockout_rate == 0
    assert m.pass_precision >= 0.9 and m.pass_recall >= 0.9
    assert m.false_merges == [] and m.dedupe_accuracy == 1.0
    assert all(i.passed for i in report.invariants)


@needs_stages
def test_every_rule_in_the_golden_set_has_precision_and_recall_reported():
    rules = default_report().metrics.rules
    assert {"KO_SPONSORSHIP_REFUSED", "KO_COMP_BELOW_FLOOR", "DUP_SOURCE", "DUP_APPLIED"} <= set(rules)
    assert all(s.precision >= 0.95 and s.recall >= 0.95 for s in rules.values())


@needs_stages
def test_lane_title_roles_are_never_dropped_silently():
    from direct.evalkit.invariants import InvariantResult

    inv = {i.name: i for i in default_report().invariants}
    assert isinstance(inv["lane_titles_never_silent"], InvariantResult) and inv["lane_titles_never_silent"].passed


@needs_stages
def test_run_eval_is_deterministic():
    a, b = run_eval(), run_eval()
    assert a.metrics.to_dict() == b.metrics.to_dict()


@needs_stages
def test_report_table_lists_rules_invariants_and_result():
    text = format_report(default_report())
    for needle in ("per-rule", "KO_SPONSORSHIP_REFUSED", "false knockouts (must_keep)", "PASS precision / recall",
                   "dedupe accuracy", "first_seen_at_immutable", "closed_roles", "RESULT: PASS"):
        assert needle in text
    assert "known issue" not in text  # the thin-sweep currency defect is fixed (comp_currency is persisted)


@needs_stages
def test_run_eval_never_touches_the_configured_db_or_network(tmp_path, monkeypatch):
    monkeypatch.setenv("DIRECT_DB_PATH", str(tmp_path / "must-not-exist.db"))
    run_eval()
    assert not (tmp_path / "must-not-exist.db").exists()


@needs_stages
def test_a_stage_that_crashes_invalidates_the_run(monkeypatch):
    import direct.stages.knockouts as K

    monkeypatch.setattr(K.KnockoutsDescStage, "apply", lambda self, ctx, roles: 1 / 0)
    report = run_eval()
    assert not report.passed and any("stage error" in v for v in report.violations)


# ------------------------------------------------------------------ 06-A4: a broken rule fails the eval


@needs_stages
def test_cli_exit_code_is_zero_on_the_healthy_chain(capsys):
    assert main(["eval", "--no-failures"]) == 0
    assert "RESULT: PASS" in capsys.readouterr().out


@needs_stages
def test_broken_description_rule_makes_eval_exit_non_zero(monkeypatch, capsys):
    """A patched knockout that never fires (every sponsorship / clearance / citizenship hit lost)."""
    from direct.scoring import phrases

    monkeypatch.setattr(phrases, "first_real_hit", lambda text, ps: None)
    code = main(["eval"])
    out = capsys.readouterr().out
    assert code == 1
    assert "RESULT: FAIL" in out and "KO_SPONSORSHIP_REFUSED recall" in out and "failing cases" in out


@needs_stages
def test_over_eager_rule_trips_the_false_knockout_threshold(monkeypatch):
    """A patched rule that ignores negation knocks out must_keep roles (target rate: 0)."""
    from direct.scoring import phrases

    real_find = phrases.find_hits
    monkeypatch.setattr(phrases, "first_real_hit", lambda text, ps: next(iter(real_find(text, ps)), None))
    report = run_eval()
    assert not report.passed
    assert report.metrics.must_keep_false_knockouts  # e.g. the negated sponsorship phrasings
    assert any("false-knockout rate on must_keep" in v for v in report.violations)


@needs_stages
def test_broken_title_rule_is_caught(monkeypatch):
    from direct.scoring import titles

    real = titles.term_hit
    monkeypatch.setattr(titles, "term_hit", lambda text, terms: None if "junior" in " ".join(terms).lower() else real(text, terms))
    report = run_eval()
    assert not report.passed and any("KO_SENIORITY_JUNIOR" in v for v in report.violations)


@needs_stages
def test_broken_compensation_floor_is_caught(monkeypatch):
    import direct.stages.knockouts as K

    monkeypatch.setattr(K.KnockoutsDescStage, "_comp", lambda self, ctx, pr, cand: None)
    report = run_eval()
    assert not report.passed and any("KO_COMP_BELOW_FLOOR recall" in v for v in report.violations)


@needs_stages
def test_broken_dedupe_is_caught_in_both_directions(monkeypatch):
    import direct.dedupe.match as M

    monkeypatch.setattr(M, "fuzzy_match", lambda a, b: None)  # fuzzy never merges
    missing = run_eval()
    assert not missing.passed and missing.metrics.missed_merges

    monkeypatch.setattr(M, "fuzzy_match", lambda a, b: "fuzzy" if a.company == b.company else None)  # merges everything
    merged = run_eval()
    assert not merged.passed and merged.metrics.false_merges


@needs_stages
def test_a_lane_role_knocked_out_by_a_new_rule_is_visible(monkeypatch):
    """Dropping a lane-title role without a reason is flagged by the invariant, not hidden."""
    import direct.stages.knockouts as K

    real = K.KnockoutsTitleStage.apply

    def silent(self, ctx, roles):
        out = real(self, ctx, roles)
        for pr in out[:3]:
            pr.verdict, pr.score, pr.reasons = "KNOCKOUT", 0.0, []
        return out

    monkeypatch.setattr(K.KnockoutsTitleStage, "apply", silent)
    report = run_eval()
    assert not report.passed


# ------------------------------------------------------------------ the CLI around it


def test_cli_reports_a_missing_stage_and_exits_2(monkeypatch, capsys):
    def boom(names=None):
        raise S.MissingStageError("knockouts_title", "ImportError")

    monkeypatch.setattr(S, "build_chain", boom)
    assert main(["eval"]) == 2
    assert "knockouts_title" in capsys.readouterr().out


def test_missing_stage_detection_names_the_stage(monkeypatch):
    real = S.importlib.import_module

    def fake(name, *a, **k):
        if name == "direct.stages.knockouts":
            raise ImportError("not built yet")
        return real(name, *a, **k)

    monkeypatch.setattr(S.importlib, "import_module", fake)
    assert S.missing_stages() == ["knockouts_title", "knockouts_desc"]
    with pytest.raises(S.MissingStageError) as err:
        S.build_chain()
    assert err.value.stage == "knockouts_title"


def test_cli_bad_golden_and_thresholds_exit_2(tmp_path, capsys):
    bad = tmp_path / "g.jsonl"
    bad.write_text("not json\n")
    assert main(["eval", "--golden", str(bad)]) == 2
    assert "eval cannot run" in capsys.readouterr().out
    assert main(["eval", "--thresholds", str(tmp_path / "missing.json")]) == 2


@needs_stages
def test_cli_json_output(capsys):
    assert main(["eval", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] is True and data["metrics"]["cases"] >= 80
    assert {i["name"] for i in data["invariants"]} >= {"first_seen_at_immutable", "closed_roles", "content_hash"}


@needs_stages
def test_custom_golden_and_thresholds_are_honoured(tmp_path, capsys):
    golden = tmp_path / "g.jsonl"
    golden.write_text(json.dumps({"id": "only", "group": "g", "title": "Principal Data Engineer",
                                  "expect": {"verdict": "KNOCKOUT", "reasons": ["KO_SENIORITY_ABOVE_MAX"]}}) + "\n")
    th = tmp_path / "t.json"
    th.write_text(json.dumps({"min_cases": 1, "invariants_must_pass": False}))
    assert main(["eval", "--golden", str(golden), "--thresholds", str(th)]) == 0
    th.write_text(json.dumps({"min_cases": 5}))
    assert main(["eval", "--golden", str(golden), "--thresholds", str(th)]) == 1


@needs_stages
def test_a_wrong_label_in_the_golden_set_fails_the_eval(tmp_path):
    g = parse_golden(json.dumps({"id": "only", "group": "g", "title": "Principal Data Engineer",
                                 "expect": {"verdict": "PASS"}}))
    report = run_eval(g, {"verdict_accuracy_min": 1.0}, with_invariants=False)
    assert not report.passed and report.metrics.failures[0].id == "only"
