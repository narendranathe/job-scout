"""Stream 04: the human approval gate.  Codes are minted only by the human CLI."""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from direct import store
from direct.commands import approve as approve_cmd
from direct.mcp_server import approval, server, tools
from direct.mcp_server.tools import TOOL_NAMES

from .test_mcp_support import URL, URL2, Clock, box, mint, seed

BACKEND = Path(__file__).resolve().parents[2]
CODE_RE = re.compile(r"^[0-9A-Z]{5}-[0-9A-Z]{5}$")


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def tb(db_path, tmp_db, clock):
    seed(tmp_db, URL)
    seed(tmp_db, URL2, title="ML Engineer")
    return box(db_path, clock)


def awaiting(tb, url=URL, agent="agent-a"):
    assert tb.claim_role(url, agent)["ok"]
    assert tb.request_approval(url, agent, "ready")["ok"]


def test_applied_is_impossible_without_a_code(tb, tmp_db):
    awaiting(tb)
    for code in (None, ""):
        res = tb.record_outcome(URL, "applied", code)
        assert not res["ok"] and res["error_code"] == "approval_required"
    for code in ("   ", 0):  # present but not a code
        res = tb.record_outcome(URL, "applied", code)
        assert not res["ok"] and res["error_code"] == "approval_invalid"
    res = tb.record_outcome(URL, "applied")
    assert res["error_code"] == "approval_required"
    assert store.get_role(tmp_db, URL)["status"] == "awaiting_approval"


