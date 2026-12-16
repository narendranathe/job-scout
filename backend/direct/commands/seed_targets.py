"""seed-targets: regenerate targets/seed.json from backend/config/companies.py."""

from __future__ import annotations


def register(subparsers):
    p = subparsers.add_parser("seed-targets", help="regenerate targets/seed.json from config/companies.py")
    p.add_argument("--out", metavar="PATH", help="write somewhere else (default: targets/seed.json)")
    p.add_argument("--check", action="store_true", help="exit 1 if seed.json is out of date; write nothing")
    p.set_defaults(func=run)


def run(args) -> int:
    import json
    from pathlib import Path

    from direct import config

    if args.check:
        path = config.TARGETS_DIR / "seed.json"
        current = json.loads(path.read_text("utf-8")).get("targets") if path.is_file() else None
        fresh = config.generate_seed()
        if current != fresh:
            print("seed.json is out of date; run: python -m direct seed-targets")
            return 1
        print("seed.json is up to date")
        return 0
    path = config.write_seed(Path(args.out) if args.out else None)
    print(f"wrote {len(config.generate_seed())} targets to {path}")
    return 0
