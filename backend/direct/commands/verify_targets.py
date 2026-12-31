"""verify-targets: re-check targets live within a request budget, record dated results.

``python -m direct verify-targets --budget N [--only FILTER] [--force] [--dry-run]``

One probe per target (a listing request or the API's own total; see
``coverage_rules.build_probe``) through the polite client, so robots.txt, the per-host
rate limit and the generic user agent apply.  The client runs with a single attempt
per request: a 429 stops that host for the rest of the run (the remaining targets on
it are recorded as ``skipped: host_rate_limited``) and is never retried harder.
``--budget`` is a hard cap on transport calls (robots.txt fetches included); when it
runs out the remaining targets keep their previous result.  The robots.txt each host
answered is hashed and stored per host (decision-time hash); a change that makes a collected
path disallowed is recorded as ``drift`` and raises the ``robots_drift`` alarm.
``--robots-only`` does just that check (one request per host); ``--mark-tos-reviewed``
stamps today's date as ``tos_reviewed_on`` (180 days until the ToS review is stale).  Results are written to
``targets/verified.json`` (schema: ``coverage_rules.VERIFIED_SCHEMA``); a result older
than 30 days is stale and gets re-checked on the next run.
"""

from __future__ import annotations

import fnmatch
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Iterable, Optional

from core import private
from direct import coverage_rules as rules


def register(subparsers):
    p = subparsers.add_parser(
        "verify-targets",
        help="re-check every target live within a request budget and record dated results",
        description="Probe each target once through the polite client (robots.txt, 1 req/s/host, honest user agent) "
                    "and write a dated result per target to targets/verified.json. A 429 stops that host for the run. "
                    "Non-Workday employers go first. Results older than 30 days are stale and re-checked.",
    )
    p.add_argument("--budget", type=int, default=None, metavar="N",
                   help="hard cap on HTTP requests this run (robots.txt fetches count); required except with "
                        "--mark-tos-reviewed")
    p.add_argument("--robots-only", action="store_true",
                   help="only fetch robots.txt once per host and record / compare its hash (compliance drift); "
                        "costs one request per host")
    p.add_argument("--mark-tos-reviewed", action="store_true",
                   help="no requests: record today as tos_reviewed_on for the targets selected by --only")
    p.add_argument("--only", metavar="FILTER",
                   help="comma-separated: an ats name (workday), tier:N, or a company glob ('Acme*'); case-insensitive")
    p.add_argument("--force", action="store_true", help="re-check targets whose result is still fresh")
    p.add_argument("--dry-run", action="store_true", help="probe and report, but do not write verified.json")
    p.add_argument("--out", metavar="PATH", help="verified file to read and write (default targets/verified.json)")
    p.add_argument("--fixtures-dir", metavar="DIR",
                   help="offline demo: serve responses from DIR/routes.json, no network, no sleeping")
    p.add_argument("--json", action="store_true", help="print the run report as JSON")
    p.set_defaults(func=run)


def without_private(targets: Iterable) -> list:
    """Private companies (core/private.py) are not probed by Direct Sourcing."""
    return [t for t in targets if not private.is_private(t.company)]


def filter_targets(targets: Iterable, expr: Optional[str]) -> list:
    """Targets matching ``expr`` (see ``--only``); everything when ``expr`` is empty."""
    targets = list(targets)
    parts = [p.strip().casefold() for p in (expr or "").split(",") if p.strip()]
    if not parts:
        return targets
    out = []
    for t in targets:
        for part in parts:
            if part.startswith("tier:"):
                hit = part[5:].isdigit() and t.tier == int(part[5:])
            else:
                hit = part == t.ats.casefold() or fnmatch.fnmatchcase(t.company.casefold(), part)
            if hit:
                out.append(t)
                break
    return out


@dataclass
class VerifyReport:
    requests: int = 0
    budget: Optional[int] = None
    budget_exhausted: bool = False
    checked: list = field(default_factory=list)          # companies probed this run
    skipped_fresh: list = field(default_factory=list)
    not_checked: list = field(default_factory=list)      # budget ran out first
    stopped_hosts: list = field(default_factory=list)    # hosts stopped after a 429
    status_counts: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "requests": self.requests, "budget": self.budget, "budget_exhausted": self.budget_exhausted,
            "checked": len(self.checked), "skipped_fresh": len(self.skipped_fresh),
            "not_checked": len(self.not_checked), "stopped_hosts": sorted(self.stopped_hosts),
            "status_counts": dict(sorted(self.status_counts.items())),
        }


