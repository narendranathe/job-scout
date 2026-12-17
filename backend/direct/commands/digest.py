"""digest: send the new-PASS digest (or the daily heartbeat) to Discord / Telegram."""

from __future__ import annotations


def register(subparsers):
    p = subparsers.add_parser(
        "digest",
        help="send the new-PASS digest (never empty; one heartbeat line per day)",
        description="Deliver roles with verdict PASS/MAYBE and status 'new' to the configured channels "
                    "(DISCORD_WEBHOOK_URL, TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID), then mark them digested. "
                    "Only a successful delivery marks anything.",
    )
    p.add_argument("--dry-run", action="store_true", help="print the messages instead of sending; change nothing")
    p.add_argument("--send-initial", action="store_true",
                   help="when the database holds a single run, send the roles instead of baselining them silently")
    p.add_argument("--pass-cap", type=int, default=40, help="max PASS roles listed per digest (rest wait; default 40)")
    p.add_argument("--maybe-cap", type=int, default=10, help="max MAYBE roles listed per digest (default 10)")
    p.add_argument("--strict", action="store_true", help="exit 4 when a due message could not be delivered")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.cli import open_db_from_args
    from direct.scheduler import delivery, digest

    conn = open_db_from_args(args)
    try:
        senders = delivery.default_senders()
        if not args.dry_run and not senders:
            print("digest: no channel configured (set DISCORD_WEBHOOK_URL or TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID)")
        out = digest.run_digest(conn, None, senders, dry_run=args.dry_run, send_initial=args.send_initial,
                                pass_cap=args.pass_cap, maybe_cap=args.maybe_cap)
    finally:
        conn.close()
    if out.kind == "empty":
        print("digest: nothing new and the heartbeat is not due; nothing sent")
        return 0
    d = out.digest
    print(f"digest ({out.kind}): {len(d.pass_roles)} PASS, {len(d.maybe_roles)} MAYBE listed, "
          f"{out.marked} marked digested; {out.delivery.summary() if out.delivery else 'not sent'}")
    if args.strict and not args.dry_run and not out.sent:
        return 4
    return 0
