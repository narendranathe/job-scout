"""
Admin API — Flask Blueprint for operator/health endpoints.

Plug into server.py with:
    from routes.admin_routes import admin_bp
    app.register_blueprint(admin_bp)

Every route needs the owner (routes._auth.require_owner): the API_SECRET
Bearer token, a session cookie with CSRF, or a Supabase JWT whose email is in
OWNER_EMAIL.

Endpoints:
    GET  /api/admin/doctor             — Server health probe (DB, scrapers, env, vault, disk)
    POST /api/admin/purge-stale        — Delete inactive jobs older than N hours
    POST /api/admin/clear-cache        — VACUUM SQLite DB to reclaim space
    POST /api/admin/reextract-skills   — Re-run skill extraction over all resume_versions rows
    POST /api/admin/vault-reindex      — Rebuild TF-IDF index from resume_vault/text/ on disk
"""

import importlib
import json
import logging
import os
import shutil
import time
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from core.config import CORS_ALLOW_HEADERS, CORS_ALLOW_METHODS
from core.scrape_status import broker
from routes._auth import gate_blueprint
from storage.db_admin import purge_inactive_jobs, vacuum_db

log = logging.getLogger(__name__)

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")

DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(__file__), "..", "jobscout.db"))

VAULT_ROOT = os.environ.get(
    "RESUME_VAULT_PATH",
    os.path.join(os.path.dirname(__file__), "..", "resume_vault"),
)
SCRAPER_MODULES = ["greenhouse", "lever", "ashby", "smartrecruiters", "bamboohr", "workday", "eightfold",
                   "deshaw", "sitemap"]


def _check(name: str, status: str, detail: str) -> dict:
    return {"name": name, "status": status, "detail": detail}


def _check_db_connectivity() -> dict:
    # Use storage.db.get_conn so we exercise the same WAL-mode connection
    # the rest of the app actually uses, not a raw sqlite3.connect.
    try:
        from storage.db import get_conn
        conn = get_conn(DB_PATH)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return _check("db_connectivity", "pass", "SELECT 1 OK")
    except Exception as e:
        return _check("db_connectivity", "fail", f"DB unreachable: {e.__class__.__name__}")


def _check_scrapers_importable() -> dict:
    missing = []
    for mod in SCRAPER_MODULES:
        try:
            importlib.import_module(f"scrapers.{mod}")
        except Exception as e:
            missing.append(f"{mod} ({e.__class__.__name__})")
    if missing:
        return _check("scrapers_importable", "fail",
                      f"missing: {', '.join(missing)}; ok: {len(SCRAPER_MODULES) - len(missing)}/{len(SCRAPER_MODULES)}")
    return _check("scrapers_importable", "pass",
                  f"all {len(SCRAPER_MODULES)} scrapers importable")


def _check_recent_scrape_run() -> dict:
    # finish_run() in storage/db.py writes status='complete'; tolerate
    # legacy 'success' rows as well.
    try:
        from storage.db import get_conn
        conn = get_conn(DB_PATH)
        try:
            row = conn.execute(
                "SELECT MAX(finished_at) FROM scrape_runs WHERE status IN ('success','complete')"
            ).fetchone()
        finally:
            conn.close()
        last = row[0] if row else None
        if not last:
            # Fresh deploy with no scrape history is a soft signal, not a failure.
            return _check("recent_scrape_run", "warn", "no completed scrape runs yet")
        try:
            finished = datetime.fromisoformat(last.replace("Z", "+00:00"))
            if finished.tzinfo is None:
                finished = finished.replace(tzinfo=timezone.utc)
        except Exception:
            return _check("recent_scrape_run", "warn", f"unparseable timestamp: {last}")
        age_h = (datetime.now(timezone.utc) - finished).total_seconds() / 3600
        if age_h < 24:
            return _check("recent_scrape_run", "pass", f"last success {age_h:.1f}h ago")
        if age_h < 72:
            return _check("recent_scrape_run", "warn", f"last success {age_h:.1f}h ago (>24h)")
        return _check("recent_scrape_run", "fail", f"last success {age_h:.1f}h ago (>72h)")
    except Exception as e:
        return _check("recent_scrape_run", "fail", f"query failed: {e.__class__.__name__}")


def _check_env_vars_present() -> dict:
    # DB_PATH has a code-level default → always considered set.
    optional = ["DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN"]
    missing_count = sum(1 for v in optional if not os.environ.get(v))
    if missing_count:
        return _check("env_vars_present", "warn",
                      f"DB_PATH ok; {missing_count}/{len(optional)} optional alert vars unset")
    return _check("env_vars_present", "pass",
                  "DB_PATH ok; all optional alert vars set")


