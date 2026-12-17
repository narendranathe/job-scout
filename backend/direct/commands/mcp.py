"""mcp: run the agent-facing MCP server over stdio.

Needs the optional ``mcp`` package (``pip install mcp``); it is imported only
when the command runs, so ``python -m direct --help`` works without it.
"""

from __future__ import annotations

import sys


def register(subparsers):
    p = subparsers.add_parser(
        "mcp",
        help="run the MCP server (stdio) so agents can list/claim roles; needs `pip install mcp`",
    )
    p.add_argument("--check", action="store_true", help="verify the SDK is installed, print the tool names and exit")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.mcp_server import server, tools

    if args.check:
        try:
            server._server_class()
        except server.SdkMissing as exc:
            print(f"mcp SDK unavailable: {exc}", file=sys.stderr)
            return 2
        print("mcp SDK available; tools: " + ", ".join(tools.TOOL_NAMES))
        return 0
    try:
        return server.main(getattr(args, "db", None))
    except server.SdkMissing as exc:
        print(f"cannot start the MCP server: {exc}", file=sys.stderr)
        return 2
