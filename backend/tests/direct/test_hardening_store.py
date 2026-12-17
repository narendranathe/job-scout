"""PRD #161 slice 3: store.delete_kv and the lease length stored with the claim.

Includes the migration test: a database built by #157's schema module (kept
verbatim as ``fixtures/hardening/schema_pr157.py.txt``) is upgraded without
losing data.
"""

import sqlite3
from pathlib import Path

from direct import schema, store

FIX = Path(__file__).parent / "fixtures" / "hardening"
T0 = "2026-12-16T12:00:00Z"
T1 = "2026-12-16T12:10:00Z"
T2 = "2026-12-16T14:30:00Z"


# ---------------------------------------------------------------- delete_kv ---

def test_delete_kv_removes_a_key_and_reports_it(tmp_db):
    store.set_kv(tmp_db, "scheduler.x", "1", T0)
    assert store.delete_kv(tmp_db, "scheduler.x") is True
    assert store.get_kv(tmp_db, "scheduler.x") is None
    assert store.delete_kv(tmp_db, "scheduler.x") is False  # idempotent, False when nothing was there


def test_delete_kv_touches_only_its_key(tmp_db):
    store.set_kv(tmp_db, "a", "1", T0)
    store.set_kv(tmp_db, "ab", "2", T0)
    store.delete_kv(tmp_db, "a")
    assert store.get_kv(tmp_db, "ab") == "2"


# -------------------------------------------------------- claim_ttl_minutes ---

def test_new_databases_have_the_additive_column(tmp_db):
    cols = {r["name"] for r in tmp_db.execute("PRAGMA table_info(roles)")}
    assert "claim_ttl_minutes" in cols
    assert tmp_db.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION == 2


