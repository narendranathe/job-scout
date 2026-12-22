"""Tests for application tracker API endpoints (GET / POST / PATCH / DELETE)."""
import json
import importlib
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def client(tmp_path):
    db_path = str(tmp_path / "test.db")
    from storage.db import init_db
    init_db(db_path)
    import server
    server.DB_PATH = db_path  # patch module-level var directly
    server.app.config["TESTING"] = True
    with server.app.test_client() as c:
        yield c
    importlib.reload(server)  # restore original state


def _seed(client):
    return client.post("/api/applications", json={
        "external_id": "gh-test-1",
        "title": "Senior Data Engineer",
        "company": "Anthropic",
        "url": "https://anthropic.com/job/1",
        "status": "saved",
        "relevance_score": 0.9,
        "salary_min": 250000,
        "salary_max": 350000,
        "location": "Remote",
    })


def test_get_applications_returns_dict(client):
    _seed(client)
    resp = client.get("/api/applications")
    assert resp.status_code == 200
    data = resp.get_json()
    assert "applications" in data
    assert isinstance(data["applications"], list)
    assert len(data["applications"]) == 1
    assert data["applications"][0]["external_id"] == "gh-test-1"


def test_get_applications_excludes_removed_by_default(client):
    _seed(client)
    # Soft-delete the record
    client.delete("/api/applications/gh-test-1")
    resp = client.get("/api/applications")
    assert resp.status_code == 200
    apps = resp.get_json()["applications"]
    assert not any(a["external_id"] == "gh-test-1" for a in apps)


def test_get_applications_status_filter(client):
    _seed(client)
    resp = client.get("/api/applications?status=saved")
    assert resp.status_code == 200
    apps = resp.get_json()["applications"]
    assert all(a["status"] == "saved" for a in apps)


def test_patch_application_status(client):
    _seed(client)
    resp = client.patch("/api/applications/gh-test-1", json={"status": "applied"})
    assert resp.status_code == 200
    result = resp.get_json()
    assert result["status"] == "applied"
    assert result.get("applied_at") is not None


def test_patch_application_notes(client):
    _seed(client)
    resp = client.patch("/api/applications/gh-test-1", json={"notes": "Great role!"})
    assert resp.status_code == 200
    assert resp.get_json()["notes"] == "Great role!"


def test_patch_application_no_valid_fields(client):
    _seed(client)
    resp = client.patch("/api/applications/gh-test-1", json={"bogus_field": "value"})
    assert resp.status_code == 400
    assert "error" in resp.get_json()


def test_patch_application_not_found(client):
    resp = client.patch("/api/applications/nonexistent-id", json={"status": "applied"})
    # Row doesn't exist so UPDATE affects 0 rows; SELECT returns None → 404
    assert resp.status_code == 404


def test_delete_soft_deletes(client):
    _seed(client)
    resp = client.delete("/api/applications/gh-test-1")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body.get("ok") is True
    assert body.get("removed") == "gh-test-1"
    # Verify it's excluded from default GET
    list_resp = client.get("/api/applications")
    apps = list_resp.get_json()["applications"]
    assert not any(a["external_id"] == "gh-test-1" for a in apps)


def test_delete_shows_with_status_filter(client):
    """A soft-deleted record IS visible when ?status=removed is specified."""
    _seed(client)
    client.delete("/api/applications/gh-test-1")
    resp = client.get("/api/applications?status=removed")
    assert resp.status_code == 200
    apps = resp.get_json()["applications"]
    assert any(a["external_id"] == "gh-test-1" for a in apps)


# ---------------------------------------------------------------------------
# Editing an existing row through POST /api/applications
#
# The dashboard sends the whole entry back on every edit, so every notes or
# status change on a saved job goes through the update branch of the POST
# route. These tests use their own database so rows from other tests cannot
# leak in.
# ---------------------------------------------------------------------------

@pytest.fixture
def post_client(tmp_path, monkeypatch):
    db_path = str(tmp_path / "post-edit.db")
    from storage.db import init_db
    init_db(db_path)
    import server
    routes_mod = sys.modules["routes.application_routes"]
    monkeypatch.setattr(routes_mod._config, "DB_PATH", db_path)
    server.app.config["TESTING"] = True
    with server.app.test_client() as c:
        yield c, db_path


def _row(db_path, ext_id="edit-1"):
    from storage.db import get_conn
    conn = get_conn(db_path)
    try:
        return dict(conn.execute(
            "SELECT * FROM applications WHERE external_id = ?", (ext_id,)
        ).fetchone())
    finally:
        conn.close()


def _create(c, **extra):
    body = {
        "external_id": "edit-1", "title": "Data Engineer", "company": "Acme",
        "url": "https://example.com/1", "status": "saved",
    }
    body.update(extra)
    resp = c.post("/api/applications", json=body)
    assert resp.status_code == 200
    return resp


