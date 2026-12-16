"""Stream 04: server wiring, SDK smoke test (skipped when the SDK is absent), CLI command."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from direct.mcp_server import server, tools
from direct.mcp_server.tools import TOOL_NAMES, TOOL_SPECS

from .test_mcp_support import URL, URL2, Clock, box, seed

BACKEND = Path(__file__).resolve().parents[2]
README = Path(server.__file__).with_name("README.md")


def _sdk_present() -> bool:
    try:
        server._server_class()
        return True
    except server.SdkMissing:
        return False


needs_sdk = pytest.mark.skipif(not _sdk_present(), reason="the optional 'mcp' package is not installed in this environment")


def _decode(result):
    """CallToolResult (2.x) / (content, structured) tuple (1.x) -> the tool's dict."""
    structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if structured:
        return structured
    content = getattr(result, "content", None)
    if content is None and isinstance(result, tuple):
        content = result[0]
    if content is None:
        content = result
    return json.loads(content[0].text)


async def _via_sdk(srv, calls):
    """Drive the server in-process through the SDK's own client; returns (tool names, results)."""
    import mcp

    if hasattr(mcp, "Client"):  # 2.x
        async with mcp.Client(srv) as client:
            listed = await client.list_tools()
            results = [await client.call_tool(name, args) for name, args in calls]
    else:  # 1.x
        from mcp.shared.memory import create_connected_server_and_client_session

        async with create_connected_server_and_client_session(srv._mcp_server) as client:
            listed = await client.list_tools()
            results = [await client.call_tool(name, args) for name, args in calls]
    return listed, results


# ---- imports without the SDK ------------------------------------------------ #


def test_server_module_imports_cleanly_without_the_sdk():
    script = (
        "import sys\n"
        "sys.modules['mcp'] = None\n"  # makes every `import mcp...` raise ImportError
        "import direct, direct.mcp_server, direct.mcp_server.server as s, direct.mcp_server.tools\n"
        "try:\n"
        "    s.build_server()\n"
        "except s.SdkMissing as e:\n"
        "    print('SdkMissing', e)\n"
        "else:\n"
        "    raise SystemExit('build_server should need the SDK')\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "SdkMissing" in proc.stdout and "pip install mcp" in proc.stdout


def test_cli_without_the_sdk_is_listed_and_degrades_politely():
    script = (
        "import sys\n"
        "sys.modules['mcp'] = None\n"
        "from direct.cli import main, build_parser, COMMAND_IMPORT_ERRORS\n"
        "assert not build_parser().epilog, build_parser().epilog\n"  # `mcp` / `approve` still import fine
        "raise SystemExit(main(['mcp', '--check']))\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2 and "pip install mcp" in proc.stderr
    assert proc.stdout == ""


def test_package_is_not_named_mcp():
    assert server.__name__ == "direct.mcp_server.server"
    assert not (BACKEND / "direct" / "mcp").exists() and not (BACKEND / "direct" / "mcp.py").exists()


# ---- registration ----------------------------------------------------------- #


def test_every_tool_has_a_spec_a_description_and_the_approval_rule():
    assert tuple(TOOL_SPECS) == TOOL_NAMES and len(TOOL_NAMES) == 9
    assert "python -m direct approve" in tools.APPROVAL_RULE
    for name, (read_only, description) in TOOL_SPECS.items():
        assert isinstance(read_only, bool) and len(description) > 20
    assert "approval_code" in TOOL_SPECS["record_outcome"][1] and "REQUIRES" in TOOL_SPECS["record_outcome"][1]
    assert "no code" in TOOL_SPECS["request_approval"][1]


@needs_sdk
def test_sdk_smoke_lists_tools_and_calls_two(db_path, tmp_db):
    seed(tmp_db, URL, score=0.8)
    seed(tmp_db, URL2, title="ML Engineer", score=0.6)
    srv = server.build_server(db_path, Clock())
    listed, results = asyncio.run(
        _via_sdk(srv, [("list_new_pass", {"limit": 5}), ("claim_role", {"url": URL, "agent_id": "sdk-smoke", "ttl_minutes": 15}),
                       ("record_outcome", {"url": URL, "status": "applied"})])
    )
    by_name = {t.name: t for t in listed.tools}
    assert set(by_name) == set(TOOL_NAMES)
    for name, tool in by_name.items():
        assert tools.APPROVAL_RULE in tool.description, name
    listing, claim, refused = (_decode(r) for r in results)
    assert listing["ok"] and [i["url"] for i in listing["data"]["items"]] == [URL, URL2]
    assert claim["ok"] and claim["data"]["claim"]["by"] == "sdk-smoke"
    # the approval gate holds through the SDK too: no code, no 'applied'
    assert not refused["ok"] and refused["error_code"] == "approval_required"
    # and the state really changed in the DB the SDK server was pointed at
    assert box(db_path).get_role(URL)["data"]["claim"]["by"] == "sdk-smoke"


@needs_sdk
def test_sdk_schemas_expose_the_documented_arguments(db_path):
    srv = server.build_server(db_path)
    listed, _ = asyncio.run(_via_sdk(srv, []))
    schemas = {t.name: getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) for t in listed.tools}
    assert {"url", "agent_id"} <= set(schemas["claim_role"]["properties"])
    assert schemas["claim_role"]["properties"]["ttl_minutes"]["default"] == tools.DEFAULT_CLAIM_TTL_MINUTES
    assert set(schemas["record_outcome"]["required"]) == {"url", "status"}
    assert not any("mint" in n or n == "approve" for n in schemas)


@needs_sdk
def test_sdk_server_never_raises_into_the_client_on_bad_input(db_path):
    srv = server.build_server(db_path)
    _, results = asyncio.run(_via_sdk(srv, [("get_role", {"url": "https://nope.test/x"}),
                                            ("claim_role", {"url": "https://nope.test/x", "agent_id": "bad agent"})]))
    missing, bad_agent = (_decode(r) for r in results)
    assert missing["error_code"] == "not_found" and bad_agent["error_code"] == "invalid_argument"


@needs_sdk
def test_cli_check_lists_tools(capsys):
    from direct.cli import main

    assert main(["mcp", "--check"]) == 0
    out = capsys.readouterr().out
    assert all(name in out for name in TOOL_NAMES)


def test_cli_check_reports_a_missing_sdk(monkeypatch, capsys):
    def boom():
        raise server.SdkMissing("the 'mcp' package is not installed (pip install mcp)")

    monkeypatch.setattr(server, "_server_class", boom)
    from direct.cli import main

    assert main(["mcp", "--check"]) == 2
    captured = capsys.readouterr()
    assert "pip install mcp" in captured.err and captured.out == ""
    assert main(["mcp"]) == 2  # starting also degrades politely
    assert "cannot start" in capsys.readouterr().err


# ---- README ------------------------------------------------------------------ #


def test_readme_documents_tools_ttl_approval_and_client_config():
    text = README.read_text("utf-8")
    for name in TOOL_NAMES:
        assert f"`{name}(" in text or f"`{name}`" in text, name
    assert "ttl_minutes=120" in text and "**120**" in text
    assert "python -m direct approve" in text and "**15 minutes**" in text and "approval_invalid" in text
    assert '"mcpServers"' in text and "<ABSOLUTE_PATH_TO_REPO>" in text and '"-m", "direct", "mcp"' in text
    assert "approve --list" in text
    # placeholders only: no personal paths, names or addresses
    assert "/home/" not in text and "@" not in text.replace("@ -", "")
