"""Thin MCP wiring (stdio) around :class:`direct.mcp_server.tools.Toolbox`.

The official ``mcp`` SDK is imported lazily inside :func:`build_server`, so
``import direct.mcp_server.server`` works without it.  Both SDK generations are
supported: ``mcp.server.fastmcp.FastMCP`` (1.x) and
``mcp.server.mcpserver.MCPServer`` (2.x, the renamed class).

No tool here (or anywhere in this package) can mint an approval code; see
``approval.py`` and the module docstring of ``tools.py``.
"""

import logging
import os
from typing import Any, Mapping, Optional

from direct.mcp_server import tools as _tools

log = logging.getLogger(__name__)

SERVER_NAME = "jobscout-direct"
INSTRUCTIONS = (
    "JobScout Direct Sourcing: roles pulled straight from employer ATS endpoints. "
    "Typical flow: list_new_pass -> get_role -> claim_role -> (prepare your work) -> request_approval "
    "-> wait for the human -> record_outcome. Keep a claim alive with heartbeat_claim. "
    + _tools.APPROVAL_RULE
)
READ_ONLY_INSTRUCTIONS = (
    "JobScout Direct Sourcing (read-only): browse the new-PASS queue with list_new_pass, search_roles and "
    "get_role, and check coverage_report. This server cannot claim roles or record outcomes. "
    + _tools.APPROVAL_RULE
)


class SdkMissing(RuntimeError):
    """The optional ``mcp`` package is not installed."""


def _server_class():
    try:
        from mcp.server.fastmcp import FastMCP  # mcp 1.x

        return FastMCP
    except ImportError:
        pass
    try:
        from mcp.server.mcpserver import MCPServer  # mcp 2.x

        return MCPServer
    except ImportError:
        raise SdkMissing("the 'mcp' package is not installed (pip install mcp)") from None


def _annotations(read_only: bool):
    try:
        from mcp.types import ToolAnnotations

        return ToolAnnotations(readOnlyHint=read_only, destructiveHint=False, openWorldHint=False)
    except Exception:  # noqa: BLE001 - annotations are optional metadata
        return None


READ_ONLY_ENV_VAR = "DIRECT_MCP_READ_ONLY"
_TRUE_WORDS = frozenset({"1", "true", "yes", "on"})


def read_only_from_env(environ: Optional[Mapping[str, str]] = None) -> bool:
    """True when ``DIRECT_MCP_READ_ONLY`` is 1/true/yes/on (read-only deployment)."""
    env = os.environ if environ is None else environ
    return str(env.get(READ_ONLY_ENV_VAR, "")).strip().lower() in _TRUE_WORDS


def build_server(
    db_path: Any = None, clock: Any = None, *, toolbox: Optional[_tools.Toolbox] = None, read_only: bool = False
):
    """Create the MCP server object (not started).  Raises :class:`SdkMissing`.

    ``read_only=True`` registers only the read tools and opens the database
    strictly read-only (split deployment, see README); a supplied ``toolbox``
    is used as it is and ``read_only`` then only limits which tools are listed.
    """
    server = _server_class()(SERVER_NAME, instructions=READ_ONLY_INSTRUCTIONS if read_only else INSTRUCTIONS)
    box = toolbox or _tools.Toolbox(db_path, clock=clock, read_only=read_only)

    def list_new_pass(
        limit: int = _tools.DEFAULT_LIMIT,
        since: Optional[str] = None,
        min_score: Optional[float] = None,
        include_claimed: bool = True,
        offset: int = 0,
        sort: str = "score",
    ) -> dict[str, Any]:
        return box.list_new_pass(limit, since, min_score, include_claimed, offset, sort)

    def search_roles(
        query: Optional[str] = None,
        verdict: Optional[str] = None,
        company: Optional[str] = None,
        limit: int = _tools.DEFAULT_LIMIT,
        offset: int = 0,
    ) -> dict[str, Any]:
        return box.search_roles(query, verdict, company, limit, offset)

    def get_role(url: str) -> dict[str, Any]:
        return box.get_role(url)

    def claim_role(url: str, agent_id: str, ttl_minutes: int = _tools.DEFAULT_CLAIM_TTL_MINUTES) -> dict[str, Any]:
        return box.claim_role(url, agent_id, ttl_minutes)

    def release_role(url: str, agent_id: str) -> dict[str, Any]:
        return box.release_role(url, agent_id)

    def heartbeat_claim(url: str, agent_id: str) -> dict[str, Any]:
        return box.heartbeat_claim(url, agent_id)

    def request_approval(url: str, agent_id: str, note: str = "") -> dict[str, Any]:
        return box.request_approval(url, agent_id, note)

    def coverage_report() -> dict[str, Any]:
        return box.coverage_report()

    def record_outcome(
        url: str, status: str, approval_code: Optional[str] = None, agent_id: Optional[str] = None
    ) -> dict[str, Any]:
        return box.record_outcome(url, status, approval_code, agent_id)

    handlers = {
        fn.__name__: fn
        for fn in (
            list_new_pass,
            search_roles,
            get_role,
            claim_role,
            release_role,
            heartbeat_claim,
            request_approval,
            coverage_report,
            record_outcome,
        )
    }
    for name, (is_read, description) in _tools.TOOL_SPECS.items():
        if read_only and not is_read:
            continue  # the agent never even sees tools that could change state
        kwargs = {"name": name, "description": f"{description} {_tools.APPROVAL_RULE}"}
        notes = _annotations(is_read)
        if notes is not None:
            kwargs["annotations"] = notes
        try:
            server.tool(**kwargs)(handlers[name])
        except TypeError:  # an SDK build without the annotations argument
            kwargs.pop("annotations", None)
            server.tool(**kwargs)(handlers[name])
    return server


def main(db_path: Any = None, read_only: Optional[bool] = None) -> int:
    """Run the server over stdio (blocks).  Nothing is printed to stdout.

    ``read_only`` defaults to ``$DIRECT_MCP_READ_ONLY`` (see :func:`read_only_from_env`).
    """
    server = build_server(db_path, read_only=read_only_from_env() if read_only is None else read_only)
    server.run("stdio")
    return 0
