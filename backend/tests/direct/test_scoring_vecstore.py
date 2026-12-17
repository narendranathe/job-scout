"""vecstore: brute force always, sqlite-vec when the extension loads, pgvector via a fake connection."""

import json
import sys

import pytest

from direct import store
from direct.models import NormalizedRole, pack_embedding, unpack_embedding
from direct.scoring import vecstore as V
from direct.scoring.vecstore import (
    BruteForceStore, PgVectorStore, SqliteVecStore, VectorStoreUnavailable, build_role_index, load_role_vectors,
    make_vector_store, reusable_embedding, save_role_vector,
)

from .test_scoring_support import FIXTURES, NOW

FX = json.loads((FIXTURES / "vectors.json").read_text("utf-8"))


def fill(st):
    for key, vec in sorted(FX["vectors"].items()):
        st.add(key, vec)
    return st


def sqlite_vec_or_skip(dim):
    try:
        return SqliteVecStore(dim)
    except VectorStoreUnavailable as exc:
        pytest.skip(f"sqlite-vec not usable here: {exc}")


# ---- brute force (always) ----------------------------------------------------------------
def test_bruteforce_topk_matches_manual_cosine():
    st = fill(BruteForceStore(FX["dim"]))
    assert len(st) == 14
    q = FX["queries"][0]
    hits = st.search(q, 5)
    assert len(hits) == 5
    assert [s for _, s in hits] == sorted((s for _, s in hits), reverse=True)

    def cos(a, b):
        import math
        return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))

    manual = sorted(((k, cos(q, v)) for k, v in FX["vectors"].items()), key=lambda kv: -kv[1])[:5]
    assert [k for k, _ in hits] == [k for k, _ in manual]
    assert hits[0][1] == pytest.approx(manual[0][1])


def test_bruteforce_edge_cases():
    st = BruteForceStore(3)
    assert st.search([1, 0, 0], 5) == []
    st.add("a", [1, 0, 0])
    st.add("a", [0, 1, 0])                              # replace, not duplicate
    assert len(st) == 1 and st.search([0, 1, 0], 3)[0][0] == "a"
    st.add("b", [0, 1, 0])
    assert [k for k, _ in st.search([0, 1, 0], 2)] == ["a", "b"]        # exact tie: ordered by key
    with pytest.raises(ValueError):
        st.add("c", [1, 2])
    with pytest.raises(ValueError):
        st.search([1, 2], 1)
    with pytest.raises(ValueError):
        BruteForceStore(0)


# ---- sqlite-vec vs brute force ------------------------------------------------------------------
def test_sqlite_vec_matches_bruteforce_ordering_on_fixed_fixture():
    sv = fill(sqlite_vec_or_skip(FX["dim"]))
    bf = fill(BruteForceStore(FX["dim"]))
    assert len(sv) == len(bf) == 14
    for q in FX["queries"]:
        for k in (1, 3, 14, 50):
            a, b = sv.search(q, k), bf.search(q, k)
            assert [key for key, _ in a] == [key for key, _ in b]
            assert [s for _, s in a] == pytest.approx([s for _, s in b], abs=1e-5)
    sv.close()


def test_sqlite_vec_replace_and_empty():
    sv = sqlite_vec_or_skip(3)
    assert sv.search([1, 0, 0], 3) == []
    sv.add("a", [1, 0, 0])
    sv.add("a", [0, 1, 0])
    assert len(sv) == 1
    assert sv.search([0, 1, 0], 3)[0][1] == pytest.approx(1.0, abs=1e-5)
    sv.close()


def test_sqlite_vec_unavailable_cases_are_graceful(monkeypatch):
    monkeypatch.setitem(sys.modules, "sqlite_vec", None)
    with pytest.raises(VectorStoreUnavailable, match="not installed"):
        SqliteVecStore(3)
    st, note = make_vector_store(3)
    assert st.backend == "bruteforce" and "sqlite-vec unavailable" in note


def test_enable_load_extension_missing_is_graceful(monkeypatch):
    class NoExt:
        def enable_load_extension(self, flag):
            raise AttributeError("not supported")

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "sqlite_vec", type(sys)("sqlite_vec"))
    monkeypatch.setattr(V.sqlite3, "connect", lambda *a, **k: NoExt())
    with pytest.raises(VectorStoreUnavailable, match="extensions"):
        SqliteVecStore(3)


def test_extension_load_failure_is_graceful(monkeypatch):
    class Conn:
        def enable_load_extension(self, flag):
            return None

        def close(self):
            pass

    def bad_load(conn):
        raise RuntimeError("boom")

    fake = type(sys)("sqlite_vec")
    fake.load = bad_load
    monkeypatch.setitem(sys.modules, "sqlite_vec", fake)
    monkeypatch.setattr(V.sqlite3, "connect", lambda *a, **k: Conn())
    with pytest.raises(VectorStoreUnavailable, match="failed to load"):
        SqliteVecStore(3)


