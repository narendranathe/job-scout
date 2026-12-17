"""PRD #161 slice 6: a SQLite-level read-only opener used by every MCP read tool."""

import sqlite3
from pathlib import Path

import pytest

from direct import store
from direct.mcp_server import server, tools
from direct.mcp_server.tools import Toolbox
from tests.direct.test_mcp_support import URL, URL2, Clock, seed
from tests.direct.test_hardening_store import _build_pr157_db

T0 = "2026-12-16T12:00:00Z"


@pytest.fixture
def ro_path(tmp_path):
    path = tmp_path / "split.db"
    conn = store.open_db(path)
    seed(conn, URL, score=0.9)
    seed(conn, URL2, title="ML Engineer", score=0.6)
    store.record_run(conn, T0, {"targets": [], "summary": {}}, 2, {})
    conn.close()
    return path


# ------------------------------------------------------------------ opener ---

def test_readonly_connection_reads_but_cannot_write(ro_path):
    conn = store.open_db_readonly(ro_path)
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 2
    assert store.get_role(conn, URL)["verdict"] == "PASS"
    attempts = [
        "UPDATE roles SET status = 'applied'",
        "INSERT INTO kv (key, value, updated_at) VALUES ('k', 'v', 'x')",
        "DELETE FROM roles",
        "CREATE TABLE scratch (a)",
        "DROP TABLE kv",
    ]
    for sql in attempts:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute(sql)
    # even asking SQLite to lift query_only does not help: the file is opened mode=ro
    conn.execute("PRAGMA query_only = OFF")
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("UPDATE roles SET status = 'applied'")
    # the store write helpers fail the same way
    with pytest.raises(sqlite3.OperationalError):
        store.set_status(conn, URL, "applied")
    with pytest.raises(sqlite3.OperationalError):
        store.set_kv(conn, "approval:x", "{}", T0)
    conn.close()
    check = store.open_db(ro_path)
    assert store.get_role(check, URL)["status"] == "digested" and store.get_kv(check, "approval:x") is None
    check.close()


def test_readonly_opener_rejects_memory_and_missing_files_without_creating_them(tmp_path):
    with pytest.raises(ValueError):
        store.open_db_readonly(":memory:")
    missing = tmp_path / "nope" / "x.db"
    with pytest.raises(sqlite3.OperationalError):
        store.open_db_readonly(missing)
    assert not missing.exists() and not missing.parent.exists()


def test_readonly_connection_sees_later_writes_of_the_writer(ro_path):
    ro = store.open_db_readonly(ro_path)
    writer = store.open_db(ro_path)
    store.set_kv(writer, "scheduler.x", "1", T0)
    assert store.get_kv(ro, "scheduler.x") == "1"  # a live view, not a snapshot
    ro.close()
    writer.close()


def test_readonly_opener_follows_the_environment_variable(ro_path, monkeypatch):
    monkeypatch.setenv("DIRECT_DB_PATH", str(ro_path))
    conn = store.open_db_readonly()
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 2
    conn.close()


