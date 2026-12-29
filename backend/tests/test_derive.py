"""Derived job data: career families, skills, seniority and skill_df."""
from search.derive import DERIVE_VERSION, derive_pending
from search.taxonomy import load_taxonomy
from storage.db import meta_get, upsert_job


def _add(conn, n, title="Senior Data Engineer", description="Requirements\n- Python and Spark",
         **extra):
    upsert_job(conn, {
        "external_id": f"x-{n}", "title": title, "company": "Acme",
        "description": description, **extra,
    })
    conn.commit()
    return conn.execute("SELECT id FROM jobs WHERE external_id = ?", (f"x-{n}",)).fetchone()[0]


def _job(conn, job_id):
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def _families(conn, job_id):
    rows = conn.execute("SELECT family, weight FROM job_family WHERE job_id = ?", (job_id,))
    return {r[0]: r[1] for r in rows}


def _skills(conn, job_id):
    rows = conn.execute("SELECT skill, kind FROM job_skill WHERE job_id = ?", (job_id,))
    return {r[0]: r[1] for r in rows}


def test_derive_fills_families_seniority_and_skills(db_conn):
    job_id = _add(db_conn, 1)
    assert derive_pending(db_conn) == 1
    assert "data_engineering" in _families(db_conn, job_id)
    row = _job(db_conn, job_id)
    assert (row["seniority"], row["is_manager"]) == (3, 0)
    assert row["derived_version"] == DERIVE_VERSION
    skills = _skills(db_conn, job_id)
    assert skills["python"] == "required"
    assert skills["spark"] == "required"
    assert not db_conn.in_transaction


def test_derive_fills_empty_norm_title(db_conn):
    job_id = _add(db_conn, 1, title="Sr. Data Engineer (Remote)")
    keep = _add(db_conn, 2, norm_title="kept as is")
    derive_pending(db_conn)
    assert _job(db_conn, job_id)["norm_title"] == "sr data engineer"
    assert _job(db_conn, keep)["norm_title"] == "kept as is"


def test_derive_title_skill_stored_with_kind_title(db_conn):
    job_id = _add(db_conn, 1, title="Python Developer")
    derive_pending(db_conn)
    assert _skills(db_conn, job_id) == {"python": "title", "spark": "required"}


def test_derive_keeps_skills_for_empty_description(db_conn):
    job_id = _add(db_conn, 1, description="")
    db_conn.execute("INSERT INTO job_skill VALUES (?, 'kafka', 'required')", (job_id,))
    db_conn.commit()
    derive_pending(db_conn)
    assert _skills(db_conn, job_id) == {"kafka": "required"}
    assert "data_engineering" in _families(db_conn, job_id)
    row = _job(db_conn, job_id)
    assert row["seniority"] == 3
    assert row["derived_version"] == DERIVE_VERSION


def test_derive_processes_in_batches_until_done(db_conn):
    for n in range(5):
        _add(db_conn, n)
    assert derive_pending(db_conn, batch=2) == 5


def test_derive_second_call_is_noop(db_conn):
    _add(db_conn, 1)
    derive_pending(db_conn)
    assert derive_pending(db_conn) == 0


def test_derive_repicks_row_after_content_change(db_conn):
    job_id = _add(db_conn, 1)
    derive_pending(db_conn)
    _add(db_conn, 1, title="Product Designer", description="Figma")
    assert _job(db_conn, job_id)["derived_version"] is None
    assert derive_pending(db_conn) == 1
    assert "data_engineering" not in _families(db_conn, job_id)
    assert "spark" not in _skills(db_conn, job_id)


def test_derive_repicks_rows_below_current_version(db_conn):
    _add(db_conn, 1)
    derive_pending(db_conn)
    db_conn.execute("UPDATE jobs SET derived_version = ?", (DERIVE_VERSION - 1,))
    db_conn.commit()
    assert derive_pending(db_conn) == 1


def test_skill_df_and_corpus_n_count_active_rows_only(db_conn):
    _add(db_conn, 1)
    _add(db_conn, 2)
    closed = _add(db_conn, 3)
    db_conn.execute("UPDATE jobs SET is_active = 0 WHERE id = ?", (closed,))
    db_conn.commit()
    derive_pending(db_conn)
    df = dict(db_conn.execute("SELECT skill, df FROM skill_df").fetchall())
    assert df == {"python": 2, "spark": 2}
    assert meta_get(db_conn, "corpus_n") == "2"

    # Frequencies are recomputed even when no row is pending.
    db_conn.execute("UPDATE jobs SET is_active = 0")
    db_conn.commit()
    assert derive_pending(db_conn) == 0
    assert db_conn.execute("SELECT COUNT(*) FROM skill_df").fetchone()[0] == 0
    assert meta_get(db_conn, "corpus_n") == "0"


def test_derive_writes_taxonomy_version(db_conn):
    derive_pending(db_conn)
    assert meta_get(db_conn, "taxonomy_version") == str(load_taxonomy().version)
