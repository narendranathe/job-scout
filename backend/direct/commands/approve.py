"""approve: the human side of the approval gate.

``python -m direct approve --list``   roles waiting for approval.
``python -m direct approve <url>``    interactive confirm, then print a
one-time code (15 minutes, bound to that url, stored only as a hash).

This module is the ONLY place a code is minted.  It is not imported by the MCP
tools or server, and it refuses to run without an interactive terminal.
"""

from __future__ import annotations

import json
import re
import secrets
import sys
from typing import Callable, Optional

CONFIRM_WORD = "APPROVE"
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def register(subparsers):
    p = subparsers.add_parser(
        "approve",
        help="human approval gate: list roles awaiting approval or mint a one-time approval code",
    )
    p.add_argument("url", nargs="?", help="role url to approve (interactive; prints a one-time code)")
    p.add_argument("--list", action="store_true", help="list roles with status awaiting_approval")
    p.add_argument("--json", action="store_true", help="with --list: machine-readable output")
    p.add_argument(
        "--force",
        action="store_true",
        help="allow approving a role that is not awaiting_approval (still interactive)",
    )
    p.set_defaults(func=run)


def _safe(text, limit: int = 300) -> str:
    """Agent-supplied text must not be able to inject terminal escapes."""
    return " ".join(_CONTROL_RE.sub(" ", str(text or "")).split())[:limit]


def awaiting_roles(conn) -> list[dict]:
    from direct import store
    from direct.mcp_server import approval

    out = []
    for role in store.list_roles(conn, status="awaiting_approval", limit=1000):
        req = {}
        raw = approval.kv_get(conn, approval.request_key(role["url"]))
        if raw:
            try:
                req = json.loads(raw)
            except ValueError:
                req = {}
        out.append(
            {
                "url": role["url"],
                "company": role["company"],
                "title": role["title"],
                "agent": role.get("claimed_by"),
                "note": _safe(req.get("note")),
                "requested_at": req.get("requested_at"),
                "code_active": approval.has_active_code(conn, role["url"], store.now_iso()),
            }
        )
    return out


def mint_code(conn, url: str, now, ttl_seconds: Optional[int] = None) -> str:
    """Create the one-time code for ``url`` (replacing any earlier one) and
    return it in display form ``XXXXX-XXXXX``.  Only the salted hash is stored."""
    from direct import store
    from direct.mcp_server import approval
    from direct.models import iso_utc

    ts = iso_utc(now)
    ttl = approval.APPROVAL_TTL_SECONDS if ttl_seconds is None else int(ttl_seconds)
    code = "".join(secrets.choice(approval.CODE_ALPHABET) for _ in range(approval.CODE_LENGTH))
    salt = secrets.token_hex(16)
    record = {
        "salt": salt,
        "hash": approval.hash_code(code, salt),
        "minted_at": ts,
        "expires_at": _add_seconds(ts, ttl),
        "used": False,
    }
    with store.transaction(conn):
        store.set_kv(conn, approval.record_key(url), json.dumps(record, sort_keys=True), ts)
        store.set_kv(conn, approval.fail_key(url), "0", ts)
    return f"{code[:5]}-{code[5:]}"


def _add_seconds(ts: str, seconds: int) -> str:
    from datetime import datetime, timedelta, timezone

    base = datetime.fromisoformat(ts.replace("Z", "+00:00")) + timedelta(seconds=seconds)
    return base.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def approve_role(
    conn,
    url: str,
    *,
    now,
    interactive: bool,
    read_line: Callable[[str], str],
    write: Callable[[str], None],
    force: bool = False,
) -> int:
    """Interactive flow; returns the process exit code."""
    from direct import store
    from direct.mcp_server import approval

    if not interactive:
        write("approve needs an interactive terminal (stdin and stdout must be a TTY); nothing was minted.")
        return 2
    role = store.get_role(conn, url)
    if role is None:
        write("no role with that url in the store.")
        return 1
    if role["status"] in ("applied", "skipped", "closed") or role.get("closed_at"):
        write(f"role is not open for approval (status {role['status']}).")
        return 1
    if role["status"] != "awaiting_approval" and not force:
        write(f"role status is {role['status']}, not awaiting_approval; no agent asked for approval. Use --force to continue.")
        return 1
    req = {}
    raw = approval.kv_get(conn, approval.request_key(url))
    if raw:
        try:
            req = json.loads(raw)
        except ValueError:
            req = {}
    write(f"Company : {_safe(role['company'], 120)}")
    write(f"Title   : {_safe(role['title'], 160)}")
    write(f"Location: {_safe(role.get('location'), 120)}")
    write(f"Verdict : {role['verdict']} (score {role.get('score')})")
    write(f"URL     : {_safe(url, 300)}")
    write(f"Agent   : {_safe(role.get('claimed_by')) or '-'}")
    write(f"Note    : {_safe(req.get('note')) or '-'}")
    write("")
    write("Review the application yourself. Approving only lets the claiming agent record this role as")
    write("applied; this system never submits anything. You submit it.")
    answer = read_line(f"Type {CONFIRM_WORD} to mint a one-time code (anything else cancels): ")
    if (answer or "").strip() != CONFIRM_WORD:
        write("cancelled; nothing was minted.")
        return 1
    code = mint_code(conn, url, now)
    write("")
    write(f"One-time approval code: {code}")
    write(f"Valid for {approval.APPROVAL_TTL_SECONDS // 60} minutes, once, for this url only. It is shown only now.")
    write("Give it to your agent for record_outcome(url, 'applied', approval_code).")
    return 0


def run(args) -> int:
    from direct import store
    from direct.cli import open_db_from_args

    if not args.list and not args.url:
        print("usage: python -m direct approve <url> | --list", file=sys.stderr)
        return 2
    conn = open_db_from_args(args)
    try:
        if args.list:
            rows = awaiting_roles(conn)
            if args.json:
                print(json.dumps(rows, indent=2, sort_keys=True))
                return 0
            if not rows:
                print("no roles are awaiting approval")
                return 0
            for r in rows:
                print(f"{r['company']} | {r['title']}")
                print(f"  {r['url']}")
                print(f"  agent={r['agent'] or '-'} requested={r['requested_at'] or '-'} code_active={r['code_active']}")
                if r["note"]:
                    print(f"  note: {r['note']}")
            return 0
        interactive = bool(sys.stdin.isatty() and sys.stdout.isatty())
        return approve_role(
            conn,
            args.url,
            now=store.now_iso(),
            interactive=interactive,
            read_line=input,
            write=print,
            force=args.force,
        )
    finally:
        conn.close()
