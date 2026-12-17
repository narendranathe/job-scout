import sqlite3
import threading

import pytest

from direct import schema, store
from direct.models import NormalizedRole, compute_content_hash, iso_utc

T0 = "2026-12-16T08:00:00Z"
T1 = "2026-12-16T12:00:00Z"
T2 = "2026-12-17T12:00:00Z"


def test_roles_columns_match_prd_then_additive(tmp_db):
    cols = [r["name"] for r in tmp_db.execute("PRAGMA table_info(roles)")]
    prd = [
        "url", "company", "title", "location", "ats", "posted_at", "first_seen_at",
        "last_seen_at", "closed_at", "description", "comp_min", "comp_max", "verdict",
        "score", "reasons", "embedding", "claimed_by", "status",
    ]
    assert cols[: len(prd)] == prd
    assert set(cols[len(prd):]) == {"content_hash", "claimed_at", "external_id", "embedding_model", "missing_runs",
                                "comp_currency", "claim_ttl_minutes"}
    pk = [r["name"] for r in tmp_db.execute("PRAGMA table_info(roles)") if r["pk"]]
    assert pk == ["url"]


def test_runs_columns_match_prd_then_additive(tmp_db):
    cols = [r["name"] for r in tmp_db.execute("PRAGMA table_info(runs)")]
    assert cols[:5] == ["id", "started_at", "coverage", "pass_count", "cut_counts"]
    assert set(cols[5:]) == {"finished_at", "mode"}


def test_wal_mode_and_idempotent_schema(tmp_db):
    assert tmp_db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    schema.ensure_schema(tmp_db)
    schema.ensure_schema(tmp_db)


