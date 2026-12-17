"""Stream 04: claim atomicity with real threads on a real SQLite file."""

import threading

from direct import store

from .test_mcp_support import URL, URL2, box, seed
from direct.mcp_server.tools import Toolbox


def _race(db_path, url, agents, ttl=120):
    """All agents claim ``url`` at once; returns {agent: result}."""
    start = threading.Barrier(len(agents))
    results, errors = {}, []

    def work(agent):
        try:
            tb = Toolbox(db_path)  # real clock, its own connection per call
            start.wait(timeout=20)
            results[agent] = tb.claim_role(url, agent, ttl)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(a,)) for a in agents]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors
    assert not any(t.is_alive() for t in threads)
    return results


def test_twenty_threads_one_winner(db_path, tmp_db):
    seed(tmp_db, URL)
    agents = [f"agent-{i:02d}" for i in range(20)]
    results = _race(db_path, URL, agents)
    assert len(results) == 20
    winners = [a for a, r in results.items() if r["ok"]]
    assert len(winners) == 1
    losers = [r for a, r in results.items() if not r["ok"]]
    assert len(losers) == 19 and all(r["error_code"] == "already_claimed" for r in losers)
    row = store.get_role(tmp_db, URL)
    assert row["claimed_by"] == winners[0] and row["status"] == "claimed"
    # the file really is a WAL database shared by separate connections
    assert db_path.endswith(".db") and tmp_db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_race_over_an_expired_claim_has_one_winner(db_path, tmp_db):
    seed(tmp_db, URL)
    assert Toolbox(db_path).claim_role(URL, "old-holder", 1)["ok"]
    tmp_db.execute("UPDATE roles SET claimed_at = '2020-01-01T00:00:00Z' WHERE url = ?", (URL,))
    agents = [f"agent-{i:02d}" for i in range(20)]
    results = _race(db_path, URL, agents)
    winners = [a for a, r in results.items() if r["ok"]]
    assert len(winners) == 1
    assert store.get_role(tmp_db, URL)["claimed_by"] == winners[0]


def test_concurrent_claims_on_different_roles_do_not_interfere(db_path, tmp_db):
    seed(tmp_db, URL)
    seed(tmp_db, URL2)
    errors, out = [], {}
    gate = threading.Barrier(10)

    def work(i):
        try:
            tb = Toolbox(db_path)
            url = URL if i % 2 == 0 else URL2
            gate.wait(timeout=20)
            out[i] = tb.claim_role(url, f"agent-{i}")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(10)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    assert not errors
    assert sum(r["ok"] for i, r in out.items() if i % 2 == 0) == 1
    assert sum(r["ok"] for i, r in out.items() if i % 2 == 1) == 1


def test_mixed_claim_heartbeat_release_storm_keeps_a_consistent_owner(db_path, tmp_db):
    seed(tmp_db, URL)
    errors = []
    gate = threading.Barrier(8)

    def work(i):
        try:
            tb = Toolbox(db_path)
            agent = f"agent-{i}"
            gate.wait(timeout=20)
            for _ in range(15):
                tb.claim_role(URL, agent)
                tb.heartbeat_claim(URL, agent)
                tb.release_role(URL, agent)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join(timeout=120) for t in threads]
    assert not errors
    row = store.get_role(tmp_db, URL)
    assert (row["claimed_by"] is None) == (row["status"] == "digested")  # never half-claimed


def test_store_level_claim_is_atomic_across_connections(db_path, tmp_db):
    """The foundation primitive the tools build on: one UPDATE, one winner."""
    seed(tmp_db, URL)
    wins, errors = [], []
    gate = threading.Barrier(20)

    def work(i):
        conn = store.open_db(db_path)
        try:
            gate.wait(timeout=20)
            if store.claim_role(conn, URL, f"agent-{i}", "2026-12-16T12:00:00Z"):
                wins.append(i)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=work, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    assert not errors and len(wins) == 1
