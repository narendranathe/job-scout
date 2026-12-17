"""eval: golden-set evaluation of the funnel.

``python -m direct eval`` runs the synthetic golden set through the real stage
chain (dedupe, knockouts, semantic with the deterministic hash embedder) on a
throw-away database, prints per-rule precision / recall, the false-knockout rate
on must-keep roles, PASS precision / recall, dedupe accuracy and the invariants,
and exits non-zero when ``direct/evalkit/thresholds.json`` is not met.

It never touches ``--db``, the network or the real candidate file.

Exit codes: 0 all thresholds met, 1 a threshold or invariant failed, 2 the eval
could not run (missing stage, unreadable golden / thresholds file).
"""

from __future__ import annotations

import json


def register(subparsers):
    p = subparsers.add_parser("eval", help="run the golden-set evaluation of the funnel (exit 1 below thresholds)")
    p.add_argument("--golden", metavar="PATH", help="golden.jsonl to use (default: the packaged synthetic set)")
    p.add_argument("--thresholds", metavar="PATH", help="thresholds.json to use (default: the packaged one)")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    p.add_argument("--no-failures", action="store_true", help="do not list failing cases")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.evalkit.golden import GoldenError
    from direct.evalkit.runner import ThresholdsError, format_report, run_eval
    from direct.evalkit.simulate import MissingStageError

    try:
        report = run_eval(args.golden, args.thresholds)
    except MissingStageError as exc:
        print(f"eval cannot run: {exc}")
        return 2
    except (GoldenError, ThresholdsError) as exc:
        print(f"eval cannot run: {exc}")
        return 2
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(format_report(report, show_failures=not args.no_failures))
    return 0 if report.passed else 1
