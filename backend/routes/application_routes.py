"""Application tracker endpoints — server.py split (7/8).

Seven routes that drive the dashboard's Tracker/Pipeline tabs:

    GET    /api/applications                   — list with optional status filter
    POST   /api/applications                   — save/update (upsert by external_id)
    POST   /api/applications/import            — restore many rows from a backup
                                                 (newer updated_at wins)
    DELETE /api/applications/<ext_id>          — soft-delete (status='removed')
    PATCH  /api/applications/<ext_id>          — partial update (status/notes/resume)
                                                 (<ext_id> may contain slashes)
    GET    /api/applications/company/<name>    — full company history
    GET    /api/applications/export            — JSON dump for backup

Every route needs the owner. The blueprint-wide ``before_request`` below calls
the shared gate (``routes._auth.require_owner``): the API_SECRET Bearer token,
a session cookie with CSRF, or a Supabase JWT whose email is in OWNER_EMAIL.
Preflight (OPTIONS) passes. With neither API_SECRET nor SUPABASE_JWT_SECRET set
the gate is open, for local development only.
"""
import json
import logging
import math
from datetime import datetime, timezone

from flask import Blueprint, Response, jsonify, request

from core import config as _config
from routes._auth import gate_blueprint
from storage.db import get_conn

log = logging.getLogger("jobscout")

application_bp = Blueprint("application", __name__)


# Every route in this blueprint needs the owner, including ones added later.
gate_blueprint(application_bp)