def _check_owner_email() -> dict:
    """Warn when Supabase sign-in is on but OWNER_EMAIL is not set.

    Without OWNER_EMAIL the owner gate accepts every valid Supabase token, so
    anyone who can sign up can read and change the owner's data. The detail
    never echoes the configured address.
    """
    from routes._auth import owner_emails

    if not os.environ.get("SUPABASE_JWT_SECRET", "").strip():
        return _check("owner_email", "pass", "not used: SUPABASE_JWT_SECRET is not set")
    if not owner_emails():
        return _check(
            "owner_email", "warn",
            "OWNER_EMAIL is not set: any signed-up Supabase user passes the owner "
            "check. Set OWNER_EMAIL to the owner's sign-in address.",
        )
    return _check("owner_email", "pass", f"{len(owner_emails())} owner address(es) configured")


def _check_vault_dirs_writable() -> dict:
    # Vault subdirs are gitignored and created lazily on first upload, so
    # "missing" is a soft signal (warn). Existing-but-unwritable is hard fail.
    pdf_dir = os.path.join(VAULT_ROOT, "pdf")
    text_dir = os.path.join(VAULT_ROOT, "text")
    fails, warns = [], []
    for label, path in [("pdf", pdf_dir), ("text", text_dir)]:
        if not os.path.isdir(path):
            warns.append(f"{label}/ not yet provisioned")
        elif not os.access(path, os.W_OK):
            fails.append(f"{label}/ not writable")
    if fails:
        return _check("vault_dirs_writable", "fail", "; ".join(fails + warns))
    if warns:
        return _check("vault_dirs_writable", "warn", "; ".join(warns))
    return _check("vault_dirs_writable", "pass", "pdf/ and text/ writable")


def _check_disk_space() -> dict:
    try:
        usage = shutil.disk_usage("/")
        free_mb = usage.free / (1024 * 1024)
    except Exception:
        return _check("disk_space", "warn", "unavailable on this platform")
    if free_mb < 100:
        return _check("disk_space", "fail", f"{free_mb:.0f}MB free (<100MB)")
    if free_mb < 500:
        return _check("disk_space", "warn", f"{free_mb:.0f}MB free (<500MB)")
    return _check("disk_space", "pass", f"{free_mb:.0f}MB free")


# ── Onboarding observability  ────────────────────


def _check_onboarded_users() -> dict:
    """1 if any user has onboarded, 0 otherwise.

    Always reports ``pass`` — this is informational, not a health
    signal. The detail string carries the count so it shows up in the
    doctor response without flipping the overall colour.
    """
    try:
        from storage.db import get_conn
        conn = get_conn(DB_PATH)
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM user_profile WHERE onboarded_at IS NOT NULL"
            ).fetchone()
        finally:
            conn.close()
        n = int(row[0] if row else 0)
        return _check("onboarded_users", "pass", str(n))
    except Exception as e:
        return _check("onboarded_users", "warn", f"query failed: {e.__class__.__name__}")


def _check_wizard_steps_skipped() -> dict:
    """Placeholder: count of wizard sessions with skipped steps.

    The first version may stub this at 0: we don't track
    per-session step-completion telemetry yet. Reporting 0 keeps the
    counter present so dashboards that consume it don't break later
    when we wire real measurement.
    """
    return _check("wizard_steps_skipped", "pass", "0")


def _check_tracked_but_unscraped_companies_count() -> dict:
    """Count of names in tracked_companies that aren't in COMPANIES.

    Surfaces the gap between user intent and the scraper roster so the
    maintainer can prioritise adding the most-wanted new ATSes. Hard
    fail is impossible here — even a query crash should warn, not
    block the doctor response.
    """
    try:
        from storage.db import get_conn
        from config.companies import COMPANIES
        scraped = {(n or "").lower() for c in COMPANIES
                   for n in (c.get("name"), *c.get("former_names", ()))}
        conn = get_conn(DB_PATH)
        try:
            row = conn.execute(
                "SELECT tracked_companies FROM user_profile WHERE id = 1"
            ).fetchone()
        finally:
            conn.close()
        if not row or not row[0]:
            return _check("tracked_but_unscraped_companies_count", "pass", "0")
        try:
            tracked = json.loads(row[0]) or []
        except Exception:
            tracked = []
        unscraped = [
            t for t in tracked
            if t and t.lower() not in scraped
        ]
        return _check(
            "tracked_but_unscraped_companies_count",
            "pass",
            str(len(unscraped)),
        )
    except Exception as e:
        return _check(
            "tracked_but_unscraped_companies_count",
            "warn",
            f"query failed: {e.__class__.__name__}",
        )


