"""Metrics over the outcome of a golden-set simulation (pure functions).

Rule families that are scored per rule: ``KO_*`` (hard knockouts) and ``DUP_*``
(dedupe).  A role's *observed* rules are the rule codes in its stored reasons;
its *expected* rules are ``expect.reasons`` plus ``expect.dedupe``.  Verdict
level metrics (PASS precision / recall, accuracy) use the stored verdict.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from direct.evalkit.golden import Case

RULE_PREFIXES = ("KO_", "DUP_")


def observed_rules(row: Mapping) -> frozenset:
    return frozenset(
        r["rule"] for r in (row.get("reasons") or ())
        if isinstance(r, Mapping) and str(r.get("rule", "")).startswith(RULE_PREFIXES)
    )


@dataclass
class RuleStat:
    rule: str
    tp: int = 0
    fp: int = 0
    fn: int = 0

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if (self.tp + self.fp) else 1.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if (self.tp + self.fn) else 1.0

    @property
    def support(self) -> int:
        return self.tp + self.fn


@dataclass
class CaseFailure:
    id: str
    group: str
    expected: str
    got: str


@dataclass
class Metrics:
    total: int = 0
    verdict_correct: int = 0
    rules: dict = field(default_factory=dict)
    must_keep_total: int = 0
    must_keep_false_knockouts: list = field(default_factory=list)
    non_knockout_total: int = 0
    false_knockouts: list = field(default_factory=list)
    missed_knockouts: list = field(default_factory=list)
    pass_tp: int = 0
    pass_fp: int = 0
    pass_fn: int = 0
    dedupe_total: int = 0
    dedupe_correct: int = 0
    false_merges: list = field(default_factory=list)
    missed_merges: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    confusion: dict = field(default_factory=dict)
    groups: dict = field(default_factory=dict)

    @property
    def verdict_accuracy(self) -> float:
        return self.verdict_correct / self.total if self.total else 1.0

    @property
    def pass_precision(self) -> float:
        d = self.pass_tp + self.pass_fp
        return self.pass_tp / d if d else 1.0

    @property
    def pass_recall(self) -> float:
        d = self.pass_tp + self.pass_fn
        return self.pass_tp / d if d else 1.0

    @property
    def false_knockout_rate(self) -> float:
        """False knockouts among the must_keep cases (target 0)."""
        return len(self.must_keep_false_knockouts) / self.must_keep_total if self.must_keep_total else 0.0

    @property
    def false_knockout_rate_all(self) -> float:
        return len(self.false_knockouts) / self.non_knockout_total if self.non_knockout_total else 0.0

    @property
    def dedupe_accuracy(self) -> float:
        return self.dedupe_correct / self.dedupe_total if self.dedupe_total else 1.0

    def to_dict(self) -> dict:
        return {
            "cases": self.total,
            "verdict_accuracy": round(self.verdict_accuracy, 4),
            "pass_precision": round(self.pass_precision, 4),
            "pass_recall": round(self.pass_recall, 4),
            "false_knockout_rate_must_keep": round(self.false_knockout_rate, 4),
            "false_knockout_rate_all": round(self.false_knockout_rate_all, 4),
            "must_keep_cases": self.must_keep_total,
            "false_knockouts": list(self.false_knockouts),
            "missed_knockouts": list(self.missed_knockouts),
            "dedupe_cases": self.dedupe_total,
            "dedupe_accuracy": round(self.dedupe_accuracy, 4),
            "false_merges": list(self.false_merges),
            "missed_merges": list(self.missed_merges),
            "rules": {r: {"tp": s.tp, "fp": s.fp, "fn": s.fn, "precision": round(s.precision, 4),
                          "recall": round(s.recall, 4)} for r, s in sorted(self.rules.items())},
            "failures": [vars(f) for f in self.failures],
            "groups": dict(self.groups),
        }


def evaluate(cases: Sequence[Case], rows: Mapping[str, Mapping]) -> Metrics:
    """Score ``rows`` (case id -> stored role row) against the labelled ``cases``."""
    m = Metrics()
    for case in cases:
        row = rows.get(case.id)
        m.total += 1
        m.groups[case.group] = m.groups.get(case.group, 0) + 1
        if row is None:  # a role that vanished is the worst outcome
            m.failures.append(CaseFailure(case.id, case.group, case.verdict, "MISSING"))
            continue
        got = row["verdict"]
        exp_rules, got_rules = case.expected_rules, observed_rules(row)
        m.confusion[(case.verdict, got)] = m.confusion.get((case.verdict, got), 0) + 1
        if got == case.verdict and exp_rules == got_rules:
            m.verdict_correct += 1
        else:
            m.failures.append(CaseFailure(
                case.id, case.group,
                f"{case.verdict} {sorted(exp_rules)}", f"{got} {sorted(got_rules)}",
            ))
        for rule in exp_rules | got_rules:
            stat = m.rules.setdefault(rule, RuleStat(rule))
            if rule in exp_rules and rule in got_rules:
                stat.tp += 1
            elif rule in got_rules:
                stat.fp += 1
            else:
                stat.fn += 1
        if got == "PASS" and case.verdict == "PASS":
            m.pass_tp += 1
        elif got == "PASS":
            m.pass_fp += 1
        elif case.verdict == "PASS":
            m.pass_fn += 1
        if case.verdict != "KNOCKOUT":
            m.non_knockout_total += 1
            if got == "KNOCKOUT":
                m.false_knockouts.append(case.id)
        elif got != "KNOCKOUT":
            m.missed_knockouts.append(case.id)
        if case.must_keep:
            m.must_keep_total += 1
            if got == "KNOCKOUT":
                m.must_keep_false_knockouts.append(case.id)
        got_dups = {r for r in got_rules if r.startswith("DUP_")}
        if case.is_dedupe_case:
            m.dedupe_total += 1
            want = {case.dedupe} if case.dedupe != "none" else set()
            if got_dups == want:
                m.dedupe_correct += 1
        if got_dups and not any(r.startswith("DUP_") for r in exp_rules):
            m.false_merges.append(case.id)
        if case.dedupe in ("DUP_SOURCE", "DUP_APPLIED") and case.dedupe not in got_dups:
            m.missed_merges.append(case.id)
    return m
