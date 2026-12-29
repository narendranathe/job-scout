"""07-A2: /api/direct/* through the Flask test client (offline)."""

import os
import sys

import pytest

from direct import store

from tests.direct.test_dashboard_support import add_role, seed_runs

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _fresh_server(tmp_path, monkeypatch):
    legacy_db = str(tmp_path / "legacy.db")
    from storage.db import init_db
    init_db(legacy_db)
    monkeypatch.setenv("DB_PATH", legacy_db)
    monkeypatch.delenv("API_SECRET", raising=False)
    for mod in list(sys.modules):
        if mod == "server" or mod.startswith("routes.") or mod == "core.config":
            del sys.modules[mod]
    if _BACKEND not in sys.path:
        sys.path.insert(0, _BACKEND)
    import server
    server.app.config["TESTING"] = True
    from routes import direct_routes
    direct_routes._cache.clear()
    direct_routes._terms_cache.update(expires=0.0, terms=[])
    return server


@pytest.fixture
def server_app(tmp_path, monkeypatch):
    return _fresh_server(tmp_path, monkeypatch)


@pytest.fixture
def client(server_app):
    with server_app.app.test_client() as c:
        yield c


@pytest.fixture
def direct_db(tmp_path, monkeypatch):
    path = tmp_path / "direct-routes.db"
    monkeypatch.setenv("DIRECT_DB_PATH", str(path))
    conn = store.open_db(path)
    seed_runs(conn)
    for i in range(30):
        add_role(conn, f"https://x.test/p{i:02d}", verdict="PASS" if i % 2 == 0 else "MAYBE", first_seen_hours_ago=100 - i,
                 company="Acme" if i < 10 else "Beta", score=0.7,
                 reasons=[{"stage": "semantic", "rule": "SEM_PASS", "detail": "SECRET-DETAIL", "evidence": "good fit"}])
    add_role(conn, "https://x.test/low", verdict="LOW")
    add_role(conn, "https://x.test/closed", verdict="PASS", closed=True)
    add_role(conn, "https://x.test/applied", verdict="PASS", score=0.9, status="skipped",
             reasons=[{"stage": "dedupe", "rule": "DUP_APPLIED", "detail": "already handled", "private": True}])
    conn.close()
    return path


def test_coverage_happy_path(client, direct_db):
    resp = client.get("/api/direct/coverage")
    assert resp.status_code == 200 and resp.mimetype == "application/json"
    doc = resp.get_json()
    assert doc["schema_version"] == 1 and doc["health"]["level"] == "red"
    assert {t["company"] for t in doc["targets"]} >= {"Acme", "Beta", "Epsilon"}
    assert resp.headers["Access-Control-Allow-Origin"] == "*"
    assert "max-age" in resp.headers["Cache-Control"]


def test_coverage_never_mutates_the_database(client, direct_db):
    before = direct_db.read_bytes()
    assert client.get("/api/direct/coverage").status_code == 200
    assert client.get("/api/direct/roles").status_code == 200
    assert direct_db.read_bytes() == before


def test_coverage_cache_follows_database_changes(client, direct_db):
    assert client.get("/api/direct/coverage").get_json()["roles"]["total"] == 33
    conn = store.open_db(direct_db)
    add_role(conn, "https://x.test/new", verdict="PASS")
    conn.close()
    assert client.get("/api/direct/coverage").get_json()["roles"]["total"] == 34


def test_no_database_gives_a_404_with_a_hint(client, tmp_path, monkeypatch):
    missing = tmp_path / "absent" / "direct.db"
    monkeypatch.setenv("DIRECT_DB_PATH", str(missing))
    for url in ("/api/direct/coverage", "/api/direct/roles"):
        resp = client.get(url)
        assert resp.status_code == 404
        body = resp.get_json()
        assert "hint" in body and "python -m direct" in body["hint"] and "error" in body
    assert not missing.exists() and not missing.parent.exists()    # a GET never creates it


