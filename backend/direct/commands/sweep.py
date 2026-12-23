"""sweep: run collectors + stages over the targets and record a run."""

from __future__ import annotations

import fnmatch
import json
import sys
from datetime import datetime, timezone

#: progress lines per stage (the first, the last and a few in between); count-based, never clock-based
MAX_PROGRESS_LINES = 20

_PROGRESS_TEXT = {
    "collect": lambda done, total: f"collect {done}/{total} targets",
    "semantic": lambda done, total: f"semantic embedded {done}/{total} passages ({int(100 * done / total + 0.5)}%)",
    "rerank": lambda done, total: f"rerank {done}/{total}",
}


class ProgressPrinter:
    """``progress(stage, done, total)`` callback that writes throttled ``progress: ...`` lines to a
    stream (stderr by default, so stdout and ``--json`` stay untouched).

    Lines hold counts only (never a company, title or URL).  Throttling is by count: the first
    report of a stage prints at once, then one line each time ``done`` crosses a step of
    ``ceil(total / (max_lines - 2))``, then the final one (``done == total``), so a stage prints
    at most ``max_lines`` lines.  A stage that stops early still gets its last count: it is
    printed when another stage starts reporting or on :meth:`flush`.  A stage that starts over
    (its total changes or ``done`` goes back, as when the embedder falls back) is counted afresh."""

    def __init__(self, stream=None, max_lines: int = MAX_PROGRESS_LINES):
        self.stream = stream
        self.max_lines = max(3, max_lines)
        self._printed: dict = {}                    # stage -> (done, total) of the last printed line
        self._pending: dict = {}                    # stage -> latest (done, total) not printed yet
        self._active = None

    def __call__(self, stage: str, done: int, total: int) -> None:
        if stage not in _PROGRESS_TEXT or total <= 0:
            return
        done = max(0, min(int(done), int(total)))
        if self._active not in (None, stage):
            self.flush(self._active)
        self._active = stage
        self._pending[stage] = (done, total)
        last = self._printed.get(stage)
        if last is not None and (total != last[1] or done < last[0]):
            last = None
        if last is not None:
            step = -(-total // (self.max_lines - 2))
            if done == last[0] or not (done == total or done // step > last[0] // step):
                return
        self._emit(stage)

    def flush(self, stage=None) -> None:
        """Print the latest report of ``stage`` (default: every stage) that was throttled away."""
        for name in [stage] if stage else list(self._pending):
            if name in self._pending:
                self._emit(name)

    def _emit(self, stage: str) -> None:
        done, total = self._pending.pop(stage)
        self._printed[stage] = (done, total)
        try:
            print(f"progress: {_PROGRESS_TEXT[stage](done, total)}", file=self.stream or sys.stderr, flush=True)
        except (OSError, ValueError):               # a closed or broken stderr must never stop a sweep
            pass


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

    progress = ProgressPrinter()
    try:
        result = run_sweep(conn, targets, collectors, stages, client, candidate,
                           datetime.now(timezone.utc), args.mode, import_errors=import_errors,
                           progress=progress)
    except BudgetExceeded as exc:
        progress.flush()
        print(f"aborted: {exc}")
        return 3
    progress.flush()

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
