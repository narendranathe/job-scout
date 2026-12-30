"""Derived job data: career families, skills, seniority and skill frequencies.

It reads only the stored postings, so it gives the same result for every user.
Callers run it after a scrape or a corpus import.
"""
from __future__ import annotations

import sqlite3

from search.skills import extract_skills
from search.taxonomy import Taxonomy, classify, load_taxonomy, normalise_title, seniority
from storage.db import meta_set

DERIVE_VERSION = 1


def _derive_row(conn: sqlite3.Connection, row, taxonomy: Taxonomy) -> None:
    job_id, title, department, description, norm_title = row

    conn.execute("DELETE FROM job_family WHERE job_id = ?", (job_id,))
    conn.executemany(
        "INSERT INTO job_family (job_id, family, weight) VALUES (?, ?, ?)",
        [(job_id, family, weight)
         for family, weight in classify(title, department or "", taxonomy)],
    )

    # An empty description (a row from the public corpus) keeps its skills.
    if description:
        skills = dict(extract_skills(description))
        skills.update((skill, "title") for skill, _ in extract_skills(title, sections=False))
        conn.execute("DELETE FROM job_skill WHERE job_id = ?", (job_id,))
        conn.executemany(
            "INSERT INTO job_skill (job_id, skill, kind) VALUES (?, ?, ?)",
            [(job_id, skill, kind) for skill, kind in skills.items()],
        )

    level, manager = seniority(title)
    conn.execute(
        "UPDATE jobs SET norm_title = ?, seniority = ?, is_manager = ?, derived_version = ? "
        "WHERE id = ?",
        (norm_title or normalise_title(title), level, int(manager), DERIVE_VERSION, job_id),
    )


def refresh_frequencies(conn: sqlite3.Connection) -> None:
    """Recompute skill_df and meta.corpus_n over active rows. The caller commits."""
    conn.execute("DELETE FROM skill_df")
    conn.execute(
        "INSERT INTO skill_df(skill, df) "
        "SELECT s.skill, COUNT(DISTINCT s.job_id) FROM job_skill s JOIN jobs j ON j.id = s.job_id "
        "WHERE j.is_active = 1 GROUP BY s.skill"
    )
    active = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active = 1").fetchone()[0]
    meta_set(conn, "corpus_n", str(active))


def derive_pending(conn: sqlite3.Connection, batch: int = 1000,
                   taxonomy: Taxonomy | None = None) -> int:
    """Derive every row that is new, changed or from an older DERIVE_VERSION.

    Commits after each batch, then recomputes skill_df over active rows.
    Returns the number of rows derived.
    """
    if taxonomy is None:
        taxonomy = load_taxonomy()

    derived = 0
    while True:
        rows = conn.execute(
            "SELECT id, title, department, description, norm_title FROM jobs "
            "WHERE derived_version IS NULL OR derived_version < ? ORDER BY id LIMIT ?",
            (DERIVE_VERSION, batch),
        ).fetchall()
        if not rows:
            break
        for row in rows:
            _derive_row(conn, row, taxonomy)
        conn.commit()
        derived += len(rows)

    refresh_frequencies(conn)
    meta_set(conn, "taxonomy_version", str(taxonomy.version))
    conn.commit()
    return derived
