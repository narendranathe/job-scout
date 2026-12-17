"""alarms: evaluate coverage alarms and notify on change (de-duplicated)."""

from __future__ import annotations


def register(subparsers):
    p = subparsers.add_parser(
        "alarms",
        help="raise / re-alert / resolve coverage alarms",
        description="Compare the latest sweep with the previous one (and the environment: DIRECT_STATE_RESTORED, "
                    "DIRECT_EXPECTED_DEGRADED) and send NEW / STILL UNRESOLVED / RESOLVED notices. "
                    "The same alarm is not re-sent every run.",
    )
    p.add_argument("--dry-run", action="store_true", help="print what would be sent; persist nothing")
    p.add_argument("--realert-hours", type=float, default=24.0, help="re-alert an unresolved alarm after N hours (default 24)")
    p.add_argument("--stale-hours", type=float, default=14.0, help="alarm when no sweep ran for N hours (default 14)")
    p.add_argument("--strict", action="store_true", help="exit 4 when a due notice could not be delivered")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.cli import open_db_from_args
    from direct.scheduler import alarms, delivery

    conn = open_db_from_args(args)
    try:
        senders = delivery.default_senders()
        out = alarms.run_alarms(conn, None, senders, dry_run=args.dry_run, realert_hours=args.realert_hours,
                                stale_hours=args.stale_hours)
    finally:
        conn.close()
    by_type = {t: sum(1 for n in out.notices if n.type == t) for t in ("new", "reminder", "resolved")}
    print(f"alarms: {len(out.active)} active; notices new={by_type['new']} reminder={by_type['reminder']} "
          f"resolved={by_type['resolved']}; " + (out.delivery.summary() if out.delivery else "nothing to send"))
    if args.strict and out.notices and not args.dry_run and not out.sent:
        return 4
    return 0
