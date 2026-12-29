"""The owner gate: one auth function shared by every protected route.

Credentials it accepts, in order: OPTIONS, open development mode (no
API_SECRET and no SUPABASE_JWT_SECRET), the API_SECRET Bearer token, a signed
session cookie with a CSRF header, and a Supabase JWT whose email is in
OWNER_EMAIL. Missing or bad credentials answer 401; a valid JWT for someone
else answers 403.
"""
import os
import sqlite3
import sys
import time

import jwt as pyjwt
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

API_SECRET = "gate-api-secret"
JWT_SECRET = "gate-jwt-secret-32-chars-minimum!"
OWNER = "owner@example.com"
OTHER = "someone.else@example.com"


def _jwt(email=OWNER, secret=JWT_SECRET, aud="authenticated", exp_offset=3600, sub="user-1"):
    claims = {"sub": sub, "aud": aud, "exp": int(time.time()) + exp_offset}
    if email is not None:
        claims["email"] = email
    return pyjwt.encode(claims, secret, algorithm="HS256")


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    from storage.db import init_db

    path = str(tmp_path / "gate.db")
    init_db(path)
    import core.config as cfg
    import routes.admin_routes as admin
    import routes.vault_routes as vault

    monkeypatch.setattr(cfg, "DB_PATH", path)
    # These two read their own module-level path, fixed when they were imported.
    monkeypatch.setattr(admin, "DB_PATH", path)
    monkeypatch.setattr(vault, "DB_PATH", path)
    return path