def test_valid_code_records_applied_once(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    assert CODE_RE.match(code)
    res = tb.record_outcome(URL, "applied", code, "agent-a")
    assert res["ok"] and res["data"]["status"] == "applied"
    row = store.get_role(tmp_db, URL)
    assert row["status"] == "applied" and row["claimed_by"] is None
    # reuse: the role is final, and the code is consumed either way
    again = tb.record_outcome(URL, "applied", code, "agent-a")
    assert not again["ok"] and again["error_code"] == "role_finished"
    assert tb.claim_role(URL, "agent-b")["error_code"] == "role_finished"


def test_code_is_accepted_in_any_reasonable_spelling(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    assert tb.record_outcome(URL, "applied", code.replace("-", "").lower())["ok"]


def test_wrong_code_rejected_and_state_unchanged(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    wrong = "AAAAA-AAAAA" if code != "AAAAA-AAAAA" else "BBBBB-BBBBB"
    for bad in (wrong, "short", "x" * 500, "!!!!!-!!!!!"):  # 4 failures: below the lockout limit
        res = tb.record_outcome(URL, "applied", bad)
        assert not res["ok"] and res["error_code"] == "approval_invalid"
    assert store.get_role(tmp_db, URL)["status"] == "awaiting_approval"
    # fewer than the lockout limit: the right code still works
    assert tb.record_outcome(URL, "applied", code)["ok"]


def test_expired_code_rejected(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    clock.advance(minutes=15, seconds=1)
    res = tb.record_outcome(URL, "applied", code)
    assert not res["ok"] and res["error_code"] == "approval_invalid"
    assert store.get_role(tmp_db, URL)["status"] == "awaiting_approval"


def test_code_valid_until_fifteen_minutes(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    assert approval.APPROVAL_TTL_SECONDS == 900
    clock.advance(minutes=14, seconds=59)
    tb.heartbeat_claim(URL, "agent-a")
    assert tb.record_outcome(URL, "applied", code)["ok"]


def test_code_for_another_url_rejected(tb, tmp_db, clock):
    awaiting(tb, URL)
    awaiting(tb, URL2, "agent-b")
    code_two = mint(tmp_db, URL2, clock)
    res = tb.record_outcome(URL, "applied", code_two)
    assert not res["ok"] and res["error_code"] == "approval_invalid"
    assert store.get_role(tmp_db, URL)["status"] == "awaiting_approval"
    # and it still works for the url it was minted for (one wrong attempt elsewhere did not burn it)
    assert tb.record_outcome(URL2, "applied", code_two)["ok"]


def test_a_consumed_code_cannot_apply_another_role(tb, tmp_db, clock):
    awaiting(tb, URL)
    awaiting(tb, URL2, "agent-b")
    code = mint(tmp_db, URL, clock)
    assert tb.record_outcome(URL, "applied", code)["ok"]
    res = tb.record_outcome(URL2, "applied", code)
    assert not res["ok"] and res["error_code"] == "approval_invalid"
    assert store.get_role(tmp_db, URL2)["status"] == "awaiting_approval"


def test_verify_and_consume_is_single_use(tmp_db, clock):
    seed(tmp_db, URL)
    code = mint(tmp_db, URL, clock)
    with store.transaction(tmp_db):
        assert approval.verify_and_consume(tmp_db, URL, code, clock()) == ""
    with store.transaction(tmp_db):
        assert approval.verify_and_consume(tmp_db, URL, code, clock()) == "used"
    code2 = mint(tmp_db, URL, clock)  # a fresh mint works again
    with store.transaction(tmp_db):
        assert approval.verify_and_consume(tmp_db, URL, code2, clock()) == ""


def test_reasons_are_distinguished_internally(tmp_db, clock):
    seed(tmp_db, URL)
    with store.transaction(tmp_db):
        assert approval.verify_and_consume(tmp_db, URL, "AAAAA-AAAAA", clock()) == "no_code"
    code = mint(tmp_db, URL, clock)
    with store.transaction(tmp_db):
        assert approval.verify_and_consume(tmp_db, URL, "nope", clock()) == "bad_format"
        assert approval.verify_and_consume(tmp_db, URL, "AAAAA-AAAAA", clock()) == "mismatch"
    clock.advance(minutes=16)
    with store.transaction(tmp_db):
        assert approval.verify_and_consume(tmp_db, URL, code, clock()) == "expired"


def test_lockout_after_repeated_failures_until_a_human_mints_again(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    for _ in range(approval.MAX_FAILED_ATTEMPTS):
        assert tb.record_outcome(URL, "applied", "AAAAA-AAAAA")["error_code"] == "approval_invalid"
    locked = tb.record_outcome(URL, "applied", code)  # even the right code is refused now
    assert not locked["ok"] and locked["error_code"] == "approval_locked"
    assert store.get_role(tmp_db, URL)["status"] == "awaiting_approval"
    fresh = mint(tmp_db, URL, clock)  # the human re-mints: lock cleared
    assert tb.record_outcome(URL, "applied", fresh)["ok"]


def test_only_a_hash_is_stored(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    dump = json.dumps([tuple(r) for r in tmp_db.execute("SELECT key, value FROM kv")])
    assert code not in dump and code.replace("-", "") not in dump
    rec = json.loads(approval.kv_get(tmp_db, approval.record_key(URL)))
    assert set(rec) == {"salt", "hash", "minted_at", "expires_at", "used"}
    assert len(rec["hash"]) == 64 and rec["hash"] != code
    assert URL not in approval.record_key(URL)  # bound to the url by digest, not stored in clear
    # same code, different mint: different salt/hash
    other = mint(tmp_db, URL2, clock)
    rec2 = json.loads(approval.kv_get(tmp_db, approval.record_key(URL2)))
    assert rec2["salt"] != rec["salt"] and other != code


def test_no_tool_reveals_a_code(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    plain = code.replace("-", "")
    outputs = [
        tb.list_new_pass(), tb.list_new_pass(include_claimed=False), tb.search_roles("engineer"),
        tb.search_roles(verdict="PASS", limit=100), tb.get_role(URL), tb.claim_role(URL, "agent-a"),
        tb.claim_role(URL, "agent-b"), tb.heartbeat_claim(URL, "agent-a"), tb.request_approval(URL, "agent-a", "again"),
        tb.coverage_report(), tb.release_role(URL, "agent-b"), tb.record_outcome(URL, "applied", "AAAAA-AAAAA"),
        tb.record_outcome(URL, "applied", None), tb.record_outcome(URL, "skipped", None, "agent-b"),
        tb.get_role(URL2), tb.claim_role("https://nope.test/x", "agent-a"),
    ]
    blob = json.dumps(outputs)
    assert code not in blob and plain not in blob
    assert tb.get_role(URL)["data"]["approval_pending"] is True  # existence only
    assert "hash" not in blob and "salt" not in blob


def test_no_agent_surface_can_mint_a_code():
    """Static guard: the agent-facing package has no mint function and does not import the CLI."""
    pkg = Path(tools.__file__).parent
    for path in sorted(pkg.glob("*.py")):
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert "mint" not in node.name.lower(), f"{path.name}:{node.name}"
            if isinstance(node, ast.ImportFrom):
                assert "commands" not in (node.module or ""), f"{path.name} imports {node.module}"
                assert all("approve" not in a.name and "mint" not in a.name for a in node.names)
            if isinstance(node, ast.Import):
                assert all("commands" not in a.name for a in node.names)
            if isinstance(node, ast.Attribute):
                assert "mint" not in node.attr.lower(), f"{path.name}.{node.attr}"
            if isinstance(node, ast.Name):
                assert "mint" not in node.id.lower(), f"{path.name}.{node.id}"
    assert not any("mint" in n or "approve" in n and n != "request_approval" for n in dir(approval))
    for name in TOOL_NAMES:
        assert "mint" not in name and name not in ("approve", "grant_approval", "create_code")
    public = [n for n in dir(tools.Toolbox) if not n.startswith("_")]
    assert sorted(public) == sorted(TOOL_NAMES)


def test_only_applied_and_skipped_can_be_recorded(tb):
    awaiting(tb)
    for status in ("closed", "claimed", "awaiting_approval", "new", "digested", "APPLIED", None, 5):
        res = tb.record_outcome(URL, status, "AAAAA-AAAAA", "agent-a")
        assert not res["ok"] and res["error_code"] == "invalid_argument", status
    assert tb.record_outcome("https://nope.test/x", "applied", "AAAAA-AAAAA")["error_code"] == "not_found"


def test_skipped_needs_the_claim_holder_not_a_code(tb, tmp_db):
    awaiting(tb)
    assert tb.record_outcome(URL, "skipped")["error_code"] == "not_owner"
    assert tb.record_outcome(URL, "skipped", None, "agent-b")["error_code"] == "not_owner"
    res = tb.record_outcome(URL, "skipped", None, "agent-a")
    assert res["ok"]
    row = store.get_role(tmp_db, URL)
    assert row["status"] == "skipped" and row["claimed_by"] is None
    assert tb.claim_role(URL, "agent-a")["error_code"] == "role_finished"


def test_applied_by_a_non_holder_agent_is_rejected(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    res = tb.record_outcome(URL, "applied", code, "agent-b")
    assert not res["ok"] and res["error_code"] == "not_owner"
    assert tb.record_outcome(URL, "applied", code, "agent-a")["ok"]  # code was not consumed by the refusal


def test_releasing_revokes_the_outstanding_code(tb, tmp_db, clock):
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    assert tb.release_role(URL, "agent-a")["ok"]
    assert tb.record_outcome(URL, "applied", code)["error_code"] == "approval_invalid"
    assert approval.kv_get(tmp_db, approval.record_key(URL)) is None


def test_a_stale_code_does_not_apply_after_the_role_was_reclaimed_for_other_reasons(tb, tmp_db, clock):
    """Lease lapses, another agent takes over: the human's code still names the url, status stays consistent."""
    awaiting(tb)
    code = mint(tmp_db, URL, clock)
    clock.advance(minutes=121)
    assert tb.claim_role(URL, "agent-b")["ok"]  # takeover after the lease lapsed
    res = tb.record_outcome(URL, "applied", code, "agent-a")  # the old agent no longer holds it
    assert res["error_code"] == "not_owner"


# ---- the human CLI ---------------------------------------------------------- #


def run_approve(conn, url, answer="APPROVE", interactive=True, force=False, now="2026-12-16T12:00:00Z"):
    lines, prompts = [], []

    def read_line(prompt):
        prompts.append(prompt)
        return answer

    rc = approve_cmd.approve_role(conn, url, now=now, interactive=interactive, read_line=read_line,
                                  write=lines.append, force=force)
    return rc, "\n".join(lines), prompts


def test_cli_mints_after_confirmation(tb, tmp_db):
    awaiting(tb)
    rc, out, prompts = run_approve(tmp_db, URL)
    assert rc == 0 and len(prompts) == 1
    code = re.search(r"code: ([0-9A-Z]{5}-[0-9A-Z]{5})", out).group(1)
    assert "15 minutes" in out and "You submit it" in out
    assert tb.record_outcome(URL, "applied", code, "agent-a")["ok"]


@pytest.mark.parametrize("answer", ["", "yes", "approve", "no", None])
def test_cli_requires_the_exact_confirmation(tb, tmp_db, answer):
    awaiting(tb)
    rc, out, _ = run_approve(tmp_db, URL, answer=answer)
    assert rc == 1 and "nothing was minted" in out
    assert approval.kv_get(tmp_db, approval.record_key(URL)) is None


def test_cli_refuses_without_an_interactive_terminal(tb, tmp_db):
    awaiting(tb)
    rc, out, prompts = run_approve(tmp_db, URL, interactive=False)
    assert rc == 2 and not prompts and "interactive terminal" in out
    assert approval.kv_get(tmp_db, approval.record_key(URL)) is None


def test_cli_state_checks(tb, tmp_db):
    assert run_approve(tmp_db, "https://nope.test/x")[0] == 1
    rc, out, _ = run_approve(tmp_db, URL)  # status 'digested': no agent asked
    assert rc == 1 and "--force" in out
    assert run_approve(tmp_db, URL, force=True)[0] == 0
    store.set_status(tmp_db, URL2, "applied")
    assert run_approve(tmp_db, URL2, force=True)[0] == 1


def test_cli_strips_terminal_escapes_from_agent_text(tb, tmp_db):
    tb.claim_role(URL, "agent-a")
    tb.request_approval(URL, "agent-a", "\x1b[2J\x1b]0;pwned\x07 hello")
    _, out, _ = run_approve(tmp_db, URL, answer="no")
    assert "\x1b" not in out and "\x07" not in out and "hello" in out


def test_cli_list(tb, tmp_db, capsys):
    awaiting(tb)
    tb.claim_role(URL2, "agent-b")  # claimed but not awaiting
    rows = approve_cmd.awaiting_roles(tmp_db)
    assert [r["url"] for r in rows] == [URL]
    assert rows[0]["agent"] == "agent-a" and rows[0]["note"] == "ready" and rows[0]["code_active"] is False
    from direct.cli import main

    db = tmp_db.execute("PRAGMA database_list").fetchone()["file"]
    assert main(["approve", "--list", "--db", db]) == 0
    assert URL in capsys.readouterr().out
    assert main(["approve", "--list", "--json", "--db", db]) == 0
    assert json.loads(capsys.readouterr().out)[0]["url"] == URL
    assert main(["approve", "--db", db]) == 2  # neither url nor --list


def test_cli_subprocess_without_a_tty_mints_nothing(tb, tmp_db, db_path, tmp_path):
    """What an agent running the command in a subprocess would get."""
    awaiting(tb)
    env = {"PATH": "/usr/bin:/bin", "DIRECT_DB_PATH": db_path, "DIRECT_CACHE_DIR": str(tmp_path / "c")}
    proc = subprocess.run([sys.executable, "-m", "direct", "approve", URL], cwd=BACKEND, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2 and "interactive terminal" in proc.stdout
    assert approval.kv_get(tmp_db, approval.record_key(URL)) is None


def test_mint_replaces_the_previous_code(tb, tmp_db, clock):
    awaiting(tb)
    old = mint(tmp_db, URL, clock)
    new = mint(tmp_db, URL, clock)
    assert tb.record_outcome(URL, "applied", old)["error_code"] == "approval_invalid"
    assert tb.record_outcome(URL, "applied", new)["ok"]