def test_claim_records_the_lease_length_with_the_claim(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    assert store.get_role(tmp_db, role.url)["claim_ttl_minutes"] is None
    assert store.claim_role(tmp_db, role.url, "agent-a", T0, ttl_seconds=3600)
    row = store.get_role(tmp_db, role.url)
    assert row["claimed_by"] == "agent-a" and row["claim_ttl_minutes"] == 60


def test_default_ttl_and_rounding_up_to_whole_minutes(tmp_db, make_role):
    a, b = make_role(url="https://x.test/a"), make_role(url="https://x.test/b")
    store.upsert_role(tmp_db, a, T0)
    store.upsert_role(tmp_db, b, T0)
    store.claim_role(tmp_db, a.url, "ag", T0)  # default 900 s
    store.claim_role(tmp_db, b.url, "ag", T0, ttl_seconds=61)
    assert store.get_role(tmp_db, a.url)["claim_ttl_minutes"] == 15
    assert store.get_role(tmp_db, b.url)["claim_ttl_minutes"] == 2


def test_explicit_claim_ttl_minutes_wins_over_the_takeover_ttl(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    assert store.claim_role(tmp_db, role.url, "ag", T0, ttl_seconds=900, claim_ttl_minutes=120)
    assert store.get_role(tmp_db, role.url)["claim_ttl_minutes"] == 120


def test_a_takeover_replaces_the_lease_length(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    store.claim_role(tmp_db, role.url, "ag-1", T0, ttl_seconds=600, claim_ttl_minutes=10)
    # T2 is 2.5 hours later: the 10 minute lease is long expired
    assert store.claim_role(tmp_db, role.url, "ag-3", T2, ttl_seconds=600, claim_ttl_minutes=30)
    row = store.get_role(tmp_db, role.url)
    assert row["claimed_by"] == "ag-3" and row["claim_ttl_minutes"] == 30


def test_a_refused_claim_leaves_the_lease_untouched(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    store.claim_role(tmp_db, role.url, "ag-1", T0, ttl_seconds=7200, claim_ttl_minutes=120)
    assert not store.claim_role(tmp_db, role.url, "ag-2", T1, ttl_seconds=7200, claim_ttl_minutes=5)
    assert store.get_role(tmp_db, role.url)["claim_ttl_minutes"] == 120


def test_release_clears_the_lease_length(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    store.claim_role(tmp_db, role.url, "ag", T0, claim_ttl_minutes=45)
    assert store.release_role(tmp_db, role.url, agent="ag")
    row = store.get_role(tmp_db, role.url)
    assert row["claimed_by"] is None and row["claim_ttl_minutes"] is None


def test_set_claim_ttl_only_for_the_holder(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    store.claim_role(tmp_db, role.url, "ag", T0)
    assert store.set_claim_ttl(tmp_db, role.url, "other", 5) is False
    assert store.set_claim_ttl(tmp_db, role.url, "ag", 5) is True
    assert store.get_role(tmp_db, role.url)["claim_ttl_minutes"] == 5


# ---------------------------------------------------------------- migration ---

def _build_pr157_db(path: Path) -> None:
    """Create a database with the schema module exactly as #157 shipped it."""
    ns: dict = {"__name__": "schema_pr157"}
    exec(compile((FIX / "schema_pr157.py.txt").read_text("utf-8"), "schema_pr157.py", "exec"), ns)  # noqa: S102
    raw = sqlite3.connect(path)
    raw.row_factory = sqlite3.Row
    ns["ensure_schema"](raw)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "claim_ttl_minutes" not in {r[1] for r in raw.execute("PRAGMA table_info(roles)")}
    raw.execute(
        "INSERT INTO roles (url, company, title, location, ats, first_seen_at, last_seen_at, description, "
        "comp_min, comp_max, verdict, score, reasons, claimed_by, claimed_at, status, content_hash, "
        "external_id, missing_runs, comp_currency) VALUES "
        "('https://old.test/1','Fake Co','Fake Role','Nowhere','greenhouse','2026-01-01T00:00:00Z',"
        "'2026-12-01T00:00:00Z','desc',1,2,'PASS',0.8,'[{\"stage\":\"s\",\"rule\":\"r\",\"detail\":\"d\"}]',"
        "'agent-old','2026-12-01T00:00:00Z','claimed','h1','e1',1,'USD')"
    )
    raw.execute(
        "INSERT INTO roles (url, company, title, first_seen_at, last_seen_at) VALUES "
        "('https://old.test/2','Fake Co','Other Role','2026-02-01T00:00:00Z','2026-12-01T00:00:00Z')"
    )
    raw.execute("INSERT INTO runs (started_at, coverage, pass_count, cut_counts) VALUES "
                "('2026-12-01T00:00:00Z','{\"targets\":[]}',1,'{\"a.b\":2}')")
    raw.execute("INSERT INTO kv (key, value, updated_at) VALUES ('claim_lease:abc','7200','2026-12-01T00:00:00Z')")
    raw.execute("INSERT INTO kv (key, value, updated_at) VALUES ('scheduler.last_digest_at','x','2026-12-01T00:00:00Z')")
    raw.commit()
    raw.close()


def test_upgrade_from_the_157_schema_keeps_every_row_and_value(tmp_path):
    path = tmp_path / "old.db"
    _build_pr157_db(path)
    before = sqlite3.connect(path)
    before.row_factory = sqlite3.Row
    old_roles = [dict(r) for r in before.execute("SELECT * FROM roles ORDER BY url")]
    old_runs = [dict(r) for r in before.execute("SELECT * FROM runs")]
    old_kv = [dict(r) for r in before.execute("SELECT * FROM kv ORDER BY key")]
    before.close()

    conn = store.open_db(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    new_roles = [dict(r) for r in conn.execute("SELECT * FROM roles ORDER BY url")]
    assert len(new_roles) == len(old_roles) == 2
    for old, new in zip(old_roles, new_roles):
        assert new.pop("claim_ttl_minutes") is None  # unknown for pre-existing claims
        assert new == old  # nothing else changed
    assert [dict(r) for r in conn.execute("SELECT * FROM runs")] == old_runs
    assert [dict(r) for r in conn.execute("SELECT * FROM kv ORDER BY key")] == old_kv
    # the trigger and indexes survived and the old data is usable through the API
    assert store.get_role(conn, "https://old.test/1")["reasons"][0]["rule"] == "r"
    try:
        conn.execute("UPDATE roles SET first_seen_at = '2030-01-01T00:00:00Z' WHERE url = 'https://old.test/1'")
        raise AssertionError("first_seen_at must stay immutable")
    except sqlite3.IntegrityError:
        pass
    # upgrading twice is a no-op
    schema.ensure_schema(conn)
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 2
    conn.close()


def test_upgraded_database_supports_new_claim_semantics(tmp_path):
    path = tmp_path / "old.db"
    _build_pr157_db(path)
    conn = store.open_db(path)
    assert store.claim_role(conn, "https://old.test/2", "agent-new", T0, claim_ttl_minutes=20)
    assert store.get_role(conn, "https://old.test/2")["claim_ttl_minutes"] == 20
    assert store.get_role(conn, "https://old.test/1")["claimed_by"] == "agent-old"
    conn.close()


# ------------------------------------------------------- MCP tools use it ---

def test_mcp_claim_keeps_the_holders_lease_with_the_claim_not_in_kv(tmp_db, make_role):
    from direct.mcp_server import approval, tools

    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    out = tools.claim_role(tmp_db, role.url, "agent-a", 30, now=T0)
    assert out["ok"] and out["data"]["claim"]["expires_at"] == "2026-12-16T12:30:00Z"
    assert store.get_role(tmp_db, role.url)["claim_ttl_minutes"] == 30
    assert store.get_kv(tmp_db, approval.lease_key(role.url)) is None
    # a contender asking for a 1 minute ttl cannot steal the 30 minute lease
    late = tools.claim_role(tmp_db, role.url, "agent-b", 1, now="2026-12-16T12:20:00Z")
    assert not late["ok"] and late["error_code"] == "already_claimed"
    # a holder's renewal can change the length
    assert tools.claim_role(tmp_db, role.url, "agent-a", 90, now="2026-12-16T12:05:00Z")["ok"]
    assert store.get_role(tmp_db, role.url)["claim_ttl_minutes"] == 90


def test_mcp_honours_a_legacy_kv_lease_from_before_the_column(tmp_db, make_role):
    from direct.mcp_server import approval, tools

    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    store.claim_role(tmp_db, role.url, "agent-old", T0)  # a claim written without the tools
    tmp_db.execute("UPDATE roles SET claim_ttl_minutes = NULL WHERE url = ?", (role.url,))
    store.set_kv(tmp_db, approval.lease_key(role.url), str(3 * 3600), T0)
    got = tools.get_role(tmp_db, role.url, now="2026-12-16T14:00:00Z")
    assert got["data"]["claim"]["active"] is True  # 3 h legacy lease still running after 2 h
    assert got["data"]["claim"]["expires_at"] == "2026-12-16T15:00:00Z"


def test_mcp_release_clears_the_lease(tmp_db, make_role):
    from direct.mcp_server import tools

    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    tools.claim_role(tmp_db, role.url, "agent-a", 30, now=T0)
    assert tools.release_role(tmp_db, role.url, "agent-a", now=T1)["ok"]
    assert store.get_role(tmp_db, role.url)["claim_ttl_minutes"] is None