def test_server_boots_and_serves_everything_else_without_direct_db(server_app, tmp_path, monkeypatch):
    monkeypatch.setenv("DIRECT_DB_PATH", str(tmp_path / "does-not-exist.db"))
    with server_app.app.test_client() as c:
        assert c.get("/ping").status_code == 200
        assert c.get("/api/direct/coverage").status_code == 404
        rules = {r.rule for r in server_app.app.url_map.iter_rules()}
        assert {"/api/direct/coverage", "/api/direct/roles", "/api/data"} <= rules


def test_roles_default_is_pass_and_maybe_newest_first(client, direct_db):
    body = client.get("/api/direct/roles?limit=200").get_json()
    assert body["total"] == 30 and len(body["roles"]) == 30
    assert body["verdict"] == ["PASS", "MAYBE"]
    seen = [r["first_seen_at"] for r in body["roles"]]
    assert seen == sorted(seen, reverse=True)
    assert {r["verdict"] for r in body["roles"]} == {"PASS", "MAYBE"}
    assert "SECRET-DETAIL" not in str(body) and "description" not in body["roles"][0]


def test_roles_filters_verdict_and_company(client, direct_db):
    only_pass = client.get("/api/direct/roles?verdict=pass&limit=200").get_json()
    assert only_pass["total"] == 15 and {r["verdict"] for r in only_pass["roles"]} == {"PASS"}
    low = client.get("/api/direct/roles?verdict=LOW").get_json()
    assert [r["url"] for r in low["roles"]] == ["https://x.test/low"]
    acme = client.get("/api/direct/roles?company=Acme&limit=200").get_json()
    assert acme["total"] == 10 and {r["company"] for r in acme["roles"]} == {"Acme"}
    assert client.get("/api/direct/roles?company=Nobody").get_json()["roles"] == []


def test_roles_unknown_verdict_is_a_400(client, direct_db):
    assert client.get("/api/direct/roles?verdict=BOGUS").status_code == 400


@pytest.mark.parametrize("query,limit,offset", [
    ("limit=100000", 200, 0),
    ("limit=0", 1, 0),
    ("limit=-5", 1, 0),
    ("limit=abc", 50, 0),
    ("limit=200&offset=-9", 200, 0),
    ("offset=junk", 50, 0),
    ("limit=7&offset=3", 7, 3),
])
def test_roles_limit_and_offset_are_clamped(client, direct_db, query, limit, offset):
    body = client.get(f"/api/direct/roles?{query}").get_json()
    assert body["limit"] == limit and body["offset"] == offset
    assert len(body["roles"]) <= limit


def test_roles_pagination_is_consistent(client, direct_db):
    p1 = client.get("/api/direct/roles?limit=12&offset=0").get_json()
    p2 = client.get("/api/direct/roles?limit=12&offset=12").get_json()
    p3 = client.get("/api/direct/roles?limit=12&offset=24").get_json()
    urls = [r["url"] for p in (p1, p2, p3) for r in p["roles"]]
    assert len(urls) == 30 == len(set(urls)) and len(p3["roles"]) == 6
    assert client.get("/api/direct/roles?offset=1000").get_json()["roles"] == []


def test_write_methods_are_not_allowed(client, direct_db):
    assert client.post("/api/direct/coverage").status_code == 405
    assert client.delete("/api/direct/roles").status_code == 405


def test_roles_hide_skipped_duplicates_and_never_leak_dedupe_codes(client, direct_db):
    body = client.get("/api/direct/roles?limit=200&verdict=PASS").get_json()
    assert "https://x.test/applied" not in {r["url"] for r in body["roles"]}
    assert "DUP_APPLIED" not in str(body)


def test_roles_never_say_where_the_owner_stands(client, direct_db):
    """A role's status records what the owner and their agents did with it
    (claimed, awaiting approval, applied), so the public route leaves it out."""
    conn = store.open_db(direct_db)
    add_role(conn, "https://x.test/sent", verdict="PASS", status="applied")
    add_role(conn, "https://x.test/held", verdict="PASS", status="awaiting_approval")
    conn.close()
    body = client.get("/api/direct/roles?limit=200&verdict=PASS").get_json()
    assert {"https://x.test/sent", "https://x.test/held"} <= {r["url"] for r in body["roles"]}
    assert all("status" not in r for r in body["roles"])
    assert "awaiting_approval" not in str(body)
