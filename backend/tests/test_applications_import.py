"""POST /api/applications/import: restore the tracker from the browser's copy.

The free host resets its database often, so the dashboard sends its saved
rows back. The rules under test:

* a row the server lacks is inserted with the client's own timestamps
* a row the server has is changed only by a strictly newer client row
* a removed row is never brought back by an older client row
* bad rows are reported and the good rows still import
* the whole import is one transaction, capped in rows and in bytes
* the owner gate protects the route like the rest of the blueprint

All data here is made up.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

API_SECRET = "import-test-secret"


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


NOW = datetime.now(timezone.utc)
LONG_AGO = _iso(NOW - timedelta(days=400))
YESTERDAY = _iso(NOW - timedelta(days=1))
TOMORROW = _iso(NOW + timedelta(days=1))


@pytest.fixture
def make_db(tmp_path):
    from storage.db import init_db

    def _make(name):
        path = str(tmp_path / f"{name}.db")
        init_db(path)
        return path

    return _make


@pytest.fixture
def api(monkeypatch):
    """A test client plus a function that points the routes at one database."""
    import server

    routes_mod = sys.modules["routes.application_routes"]
    server.app.config["TESTING"] = True

    def use(db_path):
        monkeypatch.setattr(routes_mod._config, "DB_PATH", db_path)

    with server.app.test_client() as client:
        yield client, use


def _row(ext_id="job-1", **extra):
    base = {
        "external_id": ext_id,
        "title": "Data Engineer",
        "company": "Acme Labs",
        "url": f"https://example.com/{ext_id}",
        "status": "saved",
        "relevance_score": 0.5,
        "salary_min": 100000,
        "salary_max": 150000,
        "location": "Remote",
        "notes": "",
        "resume_version": "",
        "saved_at": YESTERDAY,
        "applied_at": None,
        "updated_at": YESTERDAY,
    }
    base.update(extra)
    return base


def _import(client, payload, **kwargs):
    return client.post("/api/applications/import", json=payload, **kwargs)


def _db_rows(db_path):
    from storage.db import get_conn

    conn = get_conn(db_path)
    try:
        return {
            r["external_id"]: dict(r)
            for r in conn.execute("SELECT * FROM applications").fetchall()
        }
    finally:
        conn.close()


def _seed_server_row(db_path, **fields):
    """Put a row straight into the database, with the exact timestamps given."""
    from storage.db import get_conn

    row = _row(**fields)
    conn = get_conn(db_path)
    conn.execute(
        """INSERT INTO applications
           (external_id, title, company, url, status, relevance_score, salary_min,
            salary_max, location, notes, resume_version, saved_at, applied_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (row["external_id"], row["title"], row["company"], row["url"], row["status"],
         row["relevance_score"], row["salary_min"], row["salary_max"], row["location"],
         row["notes"], row["resume_version"], row["saved_at"], row["applied_at"],
         row["updated_at"]),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Restore into an empty database
# ---------------------------------------------------------------------------

def test_export_from_one_database_imports_into_an_empty_one_unchanged(api, make_db):
    client, use = api
    db_a, db_b = make_db("a"), make_db("b")

    use(db_a)
    for n in range(1, 5):
        assert client.post("/api/applications", json={
            "external_id": f"job-{n}", "title": f"Role {n}", "company": f"Company {n}",
            "url": f"https://example.com/{n}", "status": "saved",
            "relevance_score": 0.1 * n, "salary_min": 1000 * n, "salary_max": 2000 * n,
            "location": "Remote",
        }).status_code == 200
    # Edits move updated_at, so the export order differs from the creation order.
    assert client.post("/api/applications", json={
        "external_id": "job-2", "status": "applied", "notes": "sent on Monday",
        "resume_version": "_DE",
    }).status_code == 200
    assert client.patch("/api/applications/job-1", json={"status": "interview"}).status_code == 200
    from storage.db import get_conn
    conn = get_conn(db_a)
    conn.execute("UPDATE applications SET content_hash = 'abc123' WHERE external_id = 'job-2'")
    conn.commit()
    conn.close()

    exported = client.get("/api/applications/export").get_json()
    assert len(exported) == 4

    use(db_b)
    resp = _import(client, exported)
    assert resp.status_code == 200
    assert resp.get_json() == {"inserted": 4, "updated": 0, "skipped": 0, "errors": []}

    assert _db_rows(db_b) == _db_rows(db_a)
    assert client.get("/api/applications/export").get_json() == exported


def test_restore_keeps_the_clients_own_timestamps(api, make_db):
    client, use = api
    db = make_db("restore")
    use(db)
    saved, applied, updated = "2026-03-01T09:30:00.123Z", "2026-03-05T10:00:00Z", "2026-03-06T11:15:30+00:00"
    resp = _import(client, [_row("job-ts", status="applied", saved_at=saved,
                                 applied_at=applied, updated_at=updated)])
    assert resp.get_json()["inserted"] == 1
    row = _db_rows(db)["job-ts"]
    assert datetime.fromisoformat(row["saved_at"]) == datetime(2026, 3, 1, 9, 30, 0, 123000, tzinfo=timezone.utc)
    assert datetime.fromisoformat(row["applied_at"]) == datetime(2026, 3, 5, 10, 0, 0, tzinfo=timezone.utc)
    assert datetime.fromisoformat(row["updated_at"]) == datetime(2026, 3, 6, 11, 15, 30, tzinfo=timezone.utc)


def test_restore_keeps_every_field(api, make_db):
    client, use = api
    db = make_db("fields")
    use(db)
    _import(client, [_row("job-all", status="offer", relevance_score=0.87, salary_min=120000,
                          salary_max=180000, location="Austin, TX", notes="strong fit",
                          resume_version="_ML", applied_at=YESTERDAY, content_hash="hash-9")])
    row = _db_rows(db)["job-all"]
    assert (row["title"], row["company"], row["status"]) == ("Data Engineer", "Acme Labs", "offer")
    assert (row["relevance_score"], row["salary_min"], row["salary_max"]) == (0.87, 120000, 180000)
    assert (row["location"], row["notes"], row["resume_version"]) == ("Austin, TX", "strong fit", "_ML")
    assert row["content_hash"] == "hash-9"
    assert row["url"] == "https://example.com/job-all"


def test_bare_list_and_wrapped_list_are_both_accepted(api, make_db):
    client, use = api
    db = make_db("shapes")
    use(db)
    bare = _import(client, [_row("bare-1"), _row("bare-2")])
    wrapped = _import(client, {"applications": [_row("wrapped-1")]})
    assert bare.status_code == 200 and bare.get_json()["inserted"] == 2
    assert wrapped.status_code == 200 and wrapped.get_json()["inserted"] == 1
    assert set(_db_rows(db)) == {"bare-1", "bare-2", "wrapped-1"}


def test_empty_list_is_fine(api, make_db):
    client, use = api
    use(make_db("empty"))
    resp = _import(client, [])
    assert resp.status_code == 200
    assert resp.get_json() == {"inserted": 0, "updated": 0, "skipped": 0, "errors": []}


def test_a_body_that_is_not_a_list_is_refused(api, make_db):
    client, use = api
    use(make_db("shape-bad"))
    assert _import(client, {"applications": "nope"}).status_code == 400
    assert _import(client, {"something": []}).status_code == 400
    assert _import(client, "text").status_code == 400
    bad_json = client.post("/api/applications/import", data="{not json",
                           content_type="application/json")
    assert bad_json.status_code == 400


# ---------------------------------------------------------------------------
# Newer wins
# ---------------------------------------------------------------------------

def test_older_client_row_does_not_overwrite_a_newer_server_row(api, make_db):
    client, use = api
    db = make_db("older")
    use(db)
    _seed_server_row(db, status="applied", notes="server note", resume_version="_DE",
                     applied_at=YESTERDAY, updated_at=YESTERDAY)
    resp = _import(client, [_row(status="interview", notes="old note", resume_version="_SWE",
                                 updated_at=LONG_AGO)])
    assert resp.get_json() == {"inserted": 0, "updated": 0, "skipped": 1, "errors": []}
    row = _db_rows(db)["job-1"]
    assert (row["status"], row["notes"], row["resume_version"]) == ("applied", "server note", "_DE")
    assert row["updated_at"] == YESTERDAY


def test_equal_timestamps_do_not_overwrite(api, make_db):
    client, use = api
    db = make_db("equal")
    use(db)
    _seed_server_row(db, status="saved", notes="server note", updated_at=YESTERDAY)
    resp = _import(client, [_row(status="offer", notes="same moment", updated_at=YESTERDAY)])
    assert resp.get_json()["skipped"] == 1
    assert _db_rows(db)["job-1"]["notes"] == "server note"


def test_newer_client_row_updates_the_server_row(api, make_db):
    client, use = api
    db = make_db("newer")
    use(db)
    _seed_server_row(db, status="saved", notes="", title="Server Title", updated_at=YESTERDAY)
    resp = _import(client, [_row(status="applied", notes="called back", resume_version="_AI",
                                 title="Client Title", applied_at=TOMORROW, updated_at=TOMORROW)])
    assert resp.get_json() == {"inserted": 0, "updated": 1, "skipped": 0, "errors": []}
    row = _db_rows(db)["job-1"]
    assert row["status"] == "applied"
    assert row["notes"] == "called back"
    assert row["resume_version"] == "_AI"
    assert datetime.fromisoformat(row["applied_at"]) == datetime.fromisoformat(TOMORROW)
    assert datetime.fromisoformat(row["updated_at"]) == datetime.fromisoformat(TOMORROW)
    # Only the five tracked fields move; the descriptive fields stay as stored.
    assert row["title"] == "Server Title"
    assert row["saved_at"] == YESTERDAY


def test_newer_row_without_applied_at_keeps_the_server_applied_at(api, make_db):
    client, use = api
    db = make_db("applied-kept")
    use(db)
    _seed_server_row(db, status="applied", applied_at=YESTERDAY, updated_at=YESTERDAY)
    _import(client, [_row(status="interview", applied_at=None, updated_at=TOMORROW)])
    row = _db_rows(db)["job-1"]
    assert row["status"] == "interview"
    assert row["applied_at"] == YESTERDAY


def test_a_client_row_with_a_bad_updated_at_cannot_overwrite_a_server_row(api, make_db):
    client, use = api
    db = make_db("bad-ts-existing")
    use(db)
    _seed_server_row(db, notes="kept", updated_at=YESTERDAY)
    resp = _import(client, [_row(notes="from a broken row", updated_at="not a date")])
    assert resp.get_json()["skipped"] == 1
    assert _db_rows(db)["job-1"]["notes"] == "kept"


def test_removed_server_row_is_not_resurrected_by_an_older_client_row(api, make_db):
    client, use = api
    db = make_db("removed-old")
    use(db)
    _seed_server_row(db, status="removed", updated_at=YESTERDAY)
    resp = _import(client, [_row(status="applied", updated_at=LONG_AGO)])
    assert resp.get_json() == {"inserted": 0, "updated": 0, "skipped": 1, "errors": []}
    assert _db_rows(db)["job-1"]["status"] == "removed"
    # And it stays out of the list the dashboard reads.
    assert client.get("/api/applications").get_json()["applications"] == []


def test_removed_server_row_is_revived_by_a_newer_client_row(api, make_db):
    client, use = api
    db = make_db("removed-new")
    use(db)
    _seed_server_row(db, status="removed", updated_at=YESTERDAY)
    resp = _import(client, [_row(status="applied", notes="saved again", updated_at=TOMORROW)])
    assert resp.get_json()["updated"] == 1
    row = _db_rows(db)["job-1"]
    assert row["status"] == "applied"
    assert row["notes"] == "saved again"
    listed = client.get("/api/applications").get_json()["applications"]
    assert [a["external_id"] for a in listed] == ["job-1"]


def test_a_removed_client_row_is_skipped_and_never_inserted(api, make_db):
    client, use = api
    db = make_db("removed-client")
    use(db)
    resp = _import(client, [_row("gone", status="removed"), _row("kept")])
    assert resp.get_json() == {"inserted": 1, "updated": 0, "skipped": 1, "errors": []}
    assert set(_db_rows(db)) == {"kept"}


def test_a_removed_client_row_does_not_remove_a_live_server_row(api, make_db):
    client, use = api
    db = make_db("removed-client-live")
    use(db)
    _seed_server_row(db, status="applied", updated_at=YESTERDAY)
    resp = _import(client, [_row(status="removed", updated_at=TOMORROW)])
    assert resp.get_json()["skipped"] == 1
    assert _db_rows(db)["job-1"]["status"] == "applied"


# ---------------------------------------------------------------------------
# Bad rows
# ---------------------------------------------------------------------------

def test_invalid_rows_are_reported_and_valid_rows_still_import(api, make_db):
    client, use = api
    db = make_db("mixed")
    use(db)
    rows = [
        _row("good-1"),
        {"title": "No id", "company": "Acme Labs"},
        _row(None),
        _row(12345),
        _row("x" * 201),
        _row("bad-status", status="archived"),
        _row("bad-text", title=["not", "text"]),
        "just a string",
        _row("good-2"),
    ]
    resp = _import(client, rows)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["inserted"] == 2
    assert body["updated"] == 0
    assert body["skipped"] == 7
    assert len(body["errors"]) == 7
    by_id = {e["external_id"]: e["reason"] for e in body["errors"] if e["external_id"] is not None}
    no_id = [e["reason"] for e in body["errors"] if e["external_id"] is None]
    # A missing id, a null id, a number for an id, and a row that is not an object.
    assert len(no_id) == 4
    assert any("external_id" in reason for reason in no_id)
    assert "too long" in by_id["x" * 200]
    assert "status" in by_id["bad-status"]
    assert "title" in by_id["bad-text"]
    assert set(_db_rows(db)) == {"good-1", "good-2"}


def test_error_list_is_capped_at_twenty(api, make_db):
    client, use = api
    use(make_db("errors-cap"))
    resp = _import(client, [{"title": f"no id {n}"} for n in range(30)] + [_row("fine")])
    body = resp.get_json()
    assert body["inserted"] == 1
    assert body["skipped"] == 30
    assert len(body["errors"]) == 20


def test_invalid_timestamps_fall_back_to_now(api, make_db):
    client, use = api
    db = make_db("bad-ts")
    use(db)
    before = datetime.now(timezone.utc) - timedelta(seconds=5)
    resp = _import(client, [_row("job-bad-ts", status="applied", saved_at="yesterday-ish",
                                 applied_at="soon", updated_at="12/25/2026")])
    assert resp.get_json()["inserted"] == 1
    row = _db_rows(db)["job-bad-ts"]
    for field in ("saved_at", "applied_at", "updated_at"):
        stamp = datetime.fromisoformat(row[field])
        assert stamp.tzinfo is not None
        assert before <= stamp <= datetime.now(timezone.utc) + timedelta(seconds=5)


def test_missing_timestamps_fall_back_to_now_and_applied_at_stays_empty(api, make_db):
    client, use = api
    db = make_db("no-ts")
    use(db)
    row_in = _row("job-no-ts")
    for key in ("saved_at", "applied_at", "updated_at"):
        row_in.pop(key)
    assert _import(client, [row_in]).get_json()["inserted"] == 1
    row = _db_rows(db)["job-no-ts"]
    assert datetime.fromisoformat(row["saved_at"]).tzinfo is not None
    assert datetime.fromisoformat(row["updated_at"]).tzinfo is not None
    assert row["applied_at"] is None


def test_long_text_is_cut_to_a_limit_and_numbers_are_made_safe(api, make_db):
    client, use = api
    db = make_db("caps")
    use(db)
    resp = _import(client, [_row("job-caps", title="T" * 5000, company="C" * 5000,
                                 location="L" * 5000, url="https://example.com/" + "u" * 9000,
                                 notes="N" * 50000, resume_version="R" * 5000,
                                 salary_min="lots", salary_max=-5, relevance_score=float("nan"))])
    assert resp.get_json()["inserted"] == 1
    row = _db_rows(db)["job-caps"]
    assert 0 < len(row["title"]) <= 500
    assert 0 < len(row["company"]) <= 500
    assert 0 < len(row["location"]) <= 500
    assert 0 < len(row["url"]) <= 4000
    assert 0 < len(row["notes"]) <= 20000
    assert 0 < len(row["resume_version"]) <= 200
    assert row["salary_min"] == 0 and row["salary_max"] == 0
    assert row["relevance_score"] == 0.0


def test_a_duplicate_id_inside_one_request_keeps_the_newer_row(api, make_db):
    client, use = api
    db = make_db("dupes")
    use(db)
    resp = _import(client, [
        _row("dup", notes="older", updated_at=YESTERDAY),
        _row("dup", notes="newer", updated_at=TOMORROW),
        _row("dup", notes="oldest", updated_at=LONG_AGO),
    ])
    assert resp.get_json() == {"inserted": 1, "updated": 1, "skipped": 1, "errors": []}
    assert _db_rows(db)["dup"]["notes"] == "newer"


# ---------------------------------------------------------------------------
# Limits and the transaction
# ---------------------------------------------------------------------------

def test_a_batch_over_the_row_limit_is_refused_and_nothing_is_written(api, make_db):
    client, use = api
    db = make_db("rows-cap")
    use(db)
    rows = [{"external_id": f"j{n}"} for n in range(2001)]
    resp = _import(client, rows)
    assert resp.status_code == 413
    assert "2000" in resp.get_json()["error"]
    assert _db_rows(db) == {}


def test_exactly_the_row_limit_is_accepted(api, make_db):
    client, use = api
    db = make_db("rows-edge")
    use(db)
    rows = [_row(f"j{n}") for n in range(2000)]
    resp = _import(client, rows)
    assert resp.status_code == 200
    assert resp.get_json()["inserted"] == 2000
    assert len(_db_rows(db)) == 2000


def test_a_body_over_the_size_cap_is_refused(api, make_db):
    client, use = api
    db = make_db("bytes-cap")
    use(db)
    huge = json.dumps({"applications": [_row("big", notes="n" * (5 * 1024 * 1024))]})
    resp = client.post("/api/applications/import", data=huge, content_type="application/json")
    assert resp.status_code == 413
    assert "too large" in resp.get_json()["error"]
    assert _db_rows(db) == {}


def test_the_import_is_one_transaction(api, make_db, monkeypatch):
    client, use = api
    db = make_db("txn")
    use(db)
    routes_mod = sys.modules["routes.application_routes"]
    real = routes_mod._import_row
    calls = {"n": 0}

    def flaky(conn, clean, now):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("disk went away")
        return real(conn, clean, now)

    monkeypatch.setattr(routes_mod, "_import_row", flaky)
    resp = _import(client, [_row("t1"), _row("t2"), _row("t3"), _row("t4")])
    assert resp.status_code == 500
    assert _db_rows(db) == {}


# ---------------------------------------------------------------------------
# Owner gate
# ---------------------------------------------------------------------------

@pytest.fixture
def locked(api, make_db, monkeypatch):
    client, use = api
    db = make_db("locked")
    use(db)
    monkeypatch.setenv("API_SECRET", API_SECRET)
    return client, db


def test_anonymous_import_gets_401_and_writes_nothing(locked):
    client, db = locked
    resp = _import(client, [_row()])
    assert resp.status_code == 401
    assert _db_rows(db) == {}


def test_wrong_token_gets_401(locked):
    client, db = locked
    resp = _import(client, [_row()], headers={"Authorization": "Bearer not-the-secret"})
    assert resp.status_code == 401
    assert _db_rows(db) == {}


def test_owner_token_can_import(locked):
    client, db = locked
    resp = _import(client, [_row()], headers={"Authorization": f"Bearer {API_SECRET}"})
    assert resp.status_code == 200
    assert resp.get_json()["inserted"] == 1
    assert set(_db_rows(db)) == {"job-1"}


def test_preflight_is_answered_without_a_token(locked):
    client, _ = locked
    resp = client.open("/api/applications/import", method="OPTIONS")
    assert resp.status_code in (200, 204)


# ---------------------------------------------------------------------------
# The older routes are unchanged
# ---------------------------------------------------------------------------

def test_a_job_whose_id_is_the_word_import_still_has_working_id_routes(api, make_db):
    client, use = api
    use(make_db("word"))
    assert client.post("/api/applications", json={
        "external_id": "import", "title": "T", "company": "C"}).status_code == 200
    assert client.patch("/api/applications/import", json={"notes": "ok"}).status_code == 200
    assert client.delete("/api/applications/import").status_code == 200
