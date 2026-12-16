"""sweep: run collectors + stages over the targets and record a run."""

from __future__ import annotations

import fnmatch
import json
from datetime import datetime, timezone


def register(subparsers):
    p = subparsers.add_parser("sweep", help="collect, score and record one sweep")
    p.add_argument("--targets", metavar="PATTERN", nargs="+",
                   help="only companies matching these case-insensitive names/globs")
    p.add_argument("--mode", choices=("full", "fast"), default="full",
                   help="fast = tier 0/1 targets only (default: full)")
    p.add_argument("--dry-run", action="store_true",
                   help="run against an in-memory copy of the DB; persist nothing")
    p.add_argument("--fixtures-dir", metavar="DIR",
                   help="offline demo: serve responses from DIR/routes.json, no network, no sleeping")
    p.add_argument("--candidate", metavar="PATH", help="explicit candidate file")
    p.add_argument("--max-requests", type=int, default=None, help="hard cap on HTTP requests (live budget)")
    p.add_argument("--json", action="store_true", help="print the coverage JSON")
    p.set_defaults(func=run)


def _filter_targets(targets, patterns):
    if not patterns:
        return list(targets)
    pats = [p.casefold() for p in patterns]
    return [t for t in targets if any(fnmatch.fnmatchcase(t.company.casefold(), p) or p == t.company.casefold() for p in pats)]


def run(args) -> int:
    import sqlite3

    from direct import store
    from direct.cli import open_db_from_args
    from direct.collectors.base import discover_collectors, discovery_errors as collector_errors
    from direct.config import ConfigError, load_candidate, load_targets
    from direct.http import BudgetExceeded, PoliteClient
    from direct.pipeline import run_sweep
    from direct.stages.base import discover_stages, discovery_errors as stage_errors

    try:
        candidate = load_candidate(args.candidate)
        targets = _filter_targets(load_targets(), args.targets)
    except ConfigError as exc:
        print(f"config error: {exc}")
        return 2
    if not targets:
        print("no targets matched")
        return 2

    collectors = discover_collectors()
    stages = discover_stages()
    import_errors = {**collector_errors(), **stage_errors()}

    if args.fixtures_dir:
        from direct.testing import FakeClock, FakeTransport

        client = PoliteClient(FakeTransport.from_routes_file(args.fixtures_dir), FakeClock(),
                              cache=False, max_requests=args.max_requests)
    else:
        client = PoliteClient(max_requests=args.max_requests)

    conn = open_db_from_args(args)
    if args.dry_run:
        mem = sqlite3.connect(":memory:", isolation_level=None)
        mem.row_factory = sqlite3.Row
        conn.backup(mem)
        conn.close()
        conn = mem

    try:
        result = run_sweep(conn, targets, collectors, stages, client, candidate,
                           datetime.now(timezone.utc), args.mode, import_errors=import_errors)
    except BudgetExceeded as exc:
        print(f"aborted: {exc}")
        return 3

    if args.json:
        print(json.dumps(result.coverage, indent=2, sort_keys=True))
    else:
        summary = result.coverage["summary"]
        counts = ", ".join(f"{k}={v}" for k, v in sorted(summary["status_counts"].items()))
        tag = " (dry run, nothing persisted)" if args.dry_run else f" (run #{result.run_id})"
        print(f"sweep{tag}: {summary['targets']} targets [{counts}]")
        print(f"roles seen={summary['roles_seen']} new={summary['new_roles']} PASS={result.pass_count} "
              f"requests={client.total_requests}")
        if candidate.is_example:
            print("note: using candidate.example.json (placeholder profile); see 'show-config'")
        for flag in result.coverage["flags"]["degraded"]:
            print(f"degraded: {flag}")
        for err in result.coverage["errors"][:10]:
            print(f"error: {err}")
    conn.close()
    return 0