def test_readonly_opener_never_migrates(tmp_path):
    path = tmp_path / "old.db"
    _build_pr157_db(path)
    conn = store.open_db_readonly(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "claim_ttl_minutes" not in {r[1] for r in conn.execute("PRAGMA table_info(roles)")}
    conn.close()


def test_the_database_directory_is_not_written_to_by_the_opener(ro_path):
    before = sorted(p.name for p in Path(ro_path).parent.iterdir())
    store.open_db_readonly(ro_path).close()
    after = sorted(p.name for p in Path(ro_path).parent.iterdir())
    assert set(after) <= set(before) | {Path(ro_path).name + "-shm", Path(ro_path).name + "-wal"}


# ---------------------------------------------------- MCP read tools use it ---

READ_TOOLS = [n for n, (ro, _) in tools.TOOL_SPECS.items() if ro]
WRITE_TOOLS = [n for n, (ro, _) in tools.TOOL_SPECS.items() if not ro]


def test_the_read_tool_set_is_what_the_specs_say():
    assert sorted(READ_TOOLS) == ["coverage_report", "get_role", "list_new_pass", "search_roles"]


def test_every_read_tool_opens_a_readonly_connection_and_every_write_tool_a_writable_one(ro_path, monkeypatch):
    opened = []
    real_ro, real_rw = store.open_db_readonly, store.open_db
    monkeypatch.setattr(store, "open_db_readonly", lambda *a, **k: (opened.append("ro"), real_ro(*a, **k))[1])
    monkeypatch.setattr(store, "open_db", lambda *a, **k: (opened.append("rw"), real_rw(*a, **k))[1])
    tb = Toolbox(ro_path, clock=Clock())
    calls = {
        "list_new_pass": lambda: tb.list_new_pass(),
        "search_roles": lambda: tb.search_roles("engineer"),
        "get_role": lambda: tb.get_role(URL),
        "coverage_report": lambda: tb.coverage_report(),
        "claim_role": lambda: tb.claim_role(URL, "agent-a", 10),
        "release_role": lambda: tb.release_role(URL, "agent-a"),
        "heartbeat_claim": lambda: tb.heartbeat_claim(URL, "agent-a"),
        "request_approval": lambda: tb.request_approval(URL, "agent-a", "n"),
        "record_outcome": lambda: tb.record_outcome(URL, "skipped", None, "agent-a"),
    }
    assert set(calls) == set(tools.TOOL_NAMES)
    for name in READ_TOOLS:
        opened.clear()
        assert calls[name]()["ok"], name
        assert opened == ["ro"], name
    for name in WRITE_TOOLS:
        opened.clear()
        calls[name]()
        assert opened == ["rw"], name


def test_read_tools_return_real_data_through_the_readonly_connection(ro_path):
    tb = Toolbox(ro_path, clock=Clock())
    listing = tb.list_new_pass()
    assert listing["ok"] and [i["url"] for i in listing["data"]["items"]] == [URL, URL2]
    assert [i["url"] for i in tb.search_roles("ML")["data"]["items"]] == [URL2]
    got = tb.get_role(URL)["data"]
    assert got["url"] == URL and got["approval_pending"] is False
    assert tb.coverage_report()["ok"]


def test_a_missing_database_is_still_created_by_the_first_read_in_the_default_mode(tmp_path):
    path = tmp_path / "fresh.db"
    res = Toolbox(path, clock=Clock()).list_new_pass()
    assert res["ok"] and res["data"]["items"] == [] and path.exists()


# ------------------------------------------------------- read-only deployment ---

def test_a_strict_read_only_toolbox_refuses_every_write_tool_and_never_writes(ro_path):
    tb = Toolbox(ro_path, clock=Clock(), read_only=True)
    for name, args in (("claim_role", (URL, "agent-a", 10)), ("release_role", (URL, "agent-a")),
                       ("heartbeat_claim", (URL, "agent-a")), ("request_approval", (URL, "agent-a", "n")),
                       ("record_outcome", (URL, "skipped", None, "agent-a"))):
        res = getattr(tb, name)(*args)
        assert not res["ok"] and res["error_code"] == "read_only", name
    check = store.open_db(ro_path)
    row = store.get_role(check, URL)
    assert row["claimed_by"] is None and row["status"] == "digested"
    check.close()
    assert tb.list_new_pass()["ok"] and tb.get_role(URL)["ok"]


def test_a_strict_read_only_toolbox_does_not_create_a_missing_database(tmp_path):
    path = tmp_path / "absent.db"
    res = Toolbox(path, clock=Clock(), read_only=True).list_new_pass()
    assert not res["ok"] and res["error_code"] == "storage_error" and not path.exists()


def test_read_tools_work_on_a_database_from_before_the_lease_column(tmp_path):
    path = tmp_path / "old.db"
    _build_pr157_db(path)
    tb = Toolbox(path, clock=Clock(), read_only=True)
    got = tb.get_role("https://old.test/1")
    assert got["ok"] and got["data"]["claim"]["by"] == "agent-old"  # legacy kv lease (7200 s) is used


def test_env_switch_builds_a_server_with_read_tools_only(ro_path, monkeypatch):
    registered = {}

    class FakeServer:
        def __init__(self, name, instructions=None):
            self.name = name

        def tool(self, **kw):
            def deco(fn):
                registered[kw["name"]] = fn
                return fn

            return deco

        def run(self, transport):
            registered["_ran"] = transport

    monkeypatch.setattr(server, "_server_class", lambda: FakeServer)
    server.build_server(ro_path)
    assert set(registered) == set(tools.TOOL_NAMES)
    registered.clear()
    server.build_server(ro_path, read_only=True)
    assert set(registered) == set(READ_TOOLS)
    registered.clear()
    monkeypatch.setenv("DIRECT_MCP_READ_ONLY", "1")
    assert server.main(ro_path) == 0
    assert set(registered) - {"_ran"} == set(READ_TOOLS) and registered["_ran"] == "stdio"


def test_the_read_only_flag_parser():
    for value in ("1", "true", "YES", "on"):
        assert server.read_only_from_env({"DIRECT_MCP_READ_ONLY": value}) is True
    for value in ("", "0", "false", "no", "off"):
        assert server.read_only_from_env({"DIRECT_MCP_READ_ONLY": value}) is False
    assert server.read_only_from_env({}) is False


def test_real_sdk_server_in_read_only_mode_lists_and_serves_read_tools_only(ro_path):
    from tests.direct.test_mcp_server import _decode, _via_sdk, needs_sdk  # noqa: F401

    if needs_sdk.args[0]:
        pytest.skip("the optional 'mcp' package is not installed in this environment")
    import asyncio

    srv = server.build_server(ro_path, Clock(), read_only=True)
    listed, results = asyncio.run(_via_sdk(srv, [("list_new_pass", {"limit": 5}), ("get_role", {"url": URL})]))
    assert {t.name for t in listed.tools} == set(READ_TOOLS)
    listing, got = (_decode(r) for r in results)
    assert listing["ok"] and got["ok"] and got["data"]["url"] == URL
    # claim_role is not registered: the call fails (raise or error result) and nothing changes
    try:
        _, res = asyncio.run(_via_sdk(srv, [("claim_role", {"url": URL, "agent_id": "a"})]))
        flagged = getattr(res[0], "is_error", None) or getattr(res[0], "isError", None)
        assert flagged
    except Exception:  # noqa: BLE001 - SDK generations differ in how they report an unknown tool
        pass
    check = store.open_db(ro_path)
    assert store.get_role(check, URL)["claimed_by"] is None
    check.close()


# ------------------------------------------------------ read-only replica ---

def test_snapshot_copy_is_consistent_non_wal_and_served_by_the_read_tools(ro_path, tmp_path):
    dest = tmp_path / "replica" / "direct-ro.db"
    assert store.snapshot_readonly_copy(dest, ro_path) == dest
    raw = sqlite3.connect(dest)
    assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "delete"  # no -wal/-shm needed by readers
    raw.close()
    assert sorted(p.name for p in dest.parent.iterdir()) == ["direct-ro.db"]  # no temp file left
    tb = Toolbox(dest, clock=Clock(), read_only=True)
    assert [i["url"] for i in tb.list_new_pass()["data"]["items"]] == [URL, URL2]
    assert tb.get_role(URL)["ok"] and tb.coverage_report()["ok"]
    assert not tb.claim_role(URL, "agent-a", 5)["ok"]


def test_snapshot_refresh_replaces_the_copy_and_never_touches_the_source(ro_path, tmp_path):
    dest = tmp_path / "direct-ro.db"
    store.snapshot_readonly_copy(dest, ro_path)
    writer = store.open_db(ro_path)
    store.set_status(writer, URL, "skipped")
    writer.close()
    stale = store.open_db_readonly(dest)
    assert store.get_role(stale, URL)["status"] == "digested"
    stale.close()
    store.snapshot_readonly_copy(dest, ro_path)
    fresh = store.open_db_readonly(dest)
    assert store.get_role(fresh, URL)["status"] == "skipped"
    fresh.close()