def test_post_notes_on_existing_row_returns_200_and_stores_notes(post_client):
    c, db_path = post_client
    _create(c)
    resp = c.post("/api/applications", json={
        "external_id": "edit-1", "status": "saved", "notes": "call on Friday",
    })
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "updated"
    row = _row(db_path)
    assert row["notes"] == "call on Friday"
    assert row["status"] == "saved"


def test_post_status_interview_after_notes_keeps_notes(post_client):
    c, db_path = post_client
    _create(c)
    assert c.post("/api/applications", json={
        "external_id": "edit-1", "notes": "recruiter replied",
    }).status_code == 200
    resp = c.post("/api/applications", json={
        "external_id": "edit-1", "status": "interview",
    })
    assert resp.status_code == 200
    row = _row(db_path)
    assert row["status"] == "interview"
    assert row["notes"] == "recruiter replied"
    assert row["applied_at"] is None


def test_post_without_status_keeps_existing_status(post_client):
    c, db_path = post_client
    _create(c, status="applied")
    resp = c.post("/api/applications", json={
        "external_id": "edit-1", "notes": "sent a follow up",
    })
    assert resp.status_code == 200
    row = _row(db_path)
    assert row["status"] == "applied"
    assert row["notes"] == "sent a follow up"


def test_applied_at_is_set_when_status_first_becomes_applied(post_client):
    c, db_path = post_client
    _create(c)
    assert _row(db_path)["applied_at"] is None
    resp = c.post("/api/applications", json={
        "external_id": "edit-1", "status": "applied",
    })
    assert resp.status_code == 200
    assert _row(db_path)["applied_at"] is not None


def test_applied_at_is_kept_on_later_edits(post_client):
    c, db_path = post_client
    _create(c)
    c.post("/api/applications", json={"external_id": "edit-1", "status": "applied"})
    first = _row(db_path)["applied_at"]
    assert first

    # Posting "applied" again, adding notes, or moving on must not move it.
    c.post("/api/applications", json={
        "external_id": "edit-1", "status": "applied", "notes": "n1",
    })
    assert _row(db_path)["applied_at"] == first
    c.post("/api/applications", json={"external_id": "edit-1", "status": "interview"})
    assert _row(db_path)["applied_at"] == first
    c.post("/api/applications", json={"external_id": "edit-1", "status": "offer"})
    row = _row(db_path)
    assert row["applied_at"] == first
    assert row["status"] == "offer"


def test_new_row_posted_as_applied_gets_applied_at(post_client):
    c, db_path = post_client
    _create(c, status="applied")
    assert _row(db_path)["applied_at"] is not None


def test_existing_applied_row_without_applied_at_gets_one(post_client):
    c, db_path = post_client
    _create(c, status="applied")
    from storage.db import get_conn
    conn = get_conn(db_path)
    conn.execute("UPDATE applications SET applied_at = NULL WHERE external_id = 'edit-1'")
    conn.commit()
    conn.close()
    c.post("/api/applications", json={"external_id": "edit-1", "status": "applied"})
    assert _row(db_path)["applied_at"] is not None


# Workday ids are built from the posting path, so they contain slashes. The
# dashboard sends them percent-encoded; the server decodes the path before
# routing, so the id routes must accept a slash.

WORKDAY_ID = "workday-acme-/job/Austin-TX/Senior-Engineer_R-1042"


def _seed_workday(client):
    return client.post("/api/applications", json={
        "external_id": WORKDAY_ID, "title": "Senior Engineer", "company": "Acme",
        "status": "saved",
    })


def test_patch_application_with_slashes_in_the_id(client):
    from urllib.parse import quote

    assert _seed_workday(client).status_code == 200
    resp = client.patch(f"/api/applications/{quote(WORKDAY_ID, safe='')}", json={"status": "applied"})
    assert resp.status_code == 200
    assert resp.get_json()["external_id"] == WORKDAY_ID
    assert resp.get_json()["status"] == "applied"


def test_delete_application_with_slashes_in_the_id(client):
    from urllib.parse import quote

    assert _seed_workday(client).status_code == 200
    resp = client.delete(f"/api/applications/{quote(WORKDAY_ID, safe='')}")
    assert resp.status_code == 200
    assert resp.get_json()["removed"] == WORKDAY_ID
    apps = client.get("/api/applications").get_json()["applications"]
    assert not any(a["external_id"] == WORKDAY_ID for a in apps)


def test_id_with_a_literal_percent_round_trips(client):
    """Some stored ids already contain "%20"; encoding turns it into "%2520"."""
    from urllib.parse import quote

    ext_id = "ab-Superhuman%20Platform%20Inc-18537659"
    client.post("/api/applications", json={"external_id": ext_id, "title": "T", "company": "C"})
    resp = client.patch(f"/api/applications/{quote(ext_id, safe='')}", json={"notes": "n"})
    assert resp.status_code == 200
    assert resp.get_json()["external_id"] == ext_id


def test_export_and_company_routes_still_win_over_the_id_route(client):
    _seed(client)
    assert client.get("/api/applications/export").status_code == 200
    resp = client.get("/api/applications/company/Anthropic")
    assert resp.status_code == 200
