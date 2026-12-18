"""CORS preflight: PATCH and the X-CSRF-Token header must be allowed.

The dashboard runs on a different origin from the API. It sends PATCH to
/api/applications/<id> and X-CSRF-Token on cookie-authenticated writes. A
browser asks with an OPTIONS preflight first and blocks the real request when
the answer does not list the method or the header.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def client():
    import server

    server.app.config["TESTING"] = True
    with server.app.test_client() as c:
        yield c


def _listed(value):
    return {part.strip().lower() for part in (value or "").split(",") if part.strip()}


def _preflight(client, path, method, headers="content-type"):
    return client.open(
        path,
        method="OPTIONS",
        headers={
            "Origin": "https://dashboard.example.org",
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": headers,
        },
    )


# App-level hook (server.py), blueprints without their own CORS hook.

def test_preflight_allows_patch_on_applications(client):
    resp = _preflight(client, "/api/applications/some-id", "PATCH")
    assert resp.status_code in (200, 204)
    assert "patch" in _listed(resp.headers.get("Access-Control-Allow-Methods"))


def test_preflight_allows_csrf_header_on_set_pin(client):
    resp = _preflight(client, "/api/set-pin", "POST", "content-type,x-csrf-token")
    assert resp.status_code in (200, 204)
    assert "x-csrf-token" in _listed(resp.headers.get("Access-Control-Allow-Headers"))


def test_preflight_keeps_existing_methods_and_headers(client):
    resp = _preflight(client, "/api/applications", "POST", "content-type,authorization")
    methods = _listed(resp.headers.get("Access-Control-Allow-Methods"))
    headers = _listed(resp.headers.get("Access-Control-Allow-Headers"))
    assert {"get", "post", "delete", "options"} <= methods
    assert {"content-type", "authorization"} <= headers


# Vault blueprint sets its own CORS headers.

def test_vault_preflight_allows_patch_and_csrf_header(client):
    resp = _preflight(client, "/api/vault/list", "PATCH", "content-type,x-csrf-token")
    assert resp.status_code in (200, 204)
    assert "patch" in _listed(resp.headers.get("Access-Control-Allow-Methods"))
    assert "x-csrf-token" in _listed(resp.headers.get("Access-Control-Allow-Headers"))


def test_vault_preflight_keeps_existing_methods_and_headers(client):
    resp = _preflight(client, "/api/vault/upload", "POST", "content-type,authorization")
    assert {"get", "post", "delete", "options"} <= _listed(
        resp.headers.get("Access-Control-Allow-Methods"))
    assert {"content-type", "authorization"} <= _listed(
        resp.headers.get("Access-Control-Allow-Headers"))


# Admin blueprint sets its own CORS headers too; keep it in step.

def test_admin_preflight_allows_patch_and_csrf_header(client):
    resp = _preflight(client, "/api/admin/doctor", "GET", "authorization,x-csrf-token")
    assert resp.status_code in (200, 204)
    assert "patch" in _listed(resp.headers.get("Access-Control-Allow-Methods"))
    assert "x-csrf-token" in _listed(resp.headers.get("Access-Control-Allow-Headers"))


def test_preflight_needs_no_auth(client, monkeypatch):
    monkeypatch.setenv("API_SECRET", "s3cret")
    for path in ("/api/applications/some-id", "/api/vault/list", "/api/admin/doctor"):
        resp = _preflight(client, path, "PATCH", "x-csrf-token")
        assert resp.status_code in (200, 204), path
