"""``run_eval``: golden-set simulation + metrics + invariants + thresholds.

The report object is plain data (``to_dict``), the table is for humans
(``format_report``), and :meth:`EvalReport.passed` is what the CLI turns into
an exit code.  Nothing here reads candidate data: the candidate is synthetic and
built in code (:mod:`direct.evalkit.synthetic`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Sequence, Union

from direct.evalkit import THRESHOLDS_PATH, invariants as inv, simulate as S
from direct.evalkit.golden import Golden, load_golden
from direct.evalkit.metrics import Metrics, evaluate
from direct.evalkit.synthetic import eval_candidate


class ThresholdsError(ValueError):
    pass


def load_thresholds(path: Union[str, Path, None] = None) -> dict:
    p = Path(path) if path else THRESHOLDS_PATH
    try:
        data = json.loads(p.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise ThresholdsError(f"cannot read thresholds ({type(exc).__name__})") from None
    if not isinstance(data, dict):
        raise ThresholdsError("thresholds must be a JSON object")
    return {k: v for k, v in data.items() if not k.startswith("_")}


@dataclass
class EvalReport:
    metrics: Metrics
    invariants: list
    thresholds: dict
    violations: list = field(default_factory=list)
    imported: dict = field(default_factory=dict)
    degraded: list = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "violations": list(self.violations),
            "metrics": self.metrics.to_dict(),
            "invariants": [i.to_dict() for i in self.invariants],
            "thresholds": dict(self.thresholds),
            "degraded": list(self.degraded),
        }


def check_thresholds(metrics: Metrics, invariant_results: Sequence, thresholds: Mapping) -> list[str]:
    """Human-readable violations of ``thresholds`` (empty when everything holds)."""
    out: list[str] = []
    t = thresholds

    def below(label: str, value: float, key: str) -> None:
        if key in t and value < t[key] - 1e-9:
            out.append(f"{label} {value:.3f} < {t[key]} ({key})")

    def above(label: str, value: float, key: str) -> None:
        if key in t and value > t[key] + 1e-9:
            out.append(f"{label} {value:.3f} > {t[key]} ({key})")

    if "min_cases" in t and metrics.total < t["min_cases"]:
        out.append(f"golden set has {metrics.total} cases < {t['min_cases']} (min_cases)")
    for group, need in (t.get("min_cases_per_group") or {}).items():
        have = metrics.groups.get(group, 0)
        if have < need:
            out.append(f"group {group!r} has {have} cases < {need} (min_cases_per_group)")
    for rule, stat in sorted(metrics.rules.items()):
        below(f"{rule} precision", stat.precision, "rule_precision_min")
        below(f"{rule} recall", stat.recall, "rule_recall_min")
    above("false-knockout rate on must_keep cases", metrics.false_knockout_rate, "false_knockout_rate_max")
    above("false-knockout rate (all non-knockout cases)", metrics.false_knockout_rate_all, "false_knockout_rate_all_max")
    below("PASS precision", metrics.pass_precision, "pass_precision_min")
    below("PASS recall", metrics.pass_recall, "pass_recall_min")
    below("verdict accuracy", metrics.verdict_accuracy, "verdict_accuracy_min")
    below("dedupe accuracy", metrics.dedupe_accuracy, "dedupe_accuracy_min")
    if "false_merges_max" in t and len(metrics.false_merges) > t["false_merges_max"]:
        out.append(f"{len(metrics.false_merges)} false merge(s) > {t['false_merges_max']} ({', '.join(metrics.false_merges[:5])})")
    if t.get("invariants_must_pass", True):
        out += [f"invariant {i.name} failed: {i.detail}" for i in invariant_results if not i.passed]
    return out


def run_eval(
    golden: Union[Golden, str, Path, None] = None,
    thresholds: Union[Mapping, str, Path, None] = None,
    *,
    candidate=None,
    stages: Optional[Sequence] = None,
    with_invariants: bool = True,
) -> EvalReport:
    """Run the golden set through the real chain.  Raises
    :class:`direct.evalkit.simulate.MissingStageError` when a stage is missing."""
    g = golden if isinstance(golden, Golden) else load_golden(golden)
    th = dict(thresholds) if isinstance(thresholds, Mapping) else load_thresholds(thresholds)
    candidate = candidate or eval_candidate()
    stage_list = list(stages) if stages is not None else S.build_chain()
    with S.new_workdir() as tmp_name:
        tmp = Path(tmp_name)
        sim = S.run_simulation(g, tmp, candidate=candidate, stages=stage_list)
        try:
            metrics = evaluate(sim.cases, sim.final)
            invariant_results = inv.run_all(sim, tmp, candidate, stage_list) if with_invariants else []
            degraded = list(sim.sweeps[-1].coverage.get("flags", {}).get("degraded", []))
            errors = [e for sweep in sim.sweeps for e in sweep.errors if e.get("kind") in ("stage", "persist")]
        finally:
            sim.conn.close()
    violations = check_thresholds(metrics, invariant_results, th)
    for e in errors:  # a stage that crashed mid-sweep invalidates the numbers
        violations.append(f"stage error during the simulation: {e.get('stage') or e.get('kind')} {e.get('error')}")
    return EvalReport(metrics, invariant_results, th, violations, sim.imported, degraded)


# --------------------------------------------------------------------------- #
# Presentation
# --------------------------------------------------------------------------- #


def _pct(x: float) -> str:
    return f"{100 * x:5.1f}%"


def format_report(report: EvalReport, *, show_failures: bool = True) -> str:
    m = report.metrics
    lines = [f"JobScout direct eval: {m.total} golden cases, {len(m.groups)} groups, "
             f"{sum(report.imported.values())} synthetic applied entries"]
    if report.degraded:
        lines.append("degraded: " + "; ".join(report.degraded))
    lines += ["", "per-rule (KO_* knockouts, DUP_* dedupe)", f"  {'rule':<28}{'tp':>4}{'fp':>4}{'fn':>4}  precision  recall"]
    for rule, s in sorted(m.rules.items()):
        lines.append(f"  {rule:<28}{s.tp:>4}{s.fp:>4}{s.fn:>4}  {_pct(s.precision):>9}  {_pct(s.recall):>6}")
    lines += [
        "",
        f"verdict accuracy         : {_pct(m.verdict_accuracy)}  ({m.verdict_correct}/{m.total})",
        f"PASS precision / recall  : {_pct(m.pass_precision)} / {_pct(m.pass_recall)}",
        f"false knockouts (must_keep): {len(m.must_keep_false_knockouts)}/{m.must_keep_total}"
        f"  = {_pct(m.false_knockout_rate)}  (all non-KO cases: {len(m.false_knockouts)}/{m.non_knockout_total})",
        f"missed knockouts         : {len(m.missed_knockouts)}",
        f"dedupe accuracy          : {_pct(m.dedupe_accuracy)}  ({m.dedupe_correct}/{m.dedupe_total});"
        f" false merges {len(m.false_merges)}, missed merges {len(m.missed_merges)}",
        "",
        "invariants",
    ]
    for i in report.invariants:
        note = f" [known issue, excluded: {', '.join(i.known)}]" if i.known else ""
        lines.append(f"  {'ok  ' if i.passed else 'FAIL'} {i.name:<28} {i.detail}{note}")
    if show_failures and m.failures:
        lines += ["", f"failing cases ({len(m.failures)})"]
        for f in m.failures[:25]:
            lines.append(f"  {f.id:<12} [{f.group}] expected {f.expected} got {f.got}")
        if len(m.failures) > 25:
            lines.append(f"  ... {len(m.failures) - 25} more")
    lines.append("")
    if report.passed:
        lines.append("RESULT: PASS (all thresholds met)")
    else:
        lines.append(f"RESULT: FAIL ({len(report.violations)} violation(s))")
        lines += [f"  - {v}" for v in report.violations]
    return "\n".join(lines)