def test_ensure_schema_adds_missing_additive_columns(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE roles (url TEXT PRIMARY KEY, company TEXT NOT NULL, title TEXT NOT NULL, "
                "location TEXT, ats TEXT, posted_at TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, "
                "closed_at TEXT, description TEXT, comp_min INTEGER, comp_max INTEGER, verdict TEXT DEFAULT 'UNSCORED', "
                "score REAL, reasons TEXT DEFAULT '[]', embedding BLOB, claimed_by TEXT, status TEXT DEFAULT 'new')")
    raw.commit()
    raw.close()
    conn = store.open_db(path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(roles)")}
    assert {"content_hash", "claimed_at", "external_id", "embedding_model", "missing_runs"} <= cols


def test_insert_sets_first_seen_once_and_upsert_is_idempotent(tmp_db, make_role):
    role = make_role()
    assert store.upsert_role(tmp_db, role, T0) == "inserted"
    assert store.upsert_role(tmp_db, role, T1) == "updated"
    assert store.upsert_role(tmp_db, role, T2) == "updated"
    row = store.get_role(tmp_db, role.url)
    assert row["first_seen_at"] == T0
    assert row["last_seen_at"] == T2
    assert tmp_db.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 1
    assert row["verdict"] == "UNSCORED" and row["status"] == "new"


def test_first_seen_at_immutable_via_raw_update(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    with pytest.raises(sqlite3.DatabaseError, match="first_seen_at is immutable"):
        tmp_db.execute("UPDATE roles SET first_seen_at = ? WHERE url = ?", (T2, role.url))
    with pytest.raises(sqlite3.DatabaseError):
        tmp_db.execute("UPDATE roles SET first_seen_at = NULL WHERE url = ?", (role.url,))
    assert store.get_role(tmp_db, role.url)["first_seen_at"] == T0
    # assigning the identical value is harmless
    tmp_db.execute("UPDATE roles SET first_seen_at = first_seen_at WHERE url = ?", (role.url,))


def test_upsert_never_writes_first_seen_even_if_role_dict_tries(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    data = role.to_dict()
    data["first_seen_at"] = T2
    store.upsert_role(tmp_db, data, T1)
    assert store.get_role(tmp_db, role.url)["first_seen_at"] == T0


def test_upsert_preserves_scoring_state_unless_explicit(tmp_db, make_role):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    store.set_verdict(tmp_db, role.url, "PASS", 0.9, [{"stage": "x", "rule": "y"}], status="digested")
    store.upsert_role(tmp_db, role, T1)
    row = store.get_role(tmp_db, role.url)
    assert (row["verdict"], row["score"], row["status"]) == ("PASS", 0.9, "digested")
    assert row["reasons"] == [{"stage": "x", "rule": "y"}]
    store.upsert_role(tmp_db, role, T2, verdict="LOW", score=0.1)
    row = store.get_role(tmp_db, role.url)
    assert (row["verdict"], row["score"], row["status"]) == ("LOW", 0.1, "digested")


def test_upsert_keeps_description_when_list_endpoint_omits_it(tmp_db, make_role):
    role = make_role(description="Full detail text")
    store.upsert_role(tmp_db, role, T0, )
    old_hash = store.get_role(tmp_db, role.url)["content_hash"]
    thin = NormalizedRole(url=role.url, company=role.company, title=role.title, location=role.location)
    store.upsert_role(tmp_db, thin, T1)
    row = store.get_role(tmp_db, role.url)
    assert row["description"] == "Full detail text" and row["content_hash"] == old_hash


def test_upsert_validates_vocabulary(tmp_db, make_role):
    with pytest.raises(ValueError):
        store.upsert_role(tmp_db, make_role(), T0, verdict="MAYBEISH")
    with pytest.raises(ValueError):
        store.upsert_role(tmp_db, make_role(), T0, status="bogus")
    with pytest.raises(TypeError):
        store.upsert_role(tmp_db, make_role(), T0, first_seen_at=T0)
    with pytest.raises(sqlite3.IntegrityError):  # CHECK constraint backs raw SQL up
        tmp_db.execute(
            "INSERT INTO roles (url, company, title, first_seen_at, last_seen_at, verdict) "
            "VALUES ('u','c','t','a','b','NOPE')")


def test_reconcile_closed_refuses_when_collector_not_ok(tmp_db, make_role):
    roles = [make_role() for _ in range(3)]
    for r in roles:
        store.upsert_role(tmp_db, r, T0)
    for _ in range(5):
        assert store.reconcile_closed(tmp_db, "ExampleCo", [], collector_ok=False, now=T1) == []
    assert all(store.get_role(tmp_db, r.url)["closed_at"] is None for r in roles)
    assert all(store.get_role(tmp_db, r.url)["missing_runs"] == 0 for r in roles)


def test_reconcile_closed_needs_consecutive_misses_and_reopens(tmp_db, make_role):
    keep, gone = make_role(), make_role()
    for r in (keep, gone):
        store.upsert_role(tmp_db, r, T0)
    store.upsert_role(tmp_db, keep, T1)
    assert store.reconcile_closed(tmp_db, "ExampleCo", [keep.url], True, T1) == []  # 1st miss
    assert store.get_role(tmp_db, gone.url)["closed_at"] is None
    store.upsert_role(tmp_db, keep, T2)
    assert store.reconcile_closed(tmp_db, "ExampleCo", [keep.url], True, T2) == [gone.url]
    row = store.get_role(tmp_db, gone.url)
    assert row["closed_at"] == T2 and row["status"] == "closed"
    assert store.get_role(tmp_db, keep.url)["closed_at"] is None
    # reappears: closed_at cleared, status reopened, first_seen untouched
    store.upsert_role(tmp_db, gone, "2026-12-18T00:00:00Z")
    row = store.get_role(tmp_db, gone.url)
    assert row["closed_at"] is None and row["status"] == "new" and row["first_seen_at"] == T0


def test_reconcile_a_miss_resets_when_seen_again(tmp_db, make_role):
    r = make_role()
    store.upsert_role(tmp_db, r, T0)
    store.reconcile_closed(tmp_db, "ExampleCo", [], True, T1)  # miss 1
    store.upsert_role(tmp_db, r, T1)  # seen again resets
    assert store.reconcile_closed(tmp_db, "ExampleCo", [], True, T2) == []  # miss 1 again, not 2


def test_reconcile_does_not_rewrite_status_of_claimed_or_applied(tmp_db, make_role):
    r = make_role()
    store.upsert_role(tmp_db, r, T0, status="applied")
    store.reconcile_closed(tmp_db, "ExampleCo", [], True, T1, min_missing_runs=1)
    row = store.get_role(tmp_db, r.url)
    assert row["closed_at"] == T1 and row["status"] == "applied"


def test_claim_release_heartbeat_and_expiry(tmp_db, make_role):
    r = make_role()
    store.upsert_role(tmp_db, r, T0)
    assert store.claim_role(tmp_db, r.url, "agent-a", "2026-12-16T12:00:00Z", ttl_seconds=600)
    assert not store.claim_role(tmp_db, r.url, "agent-b", "2026-12-16T12:05:00Z", ttl_seconds=600)
    assert store.heartbeat_claim(tmp_db, r.url, "agent-a", "2026-12-16T12:09:00Z")
    assert not store.heartbeat_claim(tmp_db, r.url, "agent-b", "2026-12-16T12:09:00Z")
    assert not store.claim_role(tmp_db, r.url, "agent-b", "2026-12-16T12:15:00Z", ttl_seconds=600)
    assert store.claim_role(tmp_db, r.url, "agent-b", "2026-12-16T12:20:00Z", ttl_seconds=600)  # expired
    assert store.get_role(tmp_db, r.url)["claimed_by"] == "agent-b"
    assert not store.release_role(tmp_db, r.url, agent="agent-a")
    assert store.release_role(tmp_db, r.url, agent="agent-b")
    row = store.get_role(tmp_db, r.url)
    assert row["claimed_by"] is None and row["status"] == "digested"
    store.set_status(tmp_db, r.url, "applied")
    assert not store.claim_role(tmp_db, r.url, "agent-c", T2)


def test_claim_unknown_or_closed_role_fails(tmp_db, make_role):
    assert not store.claim_role(tmp_db, "https://nope", "a", T0)
    r = make_role()
    store.upsert_role(tmp_db, r, T0)
    store.reconcile_closed(tmp_db, "ExampleCo", [], True, T1, min_missing_runs=1)
    assert not store.claim_role(tmp_db, r.url, "a", T2)


def test_atomic_claim_with_20_threads_on_file_db(tmp_db, make_role, db_path):
    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    barrier = threading.Barrier(20)
    wins, errors = [], []

    def worker(i):
        conn = store.open_db(db_path)
        try:
            barrier.wait()
            if store.claim_role(conn, role.url, f"agent-{i}", T1):
                wins.append(i)
        except Exception as exc:  # pragma: no cover - would fail the assert below
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    assert len(wins) == 1
    assert store.get_role(tmp_db, role.url)["claimed_by"] == f"agent-{wins[0]}"


def test_list_roles_filters_and_order(tmp_db, make_role):
    a, b, c = make_role(), make_role(), make_role(company="OtherCo")
    store.upsert_role(tmp_db, a, "2026-12-01T00:00:00Z", verdict="PASS")
    store.upsert_role(tmp_db, b, "2026-12-02T00:00:00Z", verdict="LOW")
    store.upsert_role(tmp_db, c, "2026-12-03T00:00:00Z", verdict="PASS", status="digested")
    assert [r["url"] for r in store.list_roles(tmp_db)] == [c.url, b.url, a.url]
    assert {r["url"] for r in store.list_roles(tmp_db, verdict="PASS")} == {a.url, c.url}
    assert [r["url"] for r in store.list_roles(tmp_db, verdict=["PASS"], status="digested")] == [c.url]
    assert [r["url"] for r in store.list_roles(tmp_db, since="2026-12-02T00:00:00Z")] == [c.url, b.url]
    assert len(store.list_roles(tmp_db, limit=1, offset=1)) == 1
    assert "embedding" not in store.list_roles(tmp_db)[0]
    assert store.count_roles(tmp_db, "verdict") == {"PASS": 2, "LOW": 1}


def test_record_run_and_latest_runs(tmp_db):
    r1 = store.record_run(tmp_db, T0, {"targets": []}, 3, {"a.b": 2}, finished_at=T1, mode="fast")
    r2 = store.record_run(tmp_db, T1, {"targets": [1]}, 5, {})
    runs = store.latest_runs(tmp_db, 5)
    assert [r["id"] for r in runs] == [r2, r1]
    assert runs[1]["coverage"] == {"targets": []} and runs[1]["cut_counts"] == {"a.b": 2}
    assert runs[1]["mode"] == "fast" and runs[0]["pass_count"] == 5


def test_kv_roundtrip(tmp_db):
    assert store.get_kv(tmp_db, "k") is None
    store.set_kv(tmp_db, "k", "v1", T0)
    store.set_kv(tmp_db, "k", "v2", T1)
    assert store.get_kv(tmp_db, "k") == "v2"


def test_transaction_rolls_back(tmp_db, make_role):
    r = make_role()
    with pytest.raises(RuntimeError):
        with store.transaction(tmp_db):
            store.upsert_role(tmp_db, r, T0)
            raise RuntimeError("boom")
    assert store.get_role(tmp_db, r.url) is None


def test_embedding_roundtrip(tmp_db, make_role):
    r = make_role()
    store.upsert_role(tmp_db, r, T0)
    assert store.set_embedding(tmp_db, r.url, b"\x01\x02", "fake-model")
    row = store.get_role(tmp_db, r.url, include_embedding=True)
    assert row["embedding"] == b"\x01\x02" and row["embedding_model"] == "fake-model"
    assert "embedding" not in store.get_role(tmp_db, r.url)


def test_models_helpers():
    assert iso_utc("2026-12-16") == "2026-12-16T00:00:00Z"
    assert iso_utc("2026-12-16T05:00:00+05:00") == "2026-12-16T00:00:00Z"
    assert iso_utc(1_800_000_000_000) == iso_utc(1_800_000_000)
    assert iso_utc("garbage") is None and iso_utc(None) is None and iso_utc("") is None
    h1 = compute_content_hash("Data  Engineer", "Remote", "<p>Build &amp; ship</p>")
    h2 = compute_content_hash("data engineer", "REMOTE", "Build & ship")
    assert h1 == h2
    assert h1 != compute_content_hash("data engineer", "remote", "other")
    role = NormalizedRole(url="u", company="c", title="t", posted_at=1_800_000_000)
    assert role.content_hash and role.posted_at.endswith("Z")