@pytest.fixture
def client(db_path, monkeypatch):
    """Hardened setup: API secret, JWT secret and an owner address are all set."""
    monkeypatch.setenv("API_SECRET", API_SECRET)
    monkeypatch.setenv("SUPABASE_JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("OWNER_EMAIL", OWNER)
    import server

    server.app.config["TESTING"] = True
    with server.app.test_client() as c:
        yield c


# One safe read per protected area: tracker, resume versions, admin, scrape
# status, vault, profile.
PROTECTED_READS = [
    "/api/applications",
    "/api/applications/export",
    "/api/resume/versions",
    "/api/admin/doctor",
    "/api/scrape/status",
    "/api/vault/list",
    "/api/profile",
]


@pytest.mark.parametrize("path", PROTECTED_READS)
def test_no_credentials_gets_401(client, path):
    assert client.get(path).status_code == 401


@pytest.mark.parametrize("path", PROTECTED_READS)
def test_wrong_secret_gets_401(client, path):
    assert client.get(path, headers=_bearer("not-the-secret")).status_code == 401


@pytest.mark.parametrize("path", PROTECTED_READS)
def test_api_secret_bearer_passes(client, path):
    assert client.get(path, headers=_bearer(API_SECRET)).status_code == 200


@pytest.mark.parametrize("path", PROTECTED_READS)
def test_owner_jwt_passes(client, path):
    assert client.get(path, headers=_bearer(_jwt())).status_code == 200


@pytest.mark.parametrize("path", PROTECTED_READS)
def test_other_users_jwt_gets_403(client, path):
    resp = client.get(path, headers=_bearer(_jwt(email=OTHER)))
    assert resp.status_code == 403


def test_bearer_scheme_is_case_insensitive(client):
    resp = client.get("/api/applications", headers={"Authorization": f"bearer {API_SECRET}"})
    assert resp.status_code == 200


def test_basic_scheme_and_empty_token_get_401(client):
    assert client.get("/api/applications", headers={"Authorization": f"Basic {API_SECRET}"}).status_code == 401
    assert client.get("/api/applications", headers={"Authorization": "Bearer "}).status_code == 401


# A browser can only show "sign in with the owner account" if it can read the
# 401 and 403 answers, so they must carry the CORS headers too.
@pytest.mark.parametrize("path", PROTECTED_READS)
def test_refusals_carry_cors_headers(client, path):
    origin = {"Origin": "https://dashboard.example.org"}
    denied = client.get(path, headers=origin)
    assert denied.status_code == 401
    assert denied.headers.get("Access-Control-Allow-Origin") in ("*", origin["Origin"])
    forbidden = client.get(path, headers={**origin, **_bearer(_jwt(email=OTHER))})
    assert forbidden.status_code == 403
    assert forbidden.headers.get("Access-Control-Allow-Origin") in ("*", origin["Origin"])


# --- JWT validity -----------------------------------------------------------


def test_expired_jwt_gets_401(client):
    resp = client.get("/api/applications", headers=_bearer(_jwt(exp_offset=-30)))
    assert resp.status_code == 401


def test_jwt_signed_with_another_secret_gets_401(client):
    resp = client.get("/api/applications", headers=_bearer(_jwt(secret="x" * 40)))
    assert resp.status_code == 401


def test_jwt_with_wrong_audience_gets_401(client):
    resp = client.get("/api/applications", headers=_bearer(_jwt(aud="anon")))
    assert resp.status_code == 401


def test_jwt_without_expiry_gets_401(client):
    token = pyjwt.encode(
        {"sub": "u", "aud": "authenticated", "email": OWNER}, JWT_SECRET, algorithm="HS256"
    )
    assert client.get("/api/applications", headers=_bearer(token)).status_code == 401


def test_unsigned_jwt_gets_401(client):
    token = pyjwt.encode(
        {"sub": "u", "aud": "authenticated", "email": OWNER, "exp": int(time.time()) + 600},
        key=None,
        algorithm="none",
    )
    assert client.get("/api/applications", headers=_bearer(token)).status_code == 401


def test_jwt_without_email_claim_is_not_the_owner(client):
    resp = client.get("/api/applications", headers=_bearer(_jwt(email=None)))
    assert resp.status_code == 403


# --- OWNER_EMAIL matching ---------------------------------------------------


def test_owner_email_match_ignores_case_and_spaces(client, monkeypatch):
    monkeypatch.setenv("OWNER_EMAIL", f"  {OWNER.upper()} ")
    assert client.get("/api/applications", headers=_bearer(_jwt())).status_code == 200
    assert client.get("/api/applications", headers=_bearer(_jwt(email=OWNER.upper()))).status_code == 200


def test_owner_email_accepts_a_comma_separated_list(client, monkeypatch):
    monkeypatch.setenv("OWNER_EMAIL", f"first@example.com, {OWNER} ,,")
    assert client.get("/api/applications", headers=_bearer(_jwt())).status_code == 200
    assert client.get("/api/applications", headers=_bearer(_jwt(email="first@example.com"))).status_code == 200
    assert client.get("/api/applications", headers=_bearer(_jwt(email=OTHER))).status_code == 403


def test_owner_email_is_an_exact_match_not_a_substring(client):
    for email in (f"x{OWNER}", f"{OWNER}.evil.test", "example.com"):
        resp = client.get("/api/applications", headers=_bearer(_jwt(email=email)))
        assert resp.status_code == 403, email


def test_blank_owner_email_counts_as_unset(client, monkeypatch):
    monkeypatch.setenv("OWNER_EMAIL", "  ,  ")
    assert client.get("/api/applications", headers=_bearer(_jwt(email=OTHER))).status_code == 200


def test_without_owner_email_any_valid_jwt_passes(client, monkeypatch):
    monkeypatch.delenv("OWNER_EMAIL", raising=False)
    assert client.get("/api/applications", headers=_bearer(_jwt(email=OTHER))).status_code == 200
    # An invalid token still fails.
    assert client.get("/api/applications", headers=_bearer(_jwt(secret="y" * 40))).status_code == 401


# --- modes ------------------------------------------------------------------


def test_open_dev_mode_without_any_secret(db_path):
    import server

    with server.app.test_client() as c:
        assert c.get("/api/applications").status_code == 200
        assert c.get("/api/admin/doctor").status_code == 200
        assert c.get("/api/resume/versions").status_code == 200


def test_jwt_secret_alone_closes_dev_mode(db_path, monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", JWT_SECRET)
    import server

    with server.app.test_client() as c:
        assert c.get("/api/applications").status_code == 401
        assert c.get("/api/applications", headers=_bearer(_jwt())).status_code == 200


def test_api_secret_alone_without_jwt_secret(db_path, monkeypatch):
    monkeypatch.setenv("API_SECRET", API_SECRET)
    import server

    with server.app.test_client() as c:
        assert c.get("/api/applications").status_code == 401
        # A JWT cannot be checked without a secret, so it is just a wrong token.
        assert c.get("/api/applications", headers=_bearer(_jwt())).status_code == 401
        assert c.get("/api/applications", headers=_bearer(API_SECRET)).status_code == 200


def test_preflight_needs_no_credentials(client):
    for path in ("/api/applications", "/api/applications/some-id", "/api/resume/versions",
                 "/api/admin/doctor", "/api/scrape", "/api/vault/upload", "/api/set-pin"):
        resp = client.open(path, method="OPTIONS", headers={
            "Origin": "https://dashboard.example.org",
            "Access-Control-Request-Method": "POST",
        })
        assert resp.status_code in (200, 204), path


# --- session cookie + CSRF --------------------------------------------------


def _cookie_client(client):
    from routes._auth import SESSION_COOKIE_NAME, issue_session

    cookie, csrf = issue_session()
    client.set_cookie(SESSION_COOKIE_NAME, cookie)
    return csrf


def test_session_cookie_allows_reads_without_csrf(client):
    _cookie_client(client)
    assert client.get("/api/applications").status_code == 200


def test_session_cookie_write_needs_matching_csrf(client):
    csrf = _cookie_client(client)
    body = {"external_id": "job-1", "title": "Engineer", "company": "Acme"}
    assert client.post("/api/applications", json=body).status_code == 403
    assert client.post("/api/applications", json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post("/api/applications", json=body, headers={"X-CSRF-Token": csrf}).status_code == 200


def test_tampered_cookie_gets_401(client):
    from routes._auth import SESSION_COOKIE_NAME

    client.set_cookie(SESSION_COOKIE_NAME, "not-a-real-session")
    assert client.get("/api/applications").status_code == 401


def test_valid_jwt_still_passes_next_to_a_cookie_without_csrf(client):
    _cookie_client(client)
    body = {"external_id": "job-1", "title": "Engineer", "company": "Acme"}
    resp = client.post("/api/applications", json=body, headers=_bearer(_jwt()))
    assert resp.status_code == 200


# --- Bearer origin rule is kept ---------------------------------------------


def test_api_secret_bearer_from_unlisted_browser_origin_is_refused(client, monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://dashboard.example.org")
    body = {"external_id": "job-1", "title": "Engineer", "company": "Acme"}
    bad = client.post("/api/applications", json=body,
                      headers={**_bearer(API_SECRET), "Origin": "https://evil.example.net"})
    assert bad.status_code == 403
    good = client.post("/api/applications", json=body,
                       headers={**_bearer(API_SECRET), "Origin": "https://dashboard.example.org"})
    assert good.status_code == 200


# --- writes: denied requests change nothing ---------------------------------


def _count(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def test_denied_save_writes_nothing(client, db_path):
    body = {"external_id": "job-9", "title": "Engineer", "company": "Acme"}
    assert client.post("/api/applications", json=body).status_code == 401
    assert client.post("/api/applications", json=body, headers=_bearer(_jwt(email=OTHER))).status_code == 403
    assert _count(db_path, "applications") == 0
    assert client.post("/api/applications", json=body, headers=_bearer(_jwt())).status_code == 200
    assert _count(db_path, "applications") == 1


def test_denied_delete_and_patch_change_nothing(client, db_path):
    body = {"external_id": "job-9", "title": "Engineer", "company": "Acme"}
    client.post("/api/applications", json=body, headers=_bearer(API_SECRET))
    assert client.delete("/api/applications/job-9").status_code == 401
    assert client.patch("/api/applications/job-9", json={"status": "applied"}).status_code == 401
    assert client.delete("/api/applications/job-9", headers=_bearer(_jwt(email=OTHER))).status_code == 403
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT status FROM applications WHERE external_id='job-9'").fetchone()[0] == "saved"
    finally:
        conn.close()


def test_resume_text_and_pin_routes_are_gated(client):
    assert client.post("/api/resume", json={"resume_text": "python sql"}).status_code == 401
    assert client.post("/api/verify-pin", json={"pin": "1234"}).status_code == 401
    assert client.post("/api/set-pin", json={"pin": "1234"}).status_code == 401
    assert client.post("/api/resume", json={"resume_text": "python sql"},
                       headers=_bearer(_jwt(email=OTHER))).status_code == 403
    assert client.post("/api/resume", json={"resume_text": "python sql"},
                       headers=_bearer(_jwt())).status_code == 200
    assert client.post("/api/verify-pin", json={"pin": "1234"}, headers=_bearer(_jwt())).status_code == 200


def test_resume_version_writes_are_gated(client):
    body = {"version_key": "v1", "display_name": "V1", "resume_text": "python"}
    assert client.post("/api/resume/versions", json=body).status_code == 401
    assert client.post("/api/resume/versions", json=body, headers=_bearer(_jwt(email=OTHER))).status_code == 403
    assert client.delete("/api/resume/versions/v1").status_code == 401
    assert client.get("/api/resume/versions/v1").status_code == 401
    assert client.get("/api/resume/versions/compare?a=x&b=y").status_code == 401
    assert client.post("/api/resume/versions", json=body, headers=_bearer(_jwt())).status_code == 200


# --- admin routes accept the owner JWT --------------------------------------


def test_admin_routes_accept_the_owner_jwt(client):
    assert client.get("/api/admin/doctor", headers=_bearer(_jwt())).status_code == 200
    assert client.post("/api/admin/purge-stale", json={"hours": 99999}, headers=_bearer(_jwt())).status_code in (200, 409)
    assert client.post("/api/admin/reset-onboarding", headers=_bearer(_jwt())).status_code == 200


def test_admin_routes_refuse_other_users_and_anonymous(client):
    for path in ("/api/admin/purge-stale", "/api/admin/clear-cache", "/api/admin/reextract-skills",
                 "/api/admin/vault-reindex", "/api/admin/reset-onboarding"):
        assert client.post(path).status_code == 401, path
        assert client.post(path, headers=_bearer(_jwt(email=OTHER))).status_code == 403, path


def test_scrape_trigger_accepts_the_owner_jwt_and_refuses_others(client, monkeypatch):
    from core import scrape_loop

    started = []
    monkeypatch.setattr(scrape_loop, "run_scrape_async", lambda *a, **k: started.append(a))
    assert client.post("/api/scrape").status_code == 401
    assert client.post("/api/scrape", headers=_bearer(_jwt(email=OTHER))).status_code == 403
    assert started == []
    resp = client.post("/api/scrape", headers=_bearer(_jwt()))
    assert resp.status_code in (202, 409)


def test_vault_parse_filename_stays_public(client):
    resp = client.post("/api/vault/parse-filename", json={"filename": "Resume_Acme_Data.pdf"})
    assert resp.status_code != 401 and resp.status_code != 403


# --- profile rows -----------------------------------------------------------


def test_profile_row_follows_the_credential(client):
    """A JWT caller reads their own profile row; the API secret and the cookie
    use the single shared row."""
    client.post("/api/profile", json={"min_total_comp": 111000}, headers=_bearer(API_SECRET))
    shared = client.get("/api/profile", headers=_bearer(API_SECRET)).get_json()
    assert shared["min_total_comp"] == 111000
    jwt_row = client.get("/api/profile", headers=_bearer(_jwt(sub="owner-sub"))).get_json()
    assert jwt_row["min_total_comp"] != 111000


# --- doctor warning ---------------------------------------------------------


def _owner_check(client, headers):
    data = client.get("/api/admin/doctor", headers=headers).get_json()
    return next(c for c in data["checks"] if c["name"] == "owner_email")


def test_doctor_warns_when_owner_email_is_unset(client, monkeypatch):
    monkeypatch.delenv("OWNER_EMAIL", raising=False)
    check = _owner_check(client, _bearer(API_SECRET))
    assert check["status"] == "warn"
    assert "OWNER_EMAIL" in check["detail"]
    assert "not set" in check["detail"]


def test_doctor_passes_when_owner_email_is_set(client):
    check = _owner_check(client, _bearer(API_SECRET))
    assert check["status"] == "pass"
    # The address itself is not echoed back.
    assert OWNER not in check["detail"]


def test_doctor_owner_check_is_not_applicable_without_jwt_sign_in(client, monkeypatch):
    monkeypatch.delenv("OWNER_EMAIL", raising=False)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    check = _owner_check(client, _bearer(API_SECRET))
    assert check["status"] == "pass"


# --- the gate function itself -----------------------------------------------


def test_gate_returns_a_body_and_status_pair(monkeypatch):
    from flask import Flask, request

    from routes._auth import require_owner

    monkeypatch.setenv("API_SECRET", API_SECRET)
    app = Flask(__name__)
    with app.test_request_context("/x", headers=_bearer("nope")):
        body, status = require_owner(request)
        assert status == 401 and body["error"] == "unauthorized"
    with app.test_request_context("/x", headers=_bearer(API_SECRET)):
        assert require_owner(request) is None


def test_gate_records_the_caller_identity(monkeypatch):
    import flask
    from flask import Flask, request

    from routes._auth import require_owner

    monkeypatch.setenv("SUPABASE_JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("OWNER_EMAIL", OWNER)
    app = Flask(__name__)
    with app.test_request_context("/x", headers=_bearer(_jwt(sub="abc"))):
        assert require_owner(request) is None
        assert flask.g.user_id == "abc"
        assert flask.g.email == OWNER
        assert flask.g.auth_method == "jwt"