# ---- backend selection ------------------------------------------------------------------------------
def test_make_vector_store_selection(monkeypatch):
    monkeypatch.delenv("DIRECT_VECTOR_BACKEND", raising=False)
    assert make_vector_store(4, "bruteforce")[0].backend == "bruteforce"
    st, note = make_vector_store(4, "nonsense")
    assert st.backend == "bruteforce" and "unknown vector backend" in note
    monkeypatch.setenv("DIRECT_VECTOR_BACKEND", "bruteforce")
    assert make_vector_store(4)[0].backend == "bruteforce"


def test_pgvector_backend_without_dsn_falls_back(monkeypatch):
    monkeypatch.setenv("DIRECT_VECTOR_BACKEND", "pgvector")
    monkeypatch.delenv("DIRECT_PGVECTOR_DSN", raising=False)
    st, note = make_vector_store(4)
    assert st.backend == "bruteforce" and "DIRECT_PGVECTOR_DSN" in note


# ---- pgvector adapter with a fake DB-API connection ----------------------------------------------------
class FakeCursor:
    def __init__(self, conn):
        self.conn, self._rows = conn, []

    def execute(self, sql, params=()):
        self.conn.log.append((" ".join(sql.split()), params))
        s = " ".join(sql.split())
        if s.startswith("INSERT INTO"):
            ns, key, lit = params
            self.conn.rows[(ns, key)] = json.loads(lit)
        elif s.startswith("SELECT key"):
            lit, ns, _lit2, limit = params
            q = json.loads(lit)
            scored = [(key, sum(a * b for a, b in zip(q, vec))) for (n, key), vec in self.conn.rows.items() if n == ns]
            scored.sort(key=lambda kv: (-kv[1], kv[0]))
            self._rows = scored[:limit]
        elif s.startswith("SELECT COUNT"):
            self._rows = [(sum(1 for (n, _k) in self.conn.rows if n == params[0]),)]

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConn:
    def __init__(self):
        self.log, self.rows, self.commits = [], {}, 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1


def test_pgvector_adapter_with_fake_connection():
    conn = FakeConn()
    st = PgVectorStore(3, conn, table="role_vecs", namespace="t1")
    st.ensure_schema()
    assert conn.log[0][0] == "CREATE EXTENSION IF NOT EXISTS vector"
    assert "vector(3)" in conn.log[1][0] and "role_vecs" in conn.log[1][0]
    st.add_many([("a", [1, 0, 0]), ("b", [0, 3, 4]), ("c", [0, 0, 1])])
    assert len(st) == 3
    hits = st.search([0, 0, 1], 2)
    assert [k for k, _ in hits] == ["c", "b"] and hits[0][1] == pytest.approx(1.0)
    insert_sql = [sql for sql, _ in conn.log if sql.startswith("INSERT")][0]
    assert "ON CONFLICT (ns, key) DO UPDATE" in insert_sql and "%s::vector" in insert_sql     # parameterised, no inlined values
    search_sql = [sql for sql, _ in conn.log if sql.startswith("SELECT key")][0]
    assert "<=>" in search_sql and "LIMIT %s" in search_sql
    assert conn.commits >= 4


def test_pgvector_adapter_validates_input():
    with pytest.raises(ValueError):
        PgVectorStore(3, FakeConn(), table="x; DROP TABLE roles")
    st = PgVectorStore(3, FakeConn())
    with pytest.raises(ValueError):
        st.add("a", [1, 2])


def test_pgvector_backend_through_factory_with_injected_connection(monkeypatch):
    monkeypatch.setenv("DIRECT_VECTOR_BACKEND", "pgvector")
    conn = FakeConn()
    st, note = make_vector_store(3, pg_conn=conn)
    assert st.backend == "pgvector" and note is None and conn.log


# ---- roles.embedding persistence helpers ----------------------------------------------------------------
def seed_role(conn, url, **kw):
    role = NormalizedRole(url=url, company="ExampleCo", title="Senior Data Engineer", description=kw.pop("description", "d"))
    store.upsert_role(conn, role, NOW)
    return role


def test_role_vectors_roundtrip_and_model_gating(tmp_db):
    seed_role(tmp_db, "https://x.test/1")
    seed_role(tmp_db, "https://x.test/2")
    seed_role(tmp_db, "https://x.test/3")
    assert save_role_vector(tmp_db, "https://x.test/1", [3, 4, 0], "model-a")
    assert save_role_vector(tmp_db, "https://x.test/2", [0, 1, 0], "model-b")
    row = store.get_role(tmp_db, "https://x.test/1", include_embedding=True)
    assert unpack_embedding(row["embedding"]) == pytest.approx([0.6, 0.8, 0.0])        # stored unit-length
    assert row["embedding_model"] == "model-a"
    assert set(load_role_vectors(tmp_db, "model-a")) == {"https://x.test/1"}            # other model ignored
    assert set(load_role_vectors(tmp_db, "model-b")) == {"https://x.test/2"}
    idx, note = build_role_index(tmp_db, "model-a", backend="bruteforce")
    assert idx.search([0.6, 0.8, 0], 1)[0][0] == "https://x.test/1" and note is None
    assert build_role_index(tmp_db, "no-such-model") == (None, None)


