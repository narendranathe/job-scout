"""Vector stores: sqlite-vec (default), pure-Python brute force, pgvector adapter.

All stores hold unit vectors under string keys and answer
``search(query, k) -> [(key, cosine_similarity), ...]`` best first, ties broken
by key, so the backends are interchangeable.  Role vectors live in the shared
DB (``roles.embedding`` + ``roles.embedding_model``, see CONTRACT.md); the
stores here are query indexes built from them (or, in the semantic stage, from
the candidate profile chunks).

Backend selection (``make_vector_store``): ``DIRECT_VECTOR_BACKEND`` =
``sqlite-vec`` (default) | ``bruteforce`` | ``pgvector``.  A backend that is not
usable (extension cannot load, ``enable_load_extension`` missing, no DSN, no
driver) falls back to brute force and the reason is returned so the caller can
record it; results do not change, only speed.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sqlite3
from abc import ABC, abstractmethod
from array import array
from typing import Any, Iterable, Optional, Sequence

from direct.models import pack_embedding, unpack_embedding

log = logging.getLogger(__name__)

BACKEND_ENV = "DIRECT_VECTOR_BACKEND"
PGVECTOR_DSN_ENV = "DIRECT_PGVECTOR_DSN"
BACKENDS = ("sqlite-vec", "bruteforce", "pgvector")


class VectorStoreUnavailable(RuntimeError):
    """The requested backend cannot be used in this environment."""


def _unit(vec: Sequence[float]) -> list[float]:
    """L2-normalise; a zero vector stays zero and non-finite components (NaN,
    inf) are treated as 0 so every backend sees the same finite input."""
    values = [float(v) if math.isfinite(float(v)) else 0.0 for v in vec]
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values] if norm > 0 else values


def _is_zero(vec: Sequence[float]) -> bool:
    return not any(vec)


def _order(hits: list[tuple[str, float]], k: int) -> list[tuple[str, float]]:
    hits.sort(key=lambda h: (-round(h[1], 9), h[0]))
    return hits[:k]


class VectorStore(ABC):
    backend = ""

    def __init__(self, dim: int) -> None:
        if dim < 1:
            raise ValueError("dim must be >= 1")
        self.dim = int(dim)

    def _check(self, vec: Sequence[float]) -> list[float]:
        if len(vec) != self.dim:
            raise ValueError(f"vector has {len(vec)} dimensions, store expects {self.dim}")
        return _unit(vec)

    @abstractmethod
    def add(self, key: str, vector: Sequence[float]) -> None:
        """Insert or replace ``key`` (the vector is L2-normalised first)."""

    def add_many(self, items: Iterable[tuple[str, Sequence[float]]]) -> None:
        for key, vec in items:
            self.add(key, vec)

    @abstractmethod
    def search(self, query: Sequence[float], k: int = 5) -> list[tuple[str, float]]:
        """Top ``k`` (key, cosine similarity), best first, ties by key."""

    @abstractmethod
    def __len__(self) -> int: ...

    def close(self) -> None:  # pragma: no cover - trivial
        return None


class BruteForceStore(VectorStore):
    backend = "bruteforce"

    def __init__(self, dim: int) -> None:
        super().__init__(dim)
        self._vecs: dict[str, list[float]] = {}

    def add(self, key: str, vector: Sequence[float]) -> None:
        self._vecs[key] = self._check(vector)

    def search(self, query: Sequence[float], k: int = 5) -> list[tuple[str, float]]:
        q = self._check(query)
        hits = [(key, sum(a * b for a, b in zip(q, v))) for key, v in self._vecs.items()]
        return _order(hits, k)

    def __len__(self) -> int:
        return len(self._vecs)


def _f32(vec: Sequence[float]) -> bytes:
    return array("f", vec).tobytes()


class SqliteVecStore(VectorStore):
    """sqlite-vec ``vec0`` virtual table in a private in-memory database."""

    backend = "sqlite-vec"

    def __init__(self, dim: int) -> None:
        super().__init__(dim)
        try:
            import sqlite_vec  # lazy (R6)
        except ImportError as exc:
            raise VectorStoreUnavailable("sqlite-vec is not installed") from exc
        conn = sqlite3.connect(":memory:")
        try:
            conn.enable_load_extension(True)
        except AttributeError as exc:
            conn.close()
            raise VectorStoreUnavailable("this sqlite3 build cannot load extensions") from exc
        try:
            sqlite_vec.load(conn)
        except Exception as exc:  # noqa: BLE001 - OperationalError / platform issues
            conn.close()
            raise VectorStoreUnavailable(f"sqlite-vec failed to load ({type(exc).__name__})") from exc
        finally:
            try:
                conn.enable_load_extension(False)
            except Exception:  # noqa: BLE001
                pass
        conn.execute(f"CREATE VIRTUAL TABLE vecs USING vec0(embedding float[{self.dim}] distance_metric=cosine)")
        self._conn = conn
        self._rowid: dict[str, int] = {}   # keys with a non-zero vector (indexed in vec0)
        self._key: dict[int, str] = {}
        self._zeros: set[str] = set()      # keys with a zero vector: cosine is 0.0 by definition
        self._next_rowid = 1

    def add(self, key: str, vector: Sequence[float]) -> None:
        unit = self._check(vector)
        rid = self._rowid.get(key)
        if _is_zero(unit):
            # vec0 answers a NULL distance for a zero vector; keep it out of the
            # index and report similarity 0.0 (same as BruteForceStore)
            if rid is not None:
                self._conn.execute("DELETE FROM vecs WHERE rowid = ?", (rid,))
                del self._rowid[key], self._key[rid]
            self._zeros.add(key)
            return
        blob = _f32(unit)
        self._zeros.discard(key)
        if rid is None:
            rid = self._next_rowid
            self._next_rowid += 1
            self._rowid[key] = rid
            self._key[rid] = key
            self._conn.execute("INSERT INTO vecs(rowid, embedding) VALUES (?, ?)", (rid, blob))
        else:
            self._conn.execute("UPDATE vecs SET embedding = ? WHERE rowid = ?", (blob, rid))

    def search(self, query: Sequence[float], k: int = 5) -> list[tuple[str, float]]:
        q = self._check(query)
        if k < 1 or len(self) == 0:
            return []
        hits: list[tuple[str, float]] = [(key, 0.0) for key in self._zeros]
        if self._rowid:
            if _is_zero(q):
                hits.extend((key, 0.0) for key in self._rowid)
            else:
                rows = self._conn.execute(
                    "SELECT rowid, distance FROM vecs WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                    (_f32(q), min(int(k), len(self._rowid))),
                ).fetchall()
                for rid, dist in rows:
                    # a NULL / non-finite distance carries no similarity information
                    sim = 1.0 - float(dist) if dist is not None and math.isfinite(float(dist)) else 0.0
                    hits.append((self._key[rid], sim))
        return _order(hits, k)

    def __len__(self) -> int:
        return len(self._rowid) + len(self._zeros)

    def close(self) -> None:
        self._conn.close()


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def _vector_literal(vec: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(v):.8g}" for v in vec) + "]"


class PgVectorStore(VectorStore):
    """pgvector adapter over any DB-API connection (psycopg, a test fake, ...).

    One shared table keyed by ``(namespace, key)``; cosine distance operator
    ``<=>``.  The connection is injected, so nothing here imports a driver.
    """

    backend = "pgvector"

    def __init__(self, dim: int, conn: Any, table: str = "direct_vectors", namespace: str = "default") -> None:
        super().__init__(dim)
        if not _IDENT.match(table):
            raise ValueError("table must be a plain SQL identifier")
        self.conn = conn
        self.table = table
        self.namespace = namespace

    def _exec(self, sql: str, params: tuple = (), fetch: bool = False):
        cur = self.conn.cursor()
        try:
            cur.execute(sql, params)
            return cur.fetchall() if fetch else None
        finally:
            close = getattr(cur, "close", None)
            if close:
                close()

    def ensure_schema(self) -> None:
        self._exec("CREATE EXTENSION IF NOT EXISTS vector")
        self._exec(
            f"CREATE TABLE IF NOT EXISTS {self.table} ("
            f"ns TEXT NOT NULL, key TEXT NOT NULL, embedding vector({self.dim}) NOT NULL, "
            f"PRIMARY KEY (ns, key))"
        )
        self.conn.commit()

    def add(self, key: str, vector: Sequence[float]) -> None:
        lit = _vector_literal(self._check(vector))
        self._exec(
            f"INSERT INTO {self.table} (ns, key, embedding) VALUES (%s, %s, %s::vector) "
            f"ON CONFLICT (ns, key) DO UPDATE SET embedding = EXCLUDED.embedding",
            (self.namespace, key, lit),
        )
        self.conn.commit()

    def search(self, query: Sequence[float], k: int = 5) -> list[tuple[str, float]]:
        lit = _vector_literal(self._check(query))
        rows = self._exec(
            f"SELECT key, 1 - (embedding <=> %s::vector) AS score FROM {self.table} "
            f"WHERE ns = %s ORDER BY embedding <=> %s::vector, key LIMIT %s",
            (lit, self.namespace, lit, int(k)),
            fetch=True,
        )
        return _order([(str(r[0]), float(r[1])) for r in rows or []], k)

    def __len__(self) -> int:
        rows = self._exec(f"SELECT COUNT(*) FROM {self.table} WHERE ns = %s", (self.namespace,), fetch=True)
        return int(rows[0][0]) if rows else 0


def _connect_pgvector(dsn: str):  # pragma: no cover - needs a live database
    try:
        import psycopg  # lazy (R6)
    except ImportError as exc:
        raise VectorStoreUnavailable("psycopg is not installed") from exc
    try:
        return psycopg.connect(dsn)
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(f"pgvector connection failed ({type(exc).__name__})") from exc


def make_vector_store(
    dim: int,
    backend: Optional[str] = None,
    *,
    pg_conn: Any = None,
    namespace: str = "default",
) -> tuple[VectorStore, Optional[str]]:
    """(store, fallback_note).  ``fallback_note`` is None when the requested
    backend is in use, else why brute force was substituted."""
    wanted = (backend or os.environ.get(BACKEND_ENV) or "sqlite-vec").strip().lower()
    if wanted not in BACKENDS:
        return BruteForceStore(dim), f"unknown vector backend {wanted!r}; using bruteforce"
    try:
        if wanted == "sqlite-vec":
            return SqliteVecStore(dim), None
        if wanted == "pgvector":
            conn = pg_conn
            if conn is None:
                dsn = os.environ.get(PGVECTOR_DSN_ENV)
                if not dsn:
                    raise VectorStoreUnavailable(f"{PGVECTOR_DSN_ENV} is not set")
                conn = _connect_pgvector(dsn)
            store = PgVectorStore(dim, conn, namespace=namespace)
            store.ensure_schema()
            return store, None
    except VectorStoreUnavailable as exc:
        log.info("vector backend %s unavailable: %s", wanted, exc)
        return BruteForceStore(dim), f"{wanted} unavailable ({exc}); using bruteforce"
    return BruteForceStore(dim), None


# --------------------------------------------------------------------------- #
# roles.embedding persistence (layout owned by CONTRACT.md section 1)
# --------------------------------------------------------------------------- #


def save_role_vector(conn: Any, url: str, vector: Sequence[float], model_id: str) -> bool:
    """Write ``vector`` to roles.embedding with the model id (L2-normalised float32)."""
    from direct import store

    return store.set_embedding(conn, url, pack_embedding(vector), model_id)


def reusable_embedding(row: Optional[dict], model_id: str, content_hash: str, dim: Optional[int] = None) -> Optional[list[float]]:
    """The stored vector of ``row`` when it can be reused, else None.

    Reusable means: same ``embedding_model`` (a model change forces
    re-embedding), the stored ``content_hash`` equals ``content_hash`` (the
    text has not changed) and, when given, the dimension matches.
    """
    if not row or not row.get("embedding") or row.get("embedding_model") != model_id:
        return None
    if row.get("content_hash") != content_hash:
        return None
    try:
        vec = unpack_embedding(row["embedding"])
    except ValueError:
        return None
    if dim is not None and len(vec) != dim:
        return None
    return vec


def load_role_vectors(conn: Any, model_id: str, *, include_closed: bool = False) -> dict[str, list[float]]:
    """url -> vector for every role embedded with exactly ``model_id``."""
    sql = "SELECT url, embedding FROM roles WHERE embedding IS NOT NULL AND embedding_model = ?"
    if not include_closed:
        sql += " AND closed_at IS NULL"
    out: dict[str, list[float]] = {}
    dim: Optional[int] = None
    for row in conn.execute(sql, (model_id,)):
        try:
            vec = unpack_embedding(row["embedding"])
        except ValueError:
            continue
        if dim is None:
            dim = len(vec)
        if len(vec) == dim:
            out[row["url"]] = vec
    return out


def build_role_index(conn: Any, model_id: str, backend: Optional[str] = None) -> tuple[Optional[VectorStore], Optional[str]]:
    """A query index over every stored role vector of ``model_id`` (None if none)."""
    vecs = load_role_vectors(conn, model_id)
    if not vecs:
        return None, None
    dim = len(next(iter(vecs.values())))
    store, note = make_vector_store(dim, backend)
    store.add_many(vecs.items())
    return store, note
