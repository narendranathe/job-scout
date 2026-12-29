"""Role-agnostic ingest and the posting lifecycle (core/ingest.py)."""
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from core import ingest
from storage.db import meta_get, upsert_job

COMPANY = {"name": "Acme", "ats": "greenhouse", "slug": "acme", "tier": 1}


def _raw(n=1, title="Senior Data Engineer", **extra):
    return {
        "external_id": f"gh-acme-{n}", "title": title, "company": "Acme",
        "location": "Remote", "department": "Data",
        "description": "<p>Python and SQL.</p>",
        "url": f"https://jobs.test/acme/{n}", "ats": "greenhouse",
        **extra,
    }


def _row(conn, external_id):
    return conn.execute("SELECT * FROM jobs WHERE external_id = ?", (external_id,)).fetchone()


def _ingest(conn, *ns):
    for n in ns:
        ingest.ingest_posting(conn, _raw(n), COMPANY)
    conn.commit()


def test_ingest_posting_new_then_unchanged(db_conn):
    assert ingest.ingest_posting(db_conn, _raw(), COMPANY) == "new"
    assert ingest.ingest_posting(db_conn, _raw(), COMPANY) == "unchanged"


def test_ingest_posting_description_change_is_updated(db_conn):
    ingest.ingest_posting(db_conn, _raw(), COMPANY)
    changed = _raw(description="<p>Now with Kafka.</p>")
    assert ingest.ingest_posting(db_conn, changed, COMPANY) == "updated"
    assert _row(db_conn, "gh-acme-1")["description"] == "Now with Kafka."


def test_ingest_stores_non_tech_and_ai_lab_titles(db_conn):
    for n, title in enumerate(["Product Designer", "Member of Technical Staff", "Barista"]):
        assert ingest.ingest_posting(db_conn, _raw(n, title), COMPANY) == "new"
    rows = db_conn.execute("SELECT relevance_score FROM jobs").fetchall()
    assert [r[0] for r in rows] == [None, None, None]


def test_ingest_sets_norm_title_hash_and_ats_published_at(db_conn):
    raw = _raw(title="Senior Data Engineer (Remote)",
               ats_published_at="2026-01-02T03:04:05Z",
               description="&lt;p&gt;Pay: $150K - $200K. Visa sponsorship available.&lt;/p&gt;")
    ingest.ingest_posting(db_conn, raw, COMPANY)
    row = _row(db_conn, "gh-acme-1")
    text = "Pay: $150K - $200K. Visa sponsorship available."
    assert row["description"] == text
    assert row["description_hash"] == hashlib.sha256(text.encode()).hexdigest()
    assert row["norm_title"] == "senior data engineer"
    assert row["ats_published_at"] == "2026-01-02T03:04:05Z"
    assert (row["salary_min"], row["salary_max"]) == (150000, 200000)
    assert row["sponsorship"] == 1
    assert row["tier"] == "tier1"


@pytest.mark.parametrize("given, stored", [
    (0, "platinum"), (1, "tier1"), (3, "tier3"), ("platinum", "platinum"),
    ("tier2", "tier2"), ("gold", "tier1"), (None, "tier1"),
])
def test_ingest_maps_tier(db_conn, given, stored):
    ingest.ingest_posting(db_conn, _raw(), {**COMPANY, "tier": given})
    assert _row(db_conn, "gh-acme-1")["tier"] == stored


@pytest.mark.parametrize("bad, error", [
    ({"title": None}, (TypeError, ValueError)),
    ({"title": ""}, ValueError),
    ({"external_id": ""}, ValueError),
    ({"location": {"city": "x"}}, TypeError),
    ({"description": 5}, TypeError),
    ({"salary_min": "lots"}, ValueError),
])
def test_ingest_malformed_posting_raises(db_conn, bad, error):
    with pytest.raises(error):
        ingest.ingest_posting(db_conn, _raw(**bad), COMPANY)
    assert db_conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_ingest_missing_title_raises_key_error(db_conn):
    raw = _raw()
    del raw["title"]
    with pytest.raises(KeyError):
        ingest.ingest_posting(db_conn, raw, COMPANY)


def test_external_id_for_matches_stored_id(db_conn):
    raw = _raw(external_id=4711)
    expected = ingest.external_id_for(raw, COMPANY)
    ingest.ingest_posting(db_conn, raw, COMPANY)
    assert db_conn.execute("SELECT external_id FROM jobs").fetchone()[0] == expected
    assert ingest.external_id_for({"title": "no id"}, COMPANY) == ""


