"""Route inventory: every route is either listed as public here or needs the owner.

With API_SECRET and OWNER_EMAIL set, an anonymous request to any route that is
not in PUBLIC must answer 401 for every method it accepts (OPTIONS and HEAD
aside). A new route that forgets the gate fails this test, because it is not in
the allowlist.

Keep PUBLIC short. Each entry says why the route is open. Routes that return
information about the owner's own activity are marked OPEN QUESTION so they are
easy to find; they are left public on purpose until the owner decides.
"""
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# (rule, method) pairs that answer without credentials, and why.
PUBLIC = {
    # Keepalive and liveness. No data. Render and uptime checks call these.
    ("/", "GET"): "self-describing root: service name, route list, uptime counters",
    ("/ping", "GET"): "keepalive for the free-tier host, returns the text ok",
    ("/api/health", "GET"): "uptime and cycle counters; the Settings panel probes it before sign-in",
    ("/api/stats", "GET"): "counts over the public job feed",
    # The job feed. The static dashboard reads the same data from api-data.json.
    # Neither carries anything from the application tracker (test_export.py
    # checks it); the dashboard adds each job's status from the owner's private
    # sources.
    ("/api/data", "GET"): "the public job feed: scraped postings only, no tracker data",
    # Wizard pickers: fixed lists built from the company roster and taxonomy.
    ("/api/role-taxonomy", "GET"): "fixed role list for the wizard",
    ("/api/companies-roster", "GET"): "scraped company roster for the wizard",
    ("/api/locations-roster", "GET"): "location counts over the public job feed",
    # Direct sourcing read endpoints mirror /api/data. OPEN QUESTION: the
    # verdicts come from scoring against the owner's candidate profile.
    ("/api/direct/coverage", "GET"): "employer coverage document (OPEN QUESTION: owner-derived verdicts)",
    ("/api/direct/roles", "GET"): "direct-sourcing roles with verdicts (OPEN QUESTION: owner-derived)",
    # Sign-in itself cannot need a sign-in.
    ("/api/login", "POST"): "trades a PIN for a session cookie; wrong PIN is 401",
    ("/api/logout", "POST"): "clears the cookie; answers 200 as a no-op without credentials",
    # Pure function used by the wizard's drop zone before any session exists.
    ("/api/vault/parse-filename", "POST"): "pure filename parser, no data, concurrency capped",
}

_IGNORED_METHODS = {"OPTIONS", "HEAD"}
_PLACEHOLDER = re.compile(r"<[^>]+>")


def _app():
    import server

    server.app.config["TESTING"] = True
    return server.app


def _routes(app):
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        for method in sorted(rule.methods - _IGNORED_METHODS):
            yield rule.rule, method


@pytest.fixture
def hardened(tmp_path, monkeypatch):
    from storage.db import init_db

    db = str(tmp_path / "inventory.db")
    init_db(db)
    import core.config as cfg

    monkeypatch.setattr(cfg, "DB_PATH", db)
    monkeypatch.setenv("API_SECRET", "inventory-secret")
    monkeypatch.setenv("OWNER_EMAIL", "owner@example.com")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", "inventory-jwt-secret-32-chars-long!")
    # An anonymous request must never reach a scrape.
    from core import scrape_loop

    monkeypatch.setattr(scrape_loop, "run_scrape_async", lambda *a, **k: pytest.fail("scrape started"))
    return _app()


def test_inventory_finds_the_expected_routes(hardened):
    seen = {rule for rule, _ in _routes(hardened)}
    # Guard against the walk silently covering nothing.
    assert len(seen) > 30
    for rule in ("/api/applications", "/api/resume/versions", "/api/admin/doctor",
                 "/api/scrape", "/api/vault/upload", "/api/profile", "/api/set-pin",
                 "/api/private/jobs"):
        assert rule in seen


def test_every_public_entry_is_a_real_route(hardened):
    real = set(_routes(hardened))
    stale = sorted(set(PUBLIC) - real)
    assert not stale, f"PUBLIC lists routes that no longer exist: {stale}"


def test_every_route_outside_the_allowlist_answers_401_when_anonymous(hardened):
    client = hardened.test_client()
    failures = []
    for rule, method in _routes(hardened):
        if (rule, method) in PUBLIC:
            continue
        url = _PLACEHOLDER.sub("x", rule)
        resp = client.open(url, method=method)
        if resp.status_code != 401:
            failures.append(f"{method} {rule} -> {resp.status_code}")
    assert not failures, "anonymous request was not refused:\n" + "\n".join(failures)


def test_every_route_outside_the_allowlist_answers_403_for_another_users_jwt(hardened):
    import time

    import jwt as pyjwt

    token = pyjwt.encode(
        {"sub": "u", "aud": "authenticated", "email": "someone.else@example.com",
         "exp": int(time.time()) + 600},
        "inventory-jwt-secret-32-chars-long!",
        algorithm="HS256",
    )
    client = hardened.test_client()
    failures = []
    for rule, method in _routes(hardened):
        if (rule, method) in PUBLIC:
            continue
        url = _PLACEHOLDER.sub("x", rule)
        resp = client.open(url, method=method, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code != 403:
            failures.append(f"{method} {rule} -> {resp.status_code}")
    assert not failures, "another user's JWT was not refused:\n" + "\n".join(failures)
