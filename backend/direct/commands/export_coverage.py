"""export-coverage: write the dashboard's coverage JSON and role shards.

Outputs (default directory ``frontend/public``, both gitignored):

* ``direct-coverage.json``      the coverage document (< 200 KB, schema_version)
* ``direct-roles/page-N.json``  PASS/MAYBE roles, 100 per page, newest first
* ``direct-roles/index.json``   page count and totals

The database is opened read-only; the command never writes to it and never
touches the network.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT_DIR = REPO_ROOT / "frontend" / "public"


def register(subparsers):
    p = subparsers.add_parser(
        "export-coverage",
        help="write direct-coverage.json and paginated direct-roles/ shards for the dashboard",
    )
    p.add_argument("--out-dir", metavar="DIR", default=str(DEFAULT_OUT_DIR),
                   help="output directory (default: frontend/public)")
    p.add_argument("--per-page", type=int, default=100, help="roles per shard page (default 100)")
    p.add_argument("--history-runs", type=int, default=100, help="how many recent runs to scan (default 100)")
    p.add_argument("--stale-hours", type=float, default=36.0, help="alarm when the last sweep is older (default 36)")
    p.add_argument("--no-shards", action="store_true", help="skip the role shards")
    p.add_argument("--no-targets", action="store_true", help="do not read the configured targets (DB-only view)")
    p.add_argument("--json", action="store_true", help="print a machine-readable summary")
    p.set_defaults(func=run)


def _configured_targets():
    try:
        from direct.config import load_targets

        return list(load_targets())
    except Exception as exc:  # noqa: BLE001
        log.warning("export-coverage: targets unavailable (%s); not_covered will omit never-swept targets",
                    type(exc).__name__)
        return None


def run(args) -> int:
    from direct.exporters._db import open_readonly, resolve_db_path
    from direct.exporters.coverage import build_coverage, write_coverage
    from direct.exporters.shards import privacy_terms_from_candidate, write_role_shards

    db_path = resolve_db_path(getattr(args, "db", None))
    conn = open_readonly(db_path)
    if conn is None:
        print(f"no database at {db_path}; run `python -m direct sweep` first", file=sys.stderr)
        return 2
    out_dir = Path(args.out_dir)
    try:
        doc = build_coverage(
            conn,
            targets=None if args.no_targets else _configured_targets(),
            history_runs=args.history_runs,
            stale_hours=args.stale_hours,
        )
        cov_path = write_coverage(doc, out_dir / "direct-coverage.json")
        index = None
        if not args.no_shards:
            index = write_role_shards(conn, out_dir / "direct-roles", per_page=args.per_page,
                                      privacy_terms=privacy_terms_from_candidate())
    finally:
        conn.close()
    summary = {
        "coverage": str(cov_path),
        "health": doc["health"]["level"],
        "alarms": len(doc["alarms"]),
        "targets": len(doc["targets"]),
        "not_covered": len(doc["not_covered"]),
        "shards": None if index is None else {"pages": index["pages"], "total": index["total"]},
    }
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(f"wrote {cov_path} (health={summary['health']}, alarms={summary['alarms']}, "
              f"targets={summary['targets']}, not_covered={summary['not_covered']})")
        if index is not None:
            print(f"wrote {index['pages']} role page(s) / {index['total']} roles to {out_dir / 'direct-roles'}")
    return 0
