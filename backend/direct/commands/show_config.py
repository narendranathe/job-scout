"""show-config: which candidate/targets files loaded (never prints values)."""

from __future__ import annotations

import json


def register(subparsers):
    p = subparsers.add_parser("show-config", help="show which config files loaded (no candidate values printed)")
    p.add_argument("--candidate", metavar="PATH", help="explicit candidate file")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.config import ConfigError, load_candidate, load_targets

    try:
        cand = load_candidate(getattr(args, "candidate", None))
    except ConfigError as exc:
        print(f"candidate: INVALID - {exc}")
        return 1
    try:
        targets = load_targets()
        ats_counts = {k: len(v) for k, v in sorted(targets.by_ats().items())}
        target_info = {"count": len(targets), "by_ats": ats_counts}
    except ConfigError as exc:
        print(f"targets: INVALID - {exc}")
        return 1
    info = {
        "candidate_file": cand.source,
        "candidate_is_example": cand.is_example,
        "targets": target_info,
    }
    if args.json:
        print(json.dumps(info, indent=2))
        return 0
    print(f"candidate file : {cand.source}")
    print(f"is_example     : {cand.is_example}")
    if cand.is_example:
        print("  (copy candidate.example.json to candidate.local.json and edit it)")
    print(f"targets        : {target_info['count']} ({', '.join(f'{k}={v}' for k, v in ats_counts.items())})")
    return 0
