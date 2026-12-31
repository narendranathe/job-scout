"""Which stored postings users see.

Every posting is stored and scored. What the dashboard, the API, the counts and
the alerts show is limited here, when the data is read: the title must pass the
title gate and the score must reach the profile's threshold.
"""
import json
import sqlite3

from config.profile import PROFILE
from core.relevance import RelevanceEngine

_engine = RelevanceEngine()


def is_visible(title: str | None, score: float | None) -> bool:
    if score is None or score < PROFILE.get("min_score_threshold", 0.30):
        return False
    return _engine.is_relevant_title(title or "")


def is_title_match(title: str | None) -> bool:
    """The title gate alone, whatever the score. The owner's private list uses
    it: several of those sources give no description to score."""
    return _engine.is_relevant_title(title or "")


def register(conn: sqlite3.Connection) -> None:
    """Make is_visible and is_title_match available to SQL on `conn`, as
    user_visible(title, score) and title_match(title)."""
    conn.create_function("user_visible", 2, lambda t, s: int(is_visible(t, s)))
    conn.create_function("title_match", 1, lambda t: int(is_title_match(t)))


def visible_posting(conn: sqlite3.Connection, external_id: str) -> dict | None:
    """The stored posting if users see it. `conn` must be registered."""
    cur = conn.execute(
        "SELECT * FROM jobs WHERE external_id = ? AND user_visible(title, relevance_score)",
        (external_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return dict(zip((c[0] for c in cur.description), row))


def score_posting(conn: sqlite3.Connection, engine: RelevanceEngine, external_id: str) -> list[str]:
    """Score a stored posting and save the result. Returns the matched skills.

    The score, the matched skills and the score's parts are written together,
    and only when one of them differs. Does not commit.
    """
    cur = conn.execute("SELECT * FROM jobs WHERE external_id = ?", (external_id,))
    job = dict(zip((c[0] for c in cur.description), cur.fetchone()))
    score, matched, detail = engine.score_detailed(job)
    values = (score, json.dumps(matched), json.dumps(detail, separators=(",", ":")))
    conn.execute(
        "UPDATE jobs SET relevance_score = ?, matched_skills = ?, score_detail = ? "
        "WHERE external_id = ? AND (relevance_score IS NOT ? OR matched_skills IS NOT ? "
        "OR score_detail IS NOT ?)",
        (*values, external_id, *values),
    )
    return matched
