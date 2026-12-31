"""The owner's private postings (core/private.py).

    GET /api/private/jobs

Open postings of the private companies whose title passes the title gate,
whatever their score, best first. Several of those sources give no description,
so their scores are low and a score line would hide them.

This is the only route that serves them, and it is stricter than the rest of
the owner gate (routes/_auth.py): with no sign-in set up it refuses instead of
letting everyone through, and a Supabase sign-in must be named in OWNER_EMAIL.
"""
import os
from contextlib import closing
from datetime import datetime, timezone

import flask
from flask import Blueprint, jsonify

from core import config as _config
from core import private, visibility
from core.relevance import engine_for
from export_data import FEED_LIMIT, feed_job
from routes._auth import gate_blueprint, owner_emails
from storage.db import get_conn

private_bp = Blueprint("private", __name__)

gate_blueprint(private_bp)


@private_bp.before_request
def _only_a_named_owner():
    """Runs after the owner gate. It closes the two states the gate leaves open."""
    if flask.request.method == "OPTIONS":
        return None
    method = getattr(flask.g, "auth_method", "")
    if method == "dev" or not (os.environ.get("API_SECRET", "").strip()
                               or os.environ.get("SUPABASE_JWT_SECRET", "").strip()):
        return jsonify({"error": "owner_sign_in_not_set_up"}), 401
    # With sign-in on and no owner named, any account can sign in, and can set
    # the PIN that opens a session. Only the API token proves the owner then.
    if (method != "secret" and os.environ.get("SUPABASE_JWT_SECRET", "").strip()
            and not owner_emails()):
        return jsonify({"error": "not_owner"}), 403
    return None


@private_bp.route("/api/private/jobs", methods=["GET", "OPTIONS"])
def api_private_jobs():
    """``{"jobs": [...], "total": n, "score_rubric": [...], "exported_at": ...}``.

    Jobs have the shape of the public feed, plus ``"private": true``. ``total``
    counts every match; at most FEED_LIMIT of them are listed.
    """
    if flask.request.method == "OPTIONS":
        return "", 204
    with closing(get_conn(_config.DB_PATH)) as conn:
        visibility.register(conn)
        private.register(conn)
        rows = conn.execute(
            "SELECT * FROM jobs WHERE is_active = 1 AND private_company(company) "
            "AND title_match(title) ORDER BY relevance_score DESC, id").fetchall()
        engine = engine_for(conn)
        rubric = engine.rubric()
        keys = {rule["key"] for rule in rubric}
        jobs = [{**feed_job(row, engine, keys), "private": True} for row in rows[:FEED_LIMIT]]
    response = jsonify({
        "jobs": jobs,
        "total": len(rows),
        "score_rubric": rubric,
        "exported_at": datetime.now(timezone.utc).isoformat(),
    })
    response.headers["Cache-Control"] = "private, no-store"
    return response