def test_close_missing_requires_two_misses(db_conn):
    _ingest(db_conn, 1, 2)
    assert ingest.close_missing(db_conn, "Acme", {"gh-acme-1"}) == 0
    assert _row(db_conn, "gh-acme-2")["is_active"] == 1
    assert ingest.close_missing(db_conn, "Acme", {"gh-acme-1"}) == 1
    row = _row(db_conn, "gh-acme-2")
    assert row["is_active"] == 0
    assert row["closed_at"]
    assert _row(db_conn, "gh-acme-1")["is_active"] == 1


def test_close_missing_resets_after_sighting(db_conn):
    _ingest(db_conn, 1)
    ingest.close_missing(db_conn, "Acme", set())
    _ingest(db_conn, 1)
    assert _row(db_conn, "gh-acme-1")["cycles_missing"] == 0
    assert ingest.close_missing(db_conn, "Acme", set()) == 0
    # A sighting that could not be ingested also breaks the run of misses.
    assert ingest.close_missing(db_conn, "Acme", {"gh-acme-1"}) == 0
    assert _row(db_conn, "gh-acme-1")["cycles_missing"] == 0


def _day(conn):
    rows = conn.execute("SELECT * FROM company_daily WHERE company = 'Acme'").fetchall()
    assert len(rows) == 1
    return rows[0]


def test_record_company_day_sums_new_and_closed(db_conn):
    _ingest(db_conn, 1, 2)
    ingest.record_company_day(db_conn, "Acme", "greenhouse", "ok", 5, 2, 1)
    ingest.record_company_day(db_conn, "Acme", "greenhouse", "error", 0, 1, 3, "boom")
    row = _day(db_conn)
    assert row["day"] == datetime.now(timezone.utc).date().isoformat()
    assert (row["new_count"], row["closed_count"]) == (3, 4)
    assert (row["fetch_status"], row["postings_seen"], row["error"]) == ("error", 0, "boom")
    assert row["active_count"] == 2


def test_record_company_day_accepts_partial(db_conn):
    ingest.record_company_day(db_conn, "Acme", "greenhouse", "partial", 3, 0, 0)
    assert _day(db_conn)["fetch_status"] == "partial"


def test_purge_closed_only_removes_old_closed_rows(db_conn):
    _ingest(db_conn, 1, 2, 3)
    old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
    new = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    db_conn.execute("UPDATE jobs SET is_active = 0, closed_at = ? WHERE external_id = 'gh-acme-1'", (old,))
    db_conn.execute("UPDATE jobs SET is_active = 0, closed_at = ? WHERE external_id = 'gh-acme-2'", (new,))
    job_id = _row(db_conn, "gh-acme-1")["id"]
    db_conn.execute("INSERT INTO job_family VALUES (?, 'data_engineering', 1.0)", (job_id,))
    db_conn.execute("INSERT INTO job_skill VALUES (?, 'python', 'other')", (job_id,))

    assert ingest.purge_closed(db_conn) == 1
    ingest.optimize_fts(db_conn)

    assert _row(db_conn, "gh-acme-1") is None
    assert _row(db_conn, "gh-acme-2") is not None
    assert _row(db_conn, "gh-acme-3") is not None
    assert db_conn.execute("SELECT COUNT(*) FROM job_family").fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM job_skill").fetchone()[0] == 0


def test_backfill_clean_descriptions_is_idempotent(db_conn):
    for n in range(3):
        upsert_job(db_conn, _raw(n, description="<p>Legacy &amp;amp; markup</p>"))
    db_conn.execute("UPDATE jobs SET description_hash = NULL")
    db_conn.commit()

    assert ingest.backfill_clean_descriptions(db_conn, batch=2) == 3
    row = _row(db_conn, "gh-acme-0")
    assert row["description"] == "Legacy & markup"
    assert row["description_hash"] == hashlib.sha256(b"Legacy & markup").hexdigest()
    assert meta_get(db_conn, "descriptions_cleaned")

    db_conn.execute("UPDATE jobs SET description = '<b>later</b>'")
    assert ingest.backfill_clean_descriptions(db_conn) == 0
    assert _row(db_conn, "gh-acme-0")["description"] == "<b>later</b>"