@application_bp.route("/api/applications", methods=["GET"])
def api_get_applications():
    """Get all saved/applied jobs with optional status filter."""
    try:
        status_filter = request.args.get("status")  # ?status=applied
        conn = get_conn(_config.DB_PATH)
        if status_filter:
            rows = conn.execute(
                "SELECT * FROM applications WHERE status = ? ORDER BY updated_at DESC",
                (status_filter,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM applications WHERE status != 'removed' ORDER BY updated_at DESC"
            ).fetchall()
        conn.close()
        return jsonify({"applications": [dict(r) for r in rows]}), 200, {"Access-Control-Allow-Origin": "*"}
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@application_bp.route("/api/applications", methods=["POST", "OPTIONS"])
def api_save_application():
    """Save or update a job application."""
    if request.method == "OPTIONS":
        return "", 204
    try:
        data  = request.get_json() or {}
        ext_id = data.get("external_id", "")
        if not ext_id:
            return jsonify({"error": "external_id required"}), 400

        now = datetime.now(timezone.utc).isoformat()
        conn = get_conn(_config.DB_PATH)

        existing = conn.execute(
            "SELECT id, status, applied_at FROM applications WHERE external_id = ?",
            (ext_id,),
        ).fetchone()

        # An edit that leaves status out (for example a notes-only change) keeps
        # the status the row already has instead of resetting it to "saved".
        if existing:
            new_status = data.get("status") or existing["status"]
        else:
            new_status = data.get("status") or "saved"

        # applied_at is set the first time a row is applied and kept after that.
        # It stays None for any other status; the UPDATE below keeps the stored
        # value through COALESCE.
        applied_at = None
        if new_status == "applied":
            applied_at = (existing["applied_at"] if existing else None) or now

        # Look up content_hash from the job row so applied-job dedup survives
        # external_id churn (Greenhouse/Lever req republish).
        content_hash = None
        if new_status == "applied":
            job_row = conn.execute(
                "SELECT content_hash FROM jobs WHERE external_id = ?", (ext_id,)
            ).fetchone()
            if job_row and job_row["content_hash"]:
                content_hash = job_row["content_hash"]

        if existing:
            conn.execute("""
                UPDATE applications SET
                    status = ?, notes = COALESCE(?, notes),
                    resume_version = COALESCE(?, resume_version),
                    applied_at = COALESCE(?, applied_at),
                    content_hash = COALESCE(?, content_hash),
                    updated_at = ?
                WHERE external_id = ?
            """, (
                new_status,
                data.get("notes"),
                data.get("resume_version"),
                applied_at,
                content_hash,
                now, ext_id,
            ))
            action = "updated"
        else:
            conn.execute("""
                INSERT INTO applications
                    (external_id, title, company, url, status, relevance_score,
                     salary_min, salary_max, location, notes, resume_version,
                     saved_at, applied_at, updated_at, content_hash)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                ext_id,
                data.get("title", ""),
                data.get("company", ""),
                data.get("url", ""),
                new_status,
                data.get("relevance_score", 0.0),
                data.get("salary_min", 0),
                data.get("salary_max", 0),
                data.get("location", ""),
                data.get("notes", ""),
                data.get("resume_version", ""),
                now,
                applied_at,
                now,
                content_hash,
            ))
            action = "saved"

        conn.commit()
        conn.close()
        return jsonify({"status": action, "external_id": ext_id}), 200, {
            "Access-Control-Allow-Origin": "*"
        }
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# The id routes use the ``path`` converter because Workday ids are built from
# the posting path and contain slashes. A server decodes %2F before routing, so
# a plain string converter would answer 404 for them.
@application_bp.route("/api/applications/<path:ext_id>", methods=["DELETE", "OPTIONS"])
def api_delete_application(ext_id):
    """Soft-delete a job from the tracker (sets status to 'removed')."""
    if request.method == "OPTIONS":
        return "", 204
    try:
        now = datetime.now(timezone.utc).isoformat()
        conn = get_conn(_config.DB_PATH)
        conn.execute(
            "UPDATE applications SET status = 'removed', updated_at = ? WHERE external_id = ?",
            (now, ext_id)
        )
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "removed": ext_id}), 200, {"Access-Control-Allow-Origin": "*"}
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@application_bp.route("/api/applications/<path:ext_id>", methods=["PATCH"])
def patch_application(ext_id):
    """Partially update an application (status, notes, resume_version)."""
    data = request.get_json() or {}
    allowed = {"status", "notes", "resume_version"}
    updates = {k: v for k, v in data.items() if k in allowed}
    if not updates:
        return jsonify({"error": "No valid fields"}), 400
    # Handle applied_at automatically when status becomes 'applied'
    if updates.get("status") == "applied":
        updates["applied_at"] = datetime.now(timezone.utc).isoformat()
    updates["updated_at"] = datetime.now(timezone.utc).isoformat()
    SAFE_COLS = {"status", "notes", "resume_version", "applied_at", "updated_at", "content_hash"}
    try:
        conn = get_conn(_config.DB_PATH)
        # When transitioning to 'applied', pin the job's content_hash onto the
        # application row so export-side dedup still catches it after the
        # underlying req gets republished with a new external_id. A manual
        # application with no matching job row simply leaves content_hash NULL.
        if updates.get("status") == "applied":
            job_row = conn.execute(
                "SELECT content_hash FROM jobs WHERE external_id = ?", (ext_id,)
            ).fetchone()
            if job_row and job_row["content_hash"]:
                updates["content_hash"] = job_row["content_hash"]
        set_parts = [f"{k} = ?" for k in updates if k in SAFE_COLS]
        values = [v for k, v in updates.items() if k in SAFE_COLS] + [ext_id]
        conn.execute(
            f"UPDATE applications SET {', '.join(set_parts)} WHERE external_id = ?",
            values
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM applications WHERE external_id = ?", (ext_id,)
        ).fetchone()
        conn.close()
        if row is None:
            return jsonify({"error": "Not found"}), 404
        return jsonify(dict(row)), 200, {"Access-Control-Allow-Origin": "*"}
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@application_bp.route("/api/applications/company/<company_name>", methods=["GET"])
def api_company_history(company_name):
    """Get all applications for a company (case-insensitive)."""
    try:
        from storage.profile_manager import get_company_application_history
        return jsonify(get_company_application_history(company_name, _config.DB_PATH)), 200, {
            "Access-Control-Allow-Origin": "*"
        }
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# POST /api/applications/import
#
# The free host can lose its database on any restart, and the browser holds the
# only full copy of the tracker. The dashboard sends its rows back through this
# route, and the owner can load a backup file through it too. The rows have the
# same shape as GET /api/applications/export.
# ---------------------------------------------------------------------------

IMPORT_STATUSES = ("saved", "applied", "interview", "offer", "rejected")
IMPORT_MAX_ROWS = 2000
IMPORT_MAX_BODY_BYTES = 4 * 1024 * 1024
IMPORT_MAX_ERRORS = 20
IMPORT_EXTERNAL_ID_MAX = 200
# Longest value kept for each text column. Longer text is cut, not refused.
IMPORT_TEXT_LIMITS = {
    "title": 300,
    "company": 200,
    "location": 200,
    "url": 2000,
    "notes": 10000,
    "resume_version": 100,
}
IMPORT_HASH_MAX = 128


class _RowProblem(Exception):
    """A row that cannot be imported. ``quiet`` rows are skipped without an error entry."""

    def __init__(self, reason, external_id=None, quiet=False):
        super().__init__(reason)
        self.reason = reason
        self.external_id = external_id
        self.quiet = quiet


def _parse_ts(value):
    """An ISO 8601 string as an aware UTC datetime, or None when it is not one."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.strip())
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _import_text(raw, field, ext_id):
    """Text for one column: missing becomes None, a non-text value is a row error."""
    value = raw.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _RowProblem(f"{field} must be text", ext_id)
    return value[:IMPORT_TEXT_LIMITS[field]]


def _import_number(value, cap, as_int):
    """A finite, non-negative number within ``cap``; anything else becomes 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0 if as_int else 0.0
    if not math.isfinite(value) or value < 0:
        return 0 if as_int else 0.0
    value = min(value, cap)
    return int(value) if as_int else float(value)


def _clean_import_row(raw, now):
    """Check one client row and return the values to store.

    Raises _RowProblem for a row that must not be imported. A timestamp that is
    missing or not ISO 8601 becomes ``now`` when the row is inserted. For a row
    the server already has, a bad ``updated_at`` counts as the oldest possible
    time, so a broken row can never overwrite stored data.
    """
    if not isinstance(raw, dict):
        raise _RowProblem("row is not an object")
    ext_id = raw.get("external_id")
    if not isinstance(ext_id, str) or not ext_id.strip():
        raise _RowProblem("external_id is required and must be a non-empty string")
    if len(ext_id) > IMPORT_EXTERNAL_ID_MAX:
        raise _RowProblem(
            f"external_id too long (max {IMPORT_EXTERNAL_ID_MAX} characters)",
            ext_id[:IMPORT_EXTERNAL_ID_MAX],
        )

    status = raw.get("status")
    if status is None:
        status = "saved"
    if status == "removed":
        raise _RowProblem("removed rows are not imported", ext_id, quiet=True)
    if status not in IMPORT_STATUSES:
        raise _RowProblem(
            "status must be one of " + ", ".join(IMPORT_STATUSES), ext_id
        )

    text = {f: _import_text(raw, f, ext_id) for f in IMPORT_TEXT_LIMITS}

    content_hash = raw.get("content_hash")
    if not isinstance(content_hash, str) or not content_hash.strip():
        content_hash = None
    else:
        content_hash = content_hash.strip()[:IMPORT_HASH_MAX]

    now_text = now.isoformat()
    saved = _parse_ts(raw.get("saved_at"))
    updated = _parse_ts(raw.get("updated_at"))
    applied_raw = raw.get("applied_at")
    if applied_raw is None or applied_raw == "":
        applied_text = None
    else:
        applied = _parse_ts(applied_raw)
        applied_text = applied.isoformat() if applied else now_text

    return {
        "external_id": ext_id,
        "title": text["title"] or "",
        "company": text["company"] or "",
        "url": text["url"] or "",
        "status": status,
        "relevance_score": _import_number(raw.get("relevance_score"), 100.0, False),
        "salary_min": _import_number(raw.get("salary_min"), 10 ** 9, True),
        "salary_max": _import_number(raw.get("salary_max"), 10 ** 9, True),
        "location": text["location"] or "",
        "notes": text["notes"],
        "resume_version": text["resume_version"],
        "saved_at": saved.isoformat() if saved else now_text,
        "applied_at": applied_text,
        "updated_at": updated.isoformat() if updated else now_text,
        "updated_ts": updated,
        "content_hash": content_hash,
    }


def _import_row(conn, clean, now):
    """Insert or update one cleaned row. Returns "inserted", "updated" or "skipped"."""
    existing = conn.execute(
        "SELECT updated_at FROM applications WHERE external_id = ?",
        (clean["external_id"],),
    ).fetchone()

    if existing is None:
        conn.execute("""
            INSERT INTO applications
                (external_id, title, company, url, status, relevance_score,
                 salary_min, salary_max, location, notes, resume_version,
                 saved_at, applied_at, updated_at, content_hash)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            clean["external_id"], clean["title"], clean["company"], clean["url"],
            clean["status"], clean["relevance_score"], clean["salary_min"],
            clean["salary_max"], clean["location"], clean["notes"] or "",
            clean["resume_version"] or "", clean["saved_at"], clean["applied_at"],
            clean["updated_at"], clean["content_hash"],
        ))
        return "inserted"

    client_ts = clean["updated_ts"]
    server_ts = _parse_ts(existing["updated_at"])
    if client_ts is None or (server_ts is not None and client_ts <= server_ts):
        return "skipped"

    # Only the fields a person edits move. applied_at is never cleared, so the
    # history of when a job was first applied to survives.
    conn.execute("""
        UPDATE applications SET
            status = ?,
            notes = COALESCE(?, notes),
            resume_version = COALESCE(?, resume_version),
            applied_at = COALESCE(?, applied_at),
            updated_at = ?
        WHERE external_id = ?
    """, (
        clean["status"], clean["notes"], clean["resume_version"],
        clean["applied_at"], clean["updated_at"], clean["external_id"],
    ))
    return "updated"