def _aggregate(checks: list) -> str:
    statuses = {c["status"] for c in checks}
    if "fail" in statuses:
        return "fail"
    if "warn" in statuses:
        return "warn"
    return "pass"


# Registry — tests can monkeypatch this list to inject fakes.
DOCTOR_CHECKS = [
    _check_db_connectivity,
    _check_scrapers_importable,
    _check_recent_scrape_run,
    _check_env_vars_present,
    _check_owner_email,
    _check_vault_dirs_writable,
    _check_disk_space,
    # Onboarding observability counters.
    _check_onboarded_users,
    _check_wizard_steps_skipped,
    _check_tracked_but_unscraped_companies_count,
]


# Every admin route needs the owner. A signed-in dashboard sends a Supabase
# JWT, so an API_SECRET-only check would lock the owner out.
gate_blueprint(admin_bp)


@admin_bp.route("/doctor", methods=["GET", "OPTIONS"])
def doctor():
    """Run all health probes; return per-check results + aggregated overall status."""
    if request.method == "OPTIONS":
        return "", 200

    checks = []
    for fn in DOCTOR_CHECKS:
        try:
            checks.append(fn())
        except Exception as e:
            log.exception("doctor check %s crashed", getattr(fn, "__name__", fn))
            checks.append(_check(getattr(fn, "__name__", "unknown"), "fail",
                                 f"check crashed: {e}"))

    return jsonify({
        "checks": checks,
        "overall": _aggregate(checks),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }), 200


def _scrape_in_progress_response():
    """Standard 409 envelope returned by every destructive op when a scrape is
    holding write locks. retry_after_seconds is a soft hint for the UI; the
    real watchdog timeout lives in core/scrape_status.WATCHDOG_SECONDS."""
    return jsonify({
        "error": "scrape_in_progress",
        "retry_after_seconds": 300,
    }), 409


@admin_bp.route("/purge-stale", methods=["POST", "OPTIONS"])
def purge_stale():
    """Permanently delete jobs that have been is_active=0 and unseen for >N hours.

    Default 96h matches the cycle-absence threshold (3 misses * ~hourly sweep
    + buffer). Refuses to run while a scrape is in progress so it cannot
    contend with the scraper's UPDATE traffic on the same rows.
    """
    if request.method == "OPTIONS":
        return "", 200

    if broker.is_running():
        return _scrape_in_progress_response()

    body = request.get_json(silent=True) or {}
    try:
        hours = int(body.get("hours", 96))
    except (TypeError, ValueError):
        return jsonify({"error": "hours must be an integer"}), 400
    # Reject zero/negative thresholds — these would delete every inactive job
    # ever recorded (or worse) and there's no legitimate operator scenario
    # for it from a confirm-dialog UI.
    if hours < 1:
        return jsonify({"error": "hours must be >= 1"}), 400

    try:
        purged = purge_inactive_jobs(DB_PATH, hours)
    except Exception as e:
        log.exception("purge-stale failed")
        return jsonify({"error": f"purge failed: {e.__class__.__name__}"}), 500

    log.info("Purged %d stale jobs older than %dh", purged, hours)
    return jsonify({"purged": purged, "hours_threshold": hours}), 200


@admin_bp.route("/clear-cache", methods=["POST", "OPTIONS"])
def clear_cache():
    """Run VACUUM on the SQLite DB to reclaim freelist space.

    VACUUM rewrites the entire database into a fresh file. Must be executed
    on a dedicated connection with isolation_level=None — sqlite3's default
    autocommit wrapper opens an implicit transaction around DML, and VACUUM
    is illegal inside an active transaction.

    Like purge-stale, refuses while a scrape is in progress: VACUUM takes an
    exclusive lock and would block (or be blocked by) the scraper's writes.
    """
    if request.method == "OPTIONS":
        return "", 200

    if broker.is_running():
        return _scrape_in_progress_response()

    if not os.path.exists(DB_PATH):
        return jsonify({"error": f"db not found at {DB_PATH}"}), 500

    # No worker-cached connection to close: every handler in server.py opens
    # a fresh sqlite3.Connection per request and closes it in a finally. If a
    # long-lived cached connection is ever introduced, pass it through
    # `vacuum_db(..., on_before_vacuum=...)` to close it before the rewrite.
    try:
        size_before, size_after = vacuum_db(DB_PATH)
    except Exception as e:
        log.exception("clear-cache VACUUM failed")
        return jsonify({"error": f"vacuum failed: {e.__class__.__name__}: {e}"}), 500

    reclaimed = max(size_before - size_after, 0)
    log.info("VACUUM reclaimed %d bytes (%d -> %d)", reclaimed, size_before, size_after)
    return jsonify({
        "bytes_reclaimed": reclaimed,
        "db_size_before": size_before,
        "db_size_after":  size_after,
    }), 200


