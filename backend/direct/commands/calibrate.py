"""calibrate: propose thresholds.pass / thresholds.lane_floor from your labels.

``python -m direct calibrate`` joins the labels recorded by ``python -m direct label``
with the scores stored for those roles, sweeps the threshold, and prints precision,
recall and F-score per threshold, the PASS / MAYBE / LOW counts it would produce, a
hold-out check and the uncertainty.  It refuses with fewer than 30 labels.  Nothing is
changed unless you pass ``--write``, which updates ``candidate.local.json`` after
writing a timestamped backup next to it.

Exit codes: 0 report printed (and written when asked), 1 refused (too few or unusable
labels), 2 the candidate file could not be read or written.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def register(subparsers):
    p = subparsers.add_parser("calibrate", help="fit thresholds.pass / lane_floor from your labels (hold-out check included)")
    p.add_argument("--labels", metavar="PATH", help="labels file (default: $DIRECT_LABELS_PATH or backend/direct/labels.local.jsonl)")
    p.add_argument("--candidate", metavar="PATH", help="candidate JSON (default: $DIRECT_CANDIDATE_PATH or backend/direct/candidate.local.json)")
    p.add_argument("--write", action="store_true", help="write the proposed thresholds into the candidate file (backup first)")
    p.add_argument("--maybe-as", choices=("ignore", "keep", "skip"), default="ignore",
                   help="how the fit treats 'maybe' labels (default: ignore them)")
    p.add_argument("--include-title-only", action="store_true",
                   help="also fit on roles scored from the title alone (left out by default)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run)


def _candidate_file(arg):
    from direct.config import CANDIDATE_ENV_VAR, LOCAL_CANDIDATE_PATH

    if arg:
        return Path(arg)
    env = os.environ.get(CANDIDATE_ENV_VAR)
    return Path(env) if env else LOCAL_CANDIDATE_PATH


def run(args, *, now=None) -> int:
    from direct.cli import open_db_from_args
    from direct.config import ConfigError, load_candidate
    from direct.scoring import calibration, labels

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
    target = _candidate_file(args.candidate)
    if not target.is_file():
        print(f"\nnot written: {target.name} does not exist (the tracked example file is never modified); "
              "create your local candidate file first")
        return 2
    try:
        backup = calibration.write_thresholds(target, report.proposed_pass, report.proposed_lane_floor,
                                              now or datetime.now(timezone.utc))
    except (OSError, ValueError, ConfigError) as exc:
        print(f"\nnot written: {exc}")
        return 2
    print(f"\nwrote thresholds.pass {report.proposed_pass:.3f} and thresholds.lane_floor "
          f"{report.proposed_lane_floor:.3f} to {target.name}; backup: {backup.name}")
    return 0
