"""calibrate: propose thresholds.pass / thresholds.lane_floor from your labels or by count.

``python -m direct calibrate`` joins the labels recorded by ``python -m direct label``
with the scores stored for those roles, sweeps the threshold, and prints precision,
recall and F-score per threshold, the PASS / MAYBE / LOW counts it would produce, a
hold-out check and the uncertainty.  It refuses with fewer than 30 labels.  Nothing is
changed unless you pass ``--write``, which updates ``candidate.local.json`` after
writing a timestamped backup next to it.

``python -m direct calibrate --target-pass-count N`` needs no labels: it picks ``pass``
so that about N of the stored, eligible roles pass (and ``lane_floor`` at rank 3 * N).
It reads only stored scores and never opens a labels file.

Exit codes: 0 report printed (and written when asked), 1 refused (too few or unusable
labels, or a target the stored scores cannot support), 2 the candidate file could not be
read or written (or a command-line usage error).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def register(subparsers):
    p = subparsers.add_parser("calibrate", help="fit thresholds.pass / lane_floor from your labels (hold-out check included)")
    p.add_argument("--target-pass-count", type=int, metavar="N", default=None,
                   help="no labels needed: choose pass so about N eligible roles pass, from stored scores only "
                        "(not combinable with --labels, --maybe-as, --include-title-only)")
    p.add_argument("--labels", metavar="PATH", help="labels file (default: $DIRECT_LABELS_PATH or backend/direct/labels.local.jsonl)")
    p.add_argument("--candidate", metavar="PATH", help="candidate JSON (default: $DIRECT_CANDIDATE_PATH or backend/direct/candidate.local.json)")
    p.add_argument("--write", action="store_true", help="write the proposed thresholds into the candidate file (backup first); "
                   "refused when the report printed warnings, unless --force")
    p.add_argument("--force", action="store_true", help="with --write: write even though the report printed warnings")
    p.add_argument("--maybe-as", choices=("ignore", "keep", "skip"), default=None,
                   help="how the fit treats 'maybe' labels (default: ignore them)")
    p.add_argument("--include-title-only", action="store_true",
                   help="also fit on roles scored from the title alone (left out by default)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run, _parser=p)


def _candidate_file(arg):
    from direct.config import CANDIDATE_ENV_VAR, LOCAL_CANDIDATE_PATH

    if arg:
        return Path(arg)
    env = os.environ.get(CANDIDATE_ENV_VAR)
    return Path(env) if env else LOCAL_CANDIDATE_PATH


def _reject_label_flags(args) -> None:
    """``--target-pass-count`` has no labels: say so instead of silently ignoring a label option."""
    for flag, given in (("--labels", args.labels is not None), ("--maybe-as", args.maybe_as is not None),
                        ("--include-title-only", args.include_title_only)):
        if given:
            args._parser.error(f"argument {flag}: not allowed with argument --target-pass-count")


def run(args, *, now=None) -> int:
    from direct.cli import open_db_from_args
    from direct.config import ConfigError, load_candidate
    from direct.scoring import calibration, labels

    if args.target_pass_count is not None:
        _reject_label_flags(args)
        return _run_by_count(args, now)
    args.maybe_as = args.maybe_as or "ignore"
    try:
        candidate = load_candidate(args.candidate)
    except ConfigError as exc:
        print(f"calibrate cannot run: {exc}")
        return 2
    path = args.labels or labels.default_path()
    labelled = labels.load_labels(path)
    conn = open_db_from_args(args)
    try:
        samples, missing = calibration.collect_samples(conn, labelled)
        scored = calibration.stored_scores(conn)
    finally:
        conn.close()
    try:
        report = calibration.calibrate(
            samples, n_labels=len(labelled), current_pass=candidate.thresholds.pass_,
            current_lane_floor=candidate.thresholds.lane_floor, scored_roles=scored, missing=missing,
            maybe_as=args.maybe_as, include_title_only=args.include_title_only)
    except calibration.CalibrationRefused as exc:
        print(f"calibrate refused: {exc}")
        return 1
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True, default=list))
    else:
        print(report.format())
    if not args.write:
        print("\n(dry run: nothing was changed; add --write to update the candidate file)")
        return 0
    return _write(args, report.proposed_pass, report.proposed_lane_floor, now, len(report.warnings),
                  "more labels, or more roles from a sweep")


def _write(args, proposed_pass, proposed_lane_floor, now, n_warnings, fix_hint) -> int:
    from direct.config import ConfigError
    from direct.scoring import calibration

    target = _candidate_file(args.candidate)
    if not target.is_file():
        print(f"\nnot written: {target.name} does not exist (the tracked example file is never modified); "
              "create your local candidate file first")
        return 2
    if n_warnings and not args.force:
        print(f"\nnot written: the report above has {n_warnings} warning{'s' if n_warnings != 1 else ''}. Fix what "
              f"they point at ({fix_hint}) and run again, or add --force to write anyway.")
        return 1
    try:
        backup = calibration.write_thresholds(target, proposed_pass, proposed_lane_floor,
                                              now or datetime.now(timezone.utc))
    except (OSError, ValueError, ConfigError) as exc:
        print(f"\nnot written: {exc}")
        return 2
    print(f"\nwrote thresholds.pass {proposed_pass:.3f} and thresholds.lane_floor "
          f"{proposed_lane_floor:.3f} to {target.name}; backup: {backup.name}")
    return 0


def _run_by_count(args, now) -> int:
    """``--target-pass-count N``: stored scores only; the labels file is neither read nor created."""
    import sqlite3

    from direct import store
    from direct.config import ConfigError, load_candidate
    from direct.scoring import calibration

    try:
        candidate = load_candidate(args.candidate)
    except ConfigError as exc:
        print(f"calibrate cannot run: {exc}")
        return 2
    no_database = "calibrate refused: no readable database with scored roles: run a sweep first"
    try:
        conn = store.open_db_readonly(getattr(args, "db", None))      # never creates or migrates the database
    except (sqlite3.Error, ValueError):
        print(no_database)
        return 1
    try:
        rows, excluded, embedder = calibration.eligible_scores(conn)
    except sqlite3.Error:                    # empty or foreign file, or a database without a roles table
        print(no_database)
        return 1
    finally:
        conn.close()
    try:
        report = calibration.calibrate_by_count(
            rows, target=args.target_pass_count, current_pass=candidate.thresholds.pass_,
            current_lane_floor=candidate.thresholds.lane_floor, embedder=embedder, excluded=excluded)
    except calibration.CalibrationRefused as exc:
        print(f"calibrate refused: {exc}")
        return 1
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(report.format())
    if not args.write:
        print("\n(report only: nothing was changed. Use --write.)")
        return 0
    return _write(args, report.proposed_pass, report.proposed_lane_floor, now, len(report.warnings),
                  "more roles from a sweep")
