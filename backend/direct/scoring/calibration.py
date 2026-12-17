"""Threshold calibration from the owner's labels (PRD #158, slice 5).

Input: the labels written by ``python -m direct label`` (keep / maybe / skip) joined
with the scores the semantic stage stored.  Output: a proposed ``thresholds.pass``
and ``thresholds.lane_floor`` with precision, recall and F-score per threshold, the
resulting PASS / MAYBE / LOW counts, a deterministic hold-out check and an
uncertainty estimate.  No model is trained: it is a one-dimensional threshold sweep.

Scale.  Thresholds are expressed on the stored 0-1 score scale (the embedder's fixed
cosine-to-score calibration is applied already), so a proposal takes effect in the
pipeline exactly as fitted.  The cosine range that would spread the labelled roles
over 0-1 is reported as information (``fitted_range``) but not applied: the range is
a fixed property of each embedder class.

Definitions.  Positive = ``keep``; negative = ``skip``; ``maybe`` is ignored by the
fit unless ``maybe_as`` says otherwise.  ``pass`` is the F-score-optimal threshold (ties:
the median of the tied candidates).  ``lane_floor`` is the highest threshold at or
below ``pass`` that still keeps at least 95% of the roles labelled keep or maybe.

Privacy (R5): pure functions over numbers and opaque urls; nothing here logs a label
or a candidate value, and the report carries no url, title or company.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

MIN_LABELS = 30            # refuse below this many labels
MIN_PER_CLASS = 5          # keep and skip each (after exclusions)
STABLE_LABELS = 50         # below this the proposal is flagged as shaky
HOLDOUT_EVERY = 10         # url hash bucket: 0-2 of 10 are hold-out (30%)
HOLDOUT_BUCKETS = 3
LANE_RECALL = 0.95
BOOTSTRAPS = 200
BOOTSTRAP_SEED = 158
WIDE_INTERVAL = 0.10
OVERFIT_GAP = 0.10
WEAK_FSCORE = 0.75
TABLE_GRID = tuple(round(0.30 + 0.05 * i, 2) for i in range(13))  # 0.30 .. 0.90

KEEP, MAYBE, SKIP = "keep", "maybe", "skip"


class CalibrationRefused(Exception):
    """Calibration is not meaningful with this data; the message says why."""


@dataclass(frozen=True)
class Sample:
    url: str
    label: str
    score: float
    cosine: Optional[float]
    lane: bool
    embedder: str
    title_only: bool


@dataclass
class Metrics:
    threshold: float
    precision: float
    recall: float
    fscore: float
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class Counts:
    PASS: int = 0
    MAYBE: int = 0
    LOW: int = 0

    def to_dict(self) -> dict:
        return {"PASS": self.PASS, "MAYBE": self.MAYBE, "LOW": self.LOW}


@dataclass
class Report:
    n_labels: int
    n_used: int
    embedder: str
    excluded: dict
    label_counts: dict
    proposed_pass: float
    proposed_lane_floor: float
    current_pass: float
    current_lane_floor: float
    at_proposed: Metrics
    at_current: Metrics
    table: list
    fitted_range: Optional[tuple]
    counts_current: Counts
    counts_proposed: Counts
    n_roles_counted: int
    holdout: dict
    interval: Optional[tuple]
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        for key in ("at_proposed", "at_current", "counts_current", "counts_proposed"):
            d[key] = d[key].to_dict()
        d["table"] = [m.to_dict() for m in self.table]
        return d

    def format(self) -> str:
        lines = [
            f"calibrate: {self.n_used} of {self.n_labels} labels used "
            f"(keep {self.label_counts.get(KEEP, 0)}, maybe {self.label_counts.get(MAYBE, 0)}, "
            f"skip {self.label_counts.get(SKIP, 0)}); embedder {self.embedder}",
        ]
        if any(self.excluded.values()):
            lines.append("  left out: " + ", ".join(f"{k} {v}" for k, v in self.excluded.items() if v))
        lines += [
            "",
            f"  current   thresholds.pass {self.current_pass:.3f}   lane_floor {self.current_lane_floor:.3f}",
            f"  proposed  thresholds.pass {self.proposed_pass:.3f}   lane_floor {self.proposed_lane_floor:.3f}",
        ]
        if self.interval:
            lines.append(f"  pass threshold 80% interval over resamples: {self.interval[0]:.3f} to {self.interval[1]:.3f}")
        if self.fitted_range:
            lines.append(f"  cosine range spreading your labels over 0-1 (information only, not applied): "
                         f"{self.fitted_range[0]:.3f} to {self.fitted_range[1]:.3f}")
        lines += ["", "  threshold  precision  recall     F-score    (positive = keep, negative = skip)"]
        for m in self.table:
            mark = ""
            if abs(m.threshold - self.proposed_pass) < 1e-9:
                mark += "  <- proposed pass"
            if abs(m.threshold - self.current_pass) < 1e-9:
                mark += "  <- current pass"
            lines.append(f"  {m.threshold:9.3f}  {m.precision:9.3f}  {m.recall:6.3f}  {m.fscore:5.3f}{mark}")
        lines += ["", f"  verdict counts over {self.n_roles_counted} scored stored roles "
                      "(lane title below pass = MAYBE):",
                  f"    current   PASS {self.counts_current.PASS}  MAYBE {self.counts_current.MAYBE}  LOW {self.counts_current.LOW}",
                  f"    proposed  PASS {self.counts_proposed.PASS}  MAYBE {self.counts_proposed.MAYBE}  LOW {self.counts_proposed.LOW}"]
        h = self.holdout
        lines += ["", "  hold-out check (fit on a deterministic 70%, scored on the other 30%):"]
        if h.get("available"):
            lines.append(f"    fitted pass {h['threshold']:.3f} on {h['train_n']} roles: "
                         f"precision {h['train']['precision']:.3f} recall {h['train']['recall']:.3f} F-score {h['train']['fscore']:.3f}")
            lines.append(f"    held-out {h['test_n']} roles at that threshold: "
                         f"precision {h['test']['precision']:.3f} recall {h['test']['recall']:.3f} F-score {h['test']['fscore']:.3f}")
        else:
            lines.append(f"    not available: {h.get('reason', 'too few labels')}")
        for w in self.warnings:
            lines.append(f"  WARNING: {w}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# samples
# --------------------------------------------------------------------------- #


def _semantic_reason(reasons: Any) -> Optional[dict]:
    found = None
    for r in reasons if isinstance(reasons, list) else []:
        if isinstance(r, dict) and r.get("stage") == "semantic" and str(r.get("rule", "")).startswith("SEM_") \
                and isinstance(r.get("score"), (int, float)):
            found = r
    return found


def stored_scores(conn, *, include_closed: bool = False) -> list:
    """``(url, score, cosine, lane, embedder, title_only)`` for every stored role the semantic stage scored."""
    from direct import store
    from direct.scoring import provenance

    out = []
    for row in store.list_roles(conn, limit=10 ** 6, include_closed=include_closed):
        sem = _semantic_reason(row.get("reasons"))
        if sem is None:
            continue
        cos = sem.get("cosine")
        out.append((row["url"], float(sem["score"]), float(cos) if isinstance(cos, (int, float)) else None,
                    bool(sem.get("lane_title")), str(sem.get("embedder") or ""),
                    provenance.has_title_only_reason(row.get("reasons"))))
    return out


def collect_samples(conn, labelled: dict) -> tuple:
    """Join labels with stored scores.  Returns ``(samples, missing)`` where ``missing`` counts
    labels whose role is not stored or was never semantically scored."""
    from direct import store
    from direct.scoring import provenance

    samples, missing = [], 0
    for url, rec in labelled.items():
        row = store.get_role(conn, url)
        sem = _semantic_reason(row.get("reasons")) if row else None
        if sem is None:
            missing += 1
            continue
        cos = sem.get("cosine")
        samples.append(Sample(url, rec["label"], float(sem["score"]),
                              float(cos) if isinstance(cos, (int, float)) else None,
                              bool(sem.get("lane_title")), str(sem.get("embedder") or ""),
                              provenance.has_title_only_reason(row.get("reasons"))))
    return samples, missing


# --------------------------------------------------------------------------- #
# fitting
# --------------------------------------------------------------------------- #


def _metrics(pos: Sequence[float], neg: Sequence[float], t: float) -> Metrics:
    tp = sum(1 for s in pos if s >= t)
    fn = len(pos) - tp
    fp = sum(1 for s in neg if s >= t)
    tn = len(neg) - fp
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    fscore = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return Metrics(t, round(precision, 4), round(recall, 4), round(fscore, 4), tp, fp, fn, tn)


def candidate_thresholds(scores: Iterable[float]) -> list:
    """Midpoints between adjacent distinct scores (3 decimals) plus both ends, ascending."""
    vals = sorted({round(float(s), 4) for s in scores})
    if not vals:
        return []
    cands = {round(max(0.0, vals[0] - 0.001), 3), round(min(1.0, vals[-1] + 0.001), 3)}
    for a, b in zip(vals, vals[1:]):
        cands.add(round((a + b) / 2.0, 3))
    return sorted(c for c in cands if 0.0 <= c <= 1.0)


def best_pass(pos: Sequence[float], neg: Sequence[float]) -> Optional[Metrics]:
    """F-score-optimal threshold; ties -> the median of the tied candidates."""
    cands = candidate_thresholds(list(pos) + list(neg))
    if not cands or not pos or not neg:
        return None
    scored = [_metrics(pos, neg, t) for t in cands]
    top = max(m.fscore for m in scored)
    tied = sorted(m.threshold for m in scored if abs(m.fscore - top) < 1e-12)
    return _metrics(pos, neg, tied[(len(tied) - 1) // 2])


def lane_floor_for(keep_maybe: Sequence[float], pass_t: float) -> float:
    """Highest threshold <= pass that keeps >= 95% of the keep+maybe roles."""
    if not keep_maybe:
        return pass_t
    best = 0.0
    # pass_t itself is a candidate: on separable data every keep scores above it and the floor equals pass
    for t in [*candidate_thresholds(keep_maybe), round(pass_t, 3)]:
        if t <= pass_t and sum(1 for s in keep_maybe if s >= t) / len(keep_maybe) >= LANE_RECALL:
            best = max(best, t)
    return round(min(best, pass_t), 3)


def _bucket(url: str) -> int:
    return int(hashlib.sha1(url.encode("utf-8")).hexdigest(), 16) % HOLDOUT_EVERY


def split_holdout(samples: Sequence[Sample]) -> tuple:
    train = [s for s in samples if _bucket(s.url) >= HOLDOUT_BUCKETS]
    test = [s for s in samples if _bucket(s.url) < HOLDOUT_BUCKETS]
    return train, test


def _fitted_range(pos_cos: Sequence[float], neg_cos: Sequence[float]) -> Optional[tuple]:
    if len(pos_cos) < MIN_PER_CLASS or len(neg_cos) < MIN_PER_CLASS:
        return None
    lo = sorted(neg_cos)[int(0.10 * (len(neg_cos) - 1))]
    hi = sorted(pos_cos)[int(round(0.90 * (len(pos_cos) - 1)))]
    return (round(lo, 3), round(hi, 3)) if hi - lo >= 0.05 else None


def _split_classes(samples: Sequence[Sample], maybe_as: str) -> tuple:
    pos = [s.score for s in samples if s.label == KEEP or (s.label == MAYBE and maybe_as == KEEP)]
    neg = [s.score for s in samples if s.label == SKIP or (s.label == MAYBE and maybe_as == SKIP)]
    return pos, neg


def _holdout(samples: Sequence[Sample], maybe_as: str) -> dict:
    train, test = split_holdout(samples)
    tp, tn = _split_classes(train, maybe_as)
    hp, hn = _split_classes(test, maybe_as)
    if len(tp) < 3 or len(tn) < 3:
        return {"available": False, "reason": "the training part has fewer than 3 keep or 3 skip roles"}
    if not (hp or hn):
        return {"available": False, "reason": "the hold-out part is empty"}
    fit = best_pass(tp, tn)
    if fit is None:  # pragma: no cover - guarded by the size check above
        return {"available": False, "reason": "no usable training data"}
    return {"available": True, "threshold": fit.threshold, "train_n": len(tp) + len(tn),
            "test_n": len(hp) + len(hn), "test_keep": len(hp), "test_skip": len(hn),
            "train": fit.to_dict(), "test": _metrics(hp, hn, fit.threshold).to_dict()}


def _interval(pos: Sequence[float], neg: Sequence[float]) -> Optional[tuple]:
    rng = random.Random(BOOTSTRAP_SEED)
    found = []
    for _ in range(BOOTSTRAPS):
        p = [rng.choice(pos) for _ in pos]
        n = [rng.choice(neg) for _ in neg]
        m = best_pass(p, n)
        if m:
            found.append(m.threshold)
    if len(found) < 20:
        return None
    found.sort()
    return (found[int(0.10 * (len(found) - 1))], found[int(round(0.90 * (len(found) - 1)))])


def _verdict_counts(rows: Sequence[tuple], pass_t: float) -> Counts:
    c = Counts()
    for _url, score, _cos, lane, _emb, _title in rows:
        if score >= pass_t:
            c.PASS += 1
        elif lane:
            c.MAYBE += 1
        else:
            c.LOW += 1
    return c


def calibrate(samples: Sequence[Sample], *, n_labels: int, current_pass: float, current_lane_floor: float,
              scored_roles: Sequence[tuple] = (), missing: int = 0, maybe_as: str = "ignore",
              include_title_only: bool = False, embedder: Optional[str] = None) -> Report:
    """Fit and report.  Raises :class:`CalibrationRefused` when the data cannot support it."""
    if n_labels < MIN_LABELS:
        raise CalibrationRefused(
            f"{n_labels} labels is too few: calibrate needs at least {MIN_LABELS} "
            f"(about {STABLE_LABELS} gives stabler thresholds). Run `python -m direct label` first.")
    if maybe_as not in ("ignore", KEEP, SKIP):
        raise ValueError("maybe_as must be ignore, keep or skip")
    excluded = {"not stored or not semantically scored": missing, "title-only scores": 0,
                "another embedder": 0, "maybe (ignored)": 0}
    usable = list(samples)
    if not include_title_only:
        excluded["title-only scores"] = sum(1 for s in usable if s.title_only)
        usable = [s for s in usable if not s.title_only]
    if embedder is None and usable:
        tally: dict = {}
        for s in usable:
            tally[s.embedder] = tally.get(s.embedder, 0) + 1
        embedder = sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    excluded["another embedder"] = sum(1 for s in usable if s.embedder != embedder)
    usable = [s for s in usable if s.embedder == embedder]
    label_counts = {k: sum(1 for s in usable if s.label == k) for k in (KEEP, MAYBE, SKIP)}
    if maybe_as == "ignore":
        excluded["maybe (ignored)"] = label_counts[MAYBE]
    pos, neg = _split_classes(usable, maybe_as)
    if len(pos) < MIN_PER_CLASS or len(neg) < MIN_PER_CLASS:
        raise CalibrationRefused(
            f"need at least {MIN_PER_CLASS} keep and {MIN_PER_CLASS} skip roles with a usable stored score "
            f"(have keep {len(pos)}, skip {len(neg)} after leaving out {excluded}). Label more roles, "
            "or relax with --include-title-only / --maybe-as.")
    best = best_pass(pos, neg)
    assert best is not None
    keep_maybe = [s.score for s in usable if s.label in (KEEP, MAYBE)]
    floor = lane_floor_for(keep_maybe, best.threshold)
    table_ts = sorted({*TABLE_GRID, round(best.threshold, 3), round(current_pass, 3)})
    table = [_metrics(pos, neg, t) for t in table_ts]
    holdout = _holdout(usable, maybe_as)
    interval = _interval(pos, neg)
    pos_cos = [s.cosine for s in usable if s.label == KEEP and s.cosine is not None]
    neg_cos = [s.cosine for s in usable if s.label == SKIP and s.cosine is not None]
    warnings: list = []
    n_used = len(pos) + len(neg)
    if n_used < STABLE_LABELS:
        warnings.append(f"only {n_used} labels fed the fit (below {STABLE_LABELS}): treat the proposal as a rough "
                        "estimate and re-run after labelling more roles")
    if interval and interval[1] - interval[0] > WIDE_INTERVAL:
        warnings.append(f"the pass threshold moves by {interval[1] - interval[0]:.2f} across resamples: the labels do "
                        "not pin it down; do not read precision or recall as exact")
    skip_pass_rate = best.fp / (best.fp + best.tn) if best.fp + best.tn else 0.0
    if best.fscore < WEAK_FSCORE or skip_pass_rate > 0.5:
        warnings.append(f"the score separates your keep and skip labels poorly (best F-score {best.fscore:.2f}, "
                        f"{skip_pass_rate:.0%} of skip roles would still pass): thresholds cannot fix that; "
                        "check the profile text and the embedder before trusting any proposal")
    if holdout.get("available"):
        if holdout["test_keep"] < 3 or holdout["test_skip"] < 3:
            warnings.append("the hold-out part has fewer than 3 keep or 3 skip roles: the hold-out check is not conclusive")
        elif holdout["test"] and holdout["train"]["fscore"] - holdout["test"]["fscore"] > OVERFIT_GAP:
            warnings.append("hold-out F-score is much lower than the fit F-score: the thresholds may be overfitted to these labels")
    else:
        warnings.append("hold-out check unavailable: " + holdout.get("reason", ""))
    if embedder and ("hash" in embedder.lower()):
        warnings.append("the scores come from the hash stand-in, not a real embedding model; thresholds fitted here will "
                        "not transfer once the real model runs (run `python -m direct check-models`)")
    scored = [r for r in scored_roles if r[4] == embedder] if embedder else list(scored_roles)
    return Report(
        n_labels=n_labels, n_used=n_used, embedder=embedder or "unknown", excluded=excluded,
        label_counts=label_counts, proposed_pass=best.threshold, proposed_lane_floor=floor,
        current_pass=current_pass, current_lane_floor=current_lane_floor,
        at_proposed=best, at_current=_metrics(pos, neg, current_pass), table=table,
        fitted_range=_fitted_range(pos_cos, neg_cos),
        counts_current=_verdict_counts(scored, current_pass), counts_proposed=_verdict_counts(scored, best.threshold),
        n_roles_counted=len(scored), holdout=holdout, interval=interval, warnings=warnings)


# --------------------------------------------------------------------------- #
# writing the local candidate file
# --------------------------------------------------------------------------- #


def write_thresholds(path: Any, pass_: float, lane_floor: float, now: datetime) -> Path:
    """Update ``thresholds.pass`` / ``thresholds.lane_floor`` in the candidate JSON at ``path``.

    A timestamped backup is written next to it first (the name keeps ``.local.`` so the
    gitignore pattern covers it), the new content is validated with the candidate loader's
    own rules, and the file is replaced atomically.  Returns the backup path."""
    from direct.config import candidate_from_dict

    target = Path(path)
    data = json.loads(target.read_text("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("candidate file is not a JSON object")
    section = data.get("thresholds") if isinstance(data.get("thresholds"), dict) else {}
    section = dict(section)
    section["pass"], section["lane_floor"] = round(float(pass_), 3), round(float(lane_floor), 3)
    data["thresholds"] = section
    candidate_from_dict(data, source=str(target), is_example=False)  # raises ConfigError if invalid
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = target.with_name(f"{target.name}.bak-{stamp}")
    n = 1
    while backup.exists():
        backup = target.with_name(f"{target.name}.bak-{stamp}-{n}")
        n += 1
    shutil.copy2(target, backup)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
    try:
        os.chmod(tmp, os.stat(target).st_mode & 0o777)
    except OSError:  # pragma: no cover
        pass
    os.replace(tmp, target)
    return backup