def _record(doc: dict, target, today: date, status: str, *, requests: int, http_status=None, count=None,
            probe=None, skip_reason=None, detail: str = "") -> None:
    entry = rules.entry_for(doc, target.company, create=True)
    entry["_verified"] = {
        "status": status, "checked_on": today.isoformat(), "http_status": http_status, "count": count,
        "requests": requests, "probe": probe, "skip_reason": skip_reason, "detail": detail[:200],
    }


def _no_probe_reason(target) -> Optional[tuple[str, str]]:
    if not target.enabled:
        return "disabled", "access.enabled is false: never contacted"
    if target.restricted:
        return "restricted", f"access.tos={target.access.get('tos')}: never contacted"
    if target.ats in rules.NO_PROBE_ATS or rules.build_probe(target) is None:
        return "no_probe", f"ats {target.ats!r}: no request by design (see portals.md / the target's reason)"
    return None


def verify(targets: Iterable, client, doc: dict, today: date, *, force: bool = False) -> VerifyReport:
    """Probe ``targets`` (already filtered) and update ``doc`` in place.

    ``BudgetExceeded`` from the client ends the run: targets not reached keep their
    previous result and are listed in the report.
    """
    from direct.http import BudgetExceeded

    report = VerifyReport(budget=getattr(client, "max_requests", None))
    stopped: set[str] = set()
    ordered = rules.plan_order(targets)
    for i, target in enumerate(ordered):
        skip = _no_probe_reason(target)
        if skip is not None:
            _record(doc, target, today, "skipped", requests=0, skip_reason=skip[0], detail=skip[1])
            report.status_counts["skipped"] = report.status_counts.get("skipped", 0) + 1
            continue
        previous = (rules.entry_for(doc, target.company) or {}).get("_verified")
        if not force and not rules.needs_check(previous, today):
            report.skipped_fresh.append(target.company)
            continue
        probe = rules.build_probe(target)
        if probe.host in stopped:
            _record(doc, target, today, "skipped", requests=0, probe=probe.label, skip_reason="host_rate_limited",
                    detail=f"{probe.host} answered HTTP 429 earlier in this run; not retried")
            report.status_counts["skipped"] = report.status_counts.get("skipped", 0) + 1
            continue
        before = client.total_requests
        try:
            res = client.request(probe.method, probe.url, params=probe.params, json=probe.json, headers=probe.headers)
        except BudgetExceeded:
            report.budget_exhausted = True
            report.not_checked = [t.company for t in ordered[i:] if _no_probe_reason(t) is None]
            break
        outcome = rules.interpret_probe(target, probe, res)
        used = client.total_requests - before
        _record(doc, target, today, outcome.status, requests=used, http_status=outcome.http_status,
                count=outcome.count, probe=probe.label, detail=outcome.detail)
        report.checked.append(target.company)
        report.status_counts[outcome.status] = report.status_counts.get(outcome.status, 0) + 1
        if outcome.status == "rate_limited":
            stopped.add(probe.host)
    report.stopped_hosts = sorted(stopped)
    report.requests = client.total_requests
    doc["generated_on"] = today.isoformat()
    return report


def record_robots(doc: dict, recorder, targets: Iterable, today: date) -> int:
    """Hash the robots.txt answers ``recorder`` saw into ``doc['hosts']``; returns hosts recorded."""
    wanted = rules.paths_by_host(targets)
    n = 0
    for host, (status, text) in sorted(recorder.seen.items()):
        if host in wanted:
            rules.record_host_robots(doc, host, status, text, wanted[host], today)
            n += 1
    return n


def check_robots(targets: Iterable, client, today: date) -> list:
    """Fetch ``/robots.txt`` once per host of ``targets`` (the client's transport must be a
    :class:`coverage_rules.RobotsRecorder`).  Returns hosts not reached because the budget ran out."""
    from direct.http import BudgetExceeded

    hosts = sorted(rules.paths_by_host(targets))
    for i, host in enumerate(hosts):
        try:
            client.get(f"https://{host}/robots.txt")
        except BudgetExceeded:
            return hosts[i:]
    return []


