"""Agent-facing MCP server for JobScout Direct Sourcing (stream 04).

The package is named ``mcp_server`` on purpose: a package called ``mcp`` would
shadow the official ``mcp`` SDK.  Importing it never needs the SDK:

* :mod:`direct.mcp_server.tools`    - plain-Python tool functions (no SDK)
* :mod:`direct.mcp_server.approval` - verify/consume side of the approval gate
* :mod:`direct.mcp_server.server`   - thin FastMCP wiring (SDK imported lazily)

The code *minting* side of the approval gate lives only in the human CLI
(``direct/commands/approve.py``); nothing in this package can create a code.
"""