@admin_bp.route("/reextract-skills", methods=["POST", "OPTIONS"])
def reextract_skills():
    """
    Re-run profile_manager.extract_skills_from_resume() over every row in
    resume_versions. Non-destructive: only the extracted_skills column is
    rewritten — resume_text, target_roles, etc. are untouched.

    Returns {"updated": N, "total": M, "errors": E}.
    """
    if request.method == "OPTIONS":
        return "", 200

    try:
        from storage.db import get_conn
        from storage.profile_manager import extract_skills_from_resume
    except Exception as e:
        log.exception("reextract-skills: import failure")
        return jsonify({"error": f"import failed: {e.__class__.__name__}"}), 500

    updated, errors = 0, 0
    now = datetime.now(timezone.utc).isoformat()

    conn = get_conn(DB_PATH)
    try:
        rows = conn.execute(
            "SELECT id, resume_text FROM resume_versions"
        ).fetchall()
        total = len(rows)
        for row in rows:
            row_id = row["id"]
            text = row["resume_text"] or ""
            try:
                skills = extract_skills_from_resume(text)
                conn.execute(
                    "UPDATE resume_versions SET extracted_skills = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(skills), now, row_id),
                )
                updated += 1
            except Exception as e:
                log.warning("reextract-skills: row id=%s failed (%s)", row_id, e.__class__.__name__)
                errors += 1
        conn.commit()
    finally:
        conn.close()

    log.info("reextract-skills: updated=%d total=%d errors=%d", updated, total, errors)
    return jsonify({"updated": updated, "total": total, "errors": errors}), 200


@admin_bp.route("/vault-reindex", methods=["POST", "OPTIONS"])
def vault_reindex():
    """
    Rebuild the resume vault TF-IDF index from disk. Re-reads every .txt file
    in resume_vault/text/ and recomputes term-document vectors. Read-only with
    respect to historical data — does not delete or rewrite any file.

    Returns {"indexed": N, "files_scanned": M, "duration_ms": int}.
    """
    if request.method == "OPTIONS":
        return "", 200

    try:
        from storage.resume_vault import rebuild_index
    except Exception as e:
        log.exception("vault-reindex: import failure")
        return jsonify({"error": f"import failed: {e.__class__.__name__}"}), 500

    started = time.monotonic()
    try:
        result = rebuild_index()
    except Exception as e:
        log.exception("vault-reindex: rebuild failed")
        return jsonify({"error": f"reindex failed: {e.__class__.__name__}"}), 500
    duration_ms = int((time.monotonic() - started) * 1000)

    payload = {
        "indexed": int(result.get("indexed", 0)),
        "files_scanned": int(result.get("files_scanned", 0)),
        "duration_ms": duration_ms,
    }
    log.info("vault-reindex: %s", payload)
    return jsonify(payload), 200


@admin_bp.route("/reset-onboarding", methods=["POST", "OPTIONS"])
def reset_onboarding():
    """Clear ``onboarded_at`` + ``skip_pin_acknowledged`` so the wizard
    re-fires on the next page load.

    Does NOT touch roles, dream_companies, vault, or
    PIN — the user gets to walk through the wizard again with their
    existing config carried in as defaults. (Defaults handling is the
    wizard's job; this endpoint just flips the gate.)
    """
    if request.method == "OPTIONS":
        return "", 200
    try:
        from storage.profile_manager import init_profile_tables
        from storage.db import get_conn
        init_profile_tables(DB_PATH)
        conn = get_conn(DB_PATH)
        try:
            conn.execute(
                "UPDATE user_profile SET onboarded_at = NULL, "
                "skip_pin_acknowledged = 0, updated_at = datetime('now') "
                "WHERE id = 1"
            )
            conn.commit()
        finally:
            conn.close()
        log.info("Onboarding reset — wizard will re-fire on next load")
        return jsonify({"status": "reset"}), 200
    except Exception as e:
        log.exception("reset-onboarding failed")
        return jsonify({"error": f"reset failed: {e.__class__.__name__}"}), 500


@admin_bp.after_request
def admin_cors(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = CORS_ALLOW_METHODS
    response.headers["Access-Control-Allow-Headers"] = CORS_ALLOW_HEADERS
    return response