def mark_tos_reviewed(doc: dict, targets: Iterable, today: date) -> list:
    done = []
    for t in targets:
        entry = rules.entry_for(doc, t.company, create=True)
        entry.setdefault("_compliance", {})["tos_reviewed_on"] = today.isoformat()
        done.append(t.company)
    return done


def _write_atomic(path, text: str) -> None:
    """Write via a temp file and rename, so an interrupted run cannot leave invalid JSON."""
    import os

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_doc(path, today: date) -> dict:
    import json

    p = rules.verified_path(path)
    if p.exists():
        doc = json.loads(p.read_text("utf-8"))
        errors = rules.validate_verified(doc)
        if errors:
            raise ValueError(f"{p}: not a valid verified file: {errors[0]}")
        return doc
    return rules.empty_verified(today)


def run(args) -> int:
    from direct.config import ConfigError, load_targets
    from direct.http import PoliteClient, RequestsTransport

    if args.budget is None and not args.mark_tos_reviewed:
        print("error: --budget is required")
        return 2
    if args.budget is not None and args.budget < 1:
        print("error: --budget must be at least 1")
        return 2
    if args.mark_tos_reviewed and not args.only:
        print("error: --mark-tos-reviewed needs --only, so a review is recorded for named targets, never for all of them")
        return 2
    today = datetime.now(timezone.utc).date()
    try:
        targets = filter_targets(load_targets(), args.only)
        if not args.mark_tos_reviewed:  # everything else sends requests
            targets = without_private(targets)
        doc = _load_doc(args.out, today)
    except (ConfigError, ValueError) as exc:
        print(f"config error: {exc}")
        return 2
    if not targets:
        print("no targets matched")
        return 2

    if args.mark_tos_reviewed:
        done = mark_tos_reviewed(doc, targets, today)
        if not args.dry_run:
            _write_atomic(rules.verified_path(args.out), rules.dump_verified(doc))
        print(f"tos_reviewed_on={today.isoformat()} recorded for {len(done)} target(s)")
        return 0

    if args.fixtures_dir:
        from direct.testing import FakeClock, FakeTransport

        try:
            transport, clock = FakeTransport.from_routes_file(args.fixtures_dir), FakeClock()
        except (OSError, ValueError) as exc:
            print(f"config error: cannot read fixtures from {args.fixtures_dir}: {exc}")
            return 2
    else:
        transport, clock = RequestsTransport(), None
    recorder = rules.RobotsRecorder(transport)
    client = PoliteClient(recorder, clock, cache=False, max_requests=args.budget, max_attempts=1)

    report = VerifyReport(budget=args.budget)
    if args.robots_only:
        left = check_robots(targets, client, today)
        report.requests, report.budget_exhausted, report.not_checked = client.total_requests, bool(left), left
    else:
        report = verify(targets, client, doc, today, force=args.force)
    hosts = record_robots(doc, recorder, targets, today)
    drifted = sorted(h for h, r in doc.get("hosts", {}).items() if r.get("drift"))
    if not args.dry_run:
        path = rules.verified_path(args.out)
        _write_atomic(path, rules.dump_verified(doc))
    if args.json:
        import json

        print(json.dumps({**report.to_dict(), "robots_hosts": hosts, "robots_drift": drifted}, indent=2, sort_keys=True))
    else:
        counts = ", ".join(f"{k}={v}" for k, v in sorted(report.status_counts.items())) or "-"
        tag = " (dry run, nothing written)" if args.dry_run else ""
        print(f"verify-targets{tag}: requests={report.requests}/{args.budget} checked={len(report.checked)} "
              f"fresh-skipped={len(report.skipped_fresh)} robots-hosts={hosts} [{counts}]")
        for host in report.stopped_hosts:
            print(f"stopped host after HTTP 429: {host}")
        for host in drifted:
            print(f"ROBOTS DRIFT: {host} now disallows a collected path")
        if report.budget_exhausted:
            print(f"budget exhausted: {len(report.not_checked)} target(s) not checked this run")
    return 0