def _import_order(raw):
    """Rows with an ``id`` go in that order, so a restore keeps the original order."""
    rid = raw.get("id") if isinstance(raw, dict) else None
    if isinstance(rid, int) and not isinstance(rid, bool):
        return (0, rid)
    return (1, 0)


@application_bp.route("/api/applications/import", methods=["POST", "OPTIONS"])
def api_import_applications():
    """Restore applications from a backup. Newer ``updated_at`` wins.

    Body: ``{"applications": [...]}`` or a bare list, in the shape of
    GET /api/applications/export. A row the server lacks is inserted with the
    client's own timestamps. A row the server has changes only when the client's
    ``updated_at`` is strictly newer; a removed row is brought back only by a
    newer row. Rows with status ``removed`` or an unknown status are skipped.

    Answers ``{"inserted", "updated", "skipped", "errors"}``; ``errors`` lists at
    most 20 rows with the reason. At most 2000 rows and 4 MiB per request. The
    whole import is one transaction.
    """
    if request.method == "OPTIONS":
        return "", 204

    length = request.content_length
    if length is None:
        return jsonify({"error": "Content-Length required"}), 411
    if length > IMPORT_MAX_BODY_BYTES:
        return jsonify({
            "error": f"body too large (max {IMPORT_MAX_BODY_BYTES} bytes)",
        }), 413

    try:
        payload = json.loads(request.get_data())
    except ValueError:
        return jsonify({"error": "body is not valid JSON"}), 400

    rows = payload.get("applications") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return jsonify({
            "error": 'send a list of applications, or {"applications": [...]}',
        }), 400
    if len(rows) > IMPORT_MAX_ROWS:
        return jsonify({
            "error": f"too many rows (max {IMPORT_MAX_ROWS} per request)",
        }), 413

    now = datetime.now(timezone.utc)
    counts = {"inserted": 0, "updated": 0, "skipped": 0}
    errors = []
    conn = get_conn(_config.DB_PATH)
    try:
        # One write lock for the whole batch: the compare and the write for a
        # row cannot be split by another writer, and a failure undoes it all.
        conn.execute("BEGIN IMMEDIATE")
        for raw in sorted(rows, key=_import_order):
            try:
                clean = _clean_import_row(raw, now)
            except _RowProblem as problem:
                counts["skipped"] += 1
                if not problem.quiet and len(errors) < IMPORT_MAX_ERRORS:
                    errors.append({
                        "external_id": problem.external_id,
                        "reason": problem.reason,
                    })
                continue
            counts[_import_row(conn, clean, now)] += 1
        conn.commit()
    except Exception:
        conn.rollback()
        log.exception("applications import failed; nothing was saved")
        return jsonify({"error": "import failed, nothing was saved"}), 500
    finally:
        conn.close()

    log.info(
        "applications import: %d inserted, %d updated, %d skipped",
        counts["inserted"], counts["updated"], counts["skipped"],
    )
    return jsonify({**counts, "errors": errors}), 200


@application_bp.route("/api/applications/export", methods=["GET"])
def api_export_applications():
    """Export all applications as JSON (for backup)."""
    try:
        conn = get_conn(_config.DB_PATH)
        rows = conn.execute("SELECT * FROM applications ORDER BY updated_at DESC").fetchall()
        conn.close()
        data = [dict(r) for r in rows]
        return Response(
            json.dumps(data, default=str, indent=2),
            mimetype="application/json",
            headers={
                "Access-Control-Allow-Origin": "*",
                "Content-Disposition": "attachment; filename=applications.json",
            }
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500