def test_closed_roles_are_left_out_of_the_index_by_default(tmp_db):
    seed_role(tmp_db, "https://x.test/1")
    save_role_vector(tmp_db, "https://x.test/1", [1, 0], "m")
    tmp_db.execute("UPDATE roles SET closed_at = ?, status = 'closed' WHERE url = ?", ("2026-12-01T00:00:00Z", "https://x.test/1"))
    assert load_role_vectors(tmp_db, "m") == {}
    assert set(load_role_vectors(tmp_db, "m", include_closed=True)) == {"https://x.test/1"}


def test_reusable_embedding_requires_same_model_hash_and_dimension():
    blob = pack_embedding([1, 0, 0])
    row = {"embedding": blob, "embedding_model": "m", "content_hash": "h1"}
    assert reusable_embedding(row, "m", "h1") == [1.0, 0.0, 0.0]
    assert reusable_embedding(row, "other-model", "h1") is None          # model change forces re-embedding
    assert reusable_embedding(row, "m", "h2") is None                    # content changed
    assert reusable_embedding(row, "m", "h1", dim=4) is None             # dimension changed
    assert reusable_embedding({**row, "embedding": None}, "m", "h1") is None
    assert reusable_embedding({**row, "embedding": b"abc"}, "m", "h1") is None
    assert reusable_embedding(None, "m", "h1") is None


# ---- zero / non-finite vectors (regression: sqlite-vec NULL distance crashed search) -----------
ZERO_Q = [0.0] * 4


def _zero_fixture(cls):
    st = cls(4)
    st.add("a", [1, 0, 0, 0])
    st.add("b", [0, 1, 0, 0])
    st.add("z", ZERO_Q)
    return st


@pytest.mark.parametrize("backend", ["bruteforce", "sqlite-vec"])
def test_zero_stored_vector_and_zero_or_nan_query_score_zero_without_crashing(backend):
    cls = BruteForceStore if backend == "bruteforce" else (lambda d: sqlite_vec_or_skip(d))
    st = _zero_fixture(cls)
    assert len(st) == 3
    assert st.search([1, 0, 0, 0], 3) == [("a", pytest.approx(1.0)), ("b", 0.0), ("z", 0.0)]
    assert st.search(ZERO_Q, 3) == [("a", 0.0), ("b", 0.0), ("z", 0.0)]
    assert st.search([float("nan"), 0, 0, 0], 3) == [("a", 0.0), ("b", 0.0), ("z", 0.0)]
    assert st.search([float("inf"), 0, 0, 0], 3) == [("a", 0.0), ("b", 0.0), ("z", 0.0)]   # non-finite -> zero query
    assert st.search([float("inf"), 1, 0, 0], 3)[0] == ("b", pytest.approx(1.0))
    assert st.search([1, 0, 0, 0], 1) == [("a", pytest.approx(1.0))]


def test_zero_vector_backends_return_identical_ordering():
    bf = _zero_fixture(BruteForceStore)
    sv = _zero_fixture(lambda d: sqlite_vec_or_skip(d))
    for q in ([1, 0, 0, 0], [0, 1, 0, 0], ZERO_Q, [-1, 0, 0, 0], [0.5, -0.5, 0, 0]):
        for k in (1, 2, 3, 10):
            got_bf, got_sv = bf.search(q, k), sv.search(q, k)
            assert [h[0] for h in got_bf] == [h[0] for h in got_sv], (q, k)
            assert [h[1] for h in got_bf] == pytest.approx([h[1] for h in got_sv], abs=1e-6)


def test_sqlite_vec_replace_between_zero_and_nonzero_and_rowid_reuse():
    st = sqlite_vec_or_skip(4)
    st.add("a", [1, 0, 0, 0])
    st.add("b", [0, 1, 0, 0])
    st.add("a", ZERO_Q)                    # non-zero -> zero removes it from the index
    st.add("c", [0, 0, 1, 0])              # must not collide with a freed rowid
    assert len(st) == 3
    assert [k for k, _ in st.search([0, 1, 0, 0], 3)] == ["b", "a", "c"]
    st.add("a", [1, 0, 0, 0])              # zero -> non-zero re-enters the index
    assert st.search([1, 0, 0, 0], 1)[0][0] == "a" and len(st) == 3


def test_sqlite_vec_null_distance_is_similarity_zero(monkeypatch):
    st = sqlite_vec_or_skip(4)
    st.add("a", [1, 0, 0, 0])

    class Conn:
        def execute(self, *a, **k):
            class R:
                def fetchall(self_inner):
                    return [(1, None)]
            return R()

    monkeypatch.setattr(st, "_conn", Conn())
    assert st.search([1, 0, 0, 0], 1) == [("a", 0.0)]
