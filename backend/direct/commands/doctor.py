"""doctor: check that the installation is configured for a safe real-profile run.

``python -m direct doctor [--ci] [--only GROUP ...] [--json]``

Offline and read-only.  Exit codes: 0 fine, 1 at least one failure, 2 warnings
only (``--ci``: warnings are reported as annotations and exit 0).  Messages carry
codes, counts and ages, never candidate values or file paths.  The checks live in
:mod:`direct.safe.doctor_checks`.
"""

from __future__ import annotations

from datetime import datetime, timezone

from direct.safe.doctor_checks import GROUPS


def register(subparsers):
    p = subparsers.add_parser("doctor", help="check profile, state protection, models, registry and public paths (offline)")
    p.add_argument("--ci", action="store_true",
                   help="workflow preflight: GitHub annotations, state/registry checks deferred, warnings exit 0")
    p.add_argument("--only", metavar="GROUP", action="append", choices=GROUPS,
                   help="run one check group only (repeatable): " + ", ".join(GROUPS))
    p.add_argument("--stale-hours", type=float, default=14.0, help="warn when the last sweep is older (default 14)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.exporters._db import resolve_db_path
    from direct.safe import doctor_checks as dc

    ctx = dc.Context(
        now=datetime.now(timezone.utc),
        db_path=resolve_db_path(getattr(args, "db", None)),
        ci=bool(args.ci),
        only=tuple(args.only or ()),
        stale_hours=args.stale_hours,
    )
    checks = dc.run_checks(ctx)
    if args.json:
        print(dc.render_json(checks, ctx.ci))
    else:
        print(dc.render_ci(checks) if ctx.ci else dc.render_text(checks))
    return dc.exit_code(checks, ctx.ci)
