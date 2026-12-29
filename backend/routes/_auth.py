"""Shared auth helpers: the owner gate, cookie sessions, CSRF, Bearer.

JobScout is a one-owner tool, so every route that touches the owner's data
calls ONE function, ``require_owner(request)``. It accepts, in this order:

0. **OPTIONS** (CORS preflight) -- always allowed, browsers send it without
   credentials.

1. **Open (dev)** -- when neither ``API_SECRET`` nor ``SUPABASE_JWT_SECRET`` is
   set, every request passes. Configuring either one ends the open mode.

2. **Bearer API_SECRET** -- ``Authorization: Bearer <API_SECRET>``, compared in
   constant time. How ``tools/bulk_upload_to_render.py``, the scrape workflow
   and curl scripts authenticate. CSRF does not apply (no cookies involved),
   but a browser-set ``Origin`` must be in ``ALLOWED_ORIGINS`` when that list
   is set (see ``_bearer_request_is_safe``).

3. **Session cookie** -- ``jobscout_session=<signed-payload>``, set by
   ``POST /api/login`` after a valid PIN, 30 days. State-changing requests
   must also carry ``X-CSRF-Token`` matching the token inside the session.

4. **Supabase JWT** -- ``Authorization: Bearer <access token>`` signed with
   ``SUPABASE_JWT_SECRET`` (HS256, audience ``authenticated``). When
   ``OWNER_EMAIL`` is set (comma separated, case-insensitive) the token's
   ``email`` claim must be in it; anyone else who signed up gets 403. When
   ``OWNER_EMAIL`` is unset every valid token passes, and the admin doctor
   warns about it.

Missing or invalid credentials answer 401. A valid JWT for a non-owner, a bad
CSRF token and a blocked Bearer origin answer 403.

The signed cookie uses ``itsdangerous.URLSafeTimedSerializer`` -- Flask's
own session signing primitive, transitive dep, no new package. Signature
key precedence: ``SESSION_SECRET_KEY`` env -> ``API_SECRET`` env ->
file-backed shared fallback (multi-worker safe in dev; production hard-
fails if neither env var is set).

Multi-worker safety: under gunicorn's pre-fork model each forked worker
imports modules fresh, so a ``secrets.token_hex()`` generated at import time
would yield a DIFFERENT key per worker. A user logs in on worker 1 and the
next request hits worker 2 -> signature check fails -> random 401s under
load. The fallback key is therefore persisted to a shared file
(``SESSION_KEY_FILE`` env, default ``~/.jobscout/session-key``) written
atomically by the first worker and read by the rest, so every worker signs
and verifies with the same key.

API surface -- ``require_owner(request)`` returns:

* ``None`` if the request is authorised (continue)
* a ``(json, status)`` tuple if not (return directly)

On success it also records who called on ``flask.g`` (``auth_method``,
``user_id``, ``email``). ``owner_required`` wraps it as a view decorator; a
blueprint that is private as a whole calls it from ``before_request``.
"""
from __future__ import annotations

import functools
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from typing import Optional, Tuple

import flask
import jwt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from middleware.supabase_auth import decode_supabase_token

log = logging.getLogger(__name__)

# Cookie + header names. Centralised so tests, docs, and the frontend
# don't drift from the server.
SESSION_COOKIE_NAME = "jobscout_session"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_FIELD_NAME = "csrf"  # key inside the signed cookie payload

# 30 days — matches Set-Cookie Max-Age. Re-validated server-side on every
# request via ``SignatureExpired`` so a stolen cookie auto-expires.
SESSION_MAX_AGE_SECONDS = 30 * 24 * 60 * 60

_BEARER_RE = re.compile(r"^Bearer\s+(\S+)\s*$", re.IGNORECASE)

# Env vars that flag this process as running in production. Any one being
# truthy means "production" — when neither SESSION_SECRET_KEY nor
# API_SECRET is set in that mode, we hard-fail rather than silently
# minting a fallback key (which under multi-worker gunicorn would give
# every worker its own key and cause random session invalidation).
_PRODUCTION_ENV_FLAGS = (
    ("JOBSCOUT_ENV", ("production", "prod")),
    ("FLASK_ENV", ("production", "prod")),
    ("RENDER", ("true", "1", "yes")),     # Render sets RENDER=true
    ("DYNO", None),                        # Heroku sets DYNO=web.1 etc.
)

# Default location for the shared fallback key. ``~/.jobscout/session-key``
# beats the previous ``/tmp/jobscout-session-key`` on two counts:
#   1. ``/tmp`` is world-writable — a local unprivileged user could
#      pre-create the path as a symlink to a file they own; the chmod
#      0600 then applies to *their* file and the rename follows the
#      symlink (the parent dir is what matters).
#   2. ``/tmp`` is typically tmpfs and gets cleaned at boot. Stored
#      under the home dir, the key survives reboots so local-dev
#      sessions don't invalidate every morning.
# Operators can override via SESSION_KEY_FILE to pin a different path
# (e.g. ``/var/lib/jobscout/session.key`` for system-wide installs).
_DEFAULT_KEY_DIR = os.path.expanduser("~/.jobscout")
_DEFAULT_KEY_FILE = os.path.join(_DEFAULT_KEY_DIR, "session-key")

# Process-local memoisation so we don't re-read the key file on every
# request. Guarded by a lock so concurrent first-touch from multiple
# threads doesn't race the file write.
_FALLBACK_KEY_CACHE: Optional[str] = None
_FALLBACK_KEY_LOCK = threading.Lock()


def _is_production() -> bool:
    """Truthy when any production-marker env var is set."""
    for name, truthy_vals in _PRODUCTION_ENV_FLAGS:
        val = os.environ.get(name, "").strip().lower()
        if not val:
            continue
        if truthy_vals is None:
            return True  # presence alone is enough (DYNO)
        if val in truthy_vals:
            return True
    return False


def _key_file_path() -> str:
    """Resolve the shared fallback key file path (env-overridable)."""
    return os.environ.get("SESSION_KEY_FILE", "").strip() or _DEFAULT_KEY_FILE


def _load_or_create_fallback_key() -> str:
    """Read the shared fallback key from disk, generating + persisting it
    on first call. Multi-worker safe: each worker that races to create
    the file uses an atomic rename so the last writer wins without
    leaving a partial file visible to readers, and any worker that finds
    the file already populated reads the existing key.

    Cached in module state after the first successful read so the file
    is touched at most once per worker process.
    """
    global _FALLBACK_KEY_CACHE
    if _FALLBACK_KEY_CACHE is not None:
        return _FALLBACK_KEY_CACHE

    with _FALLBACK_KEY_LOCK:
        # Re-check after acquiring the lock in case another thread won.
        if _FALLBACK_KEY_CACHE is not None:
            return _FALLBACK_KEY_CACHE

        path = _key_file_path()

        # Fast path: file already exists from a previous worker / start.
        try:
            with open(path, "r", encoding="ascii") as fh:
                existing = fh.read().strip()
            if existing and len(existing) >= 32:
                _FALLBACK_KEY_CACHE = existing
                return existing
        except FileNotFoundError:
            pass
        except OSError as e:  # pragma: no cover — defensive
            log.warning("could not read session key file %s: %s", path, e)

        # Slow path: generate a new key and persist it atomically. We
        # write to a temp file in the same directory then rename — POSIX
        # rename is atomic so concurrent workers either see the old file
        # (none) or the new file (complete), never a half-written one.
        new_key = secrets.token_hex(32)
        try:
            dir_ = os.path.dirname(path) or "."
            # mode=0o700 on the dir prevents the symlink-pre-creation
            # attack: even if the path inside is world-writable on the
            # filesystem, the parent dir restricts who can stat/list/
            # cd into it. Existing dirs keep their permissions.
            os.makedirs(dir_, mode=0o700, exist_ok=True)
            try:
                os.chmod(dir_, 0o700)
            except OSError:
                pass  # best-effort on non-POSIX
            fd, tmp_path = tempfile.mkstemp(
                prefix=".jobscout-session-key.", dir=dir_
            )
            try:
                with os.fdopen(fd, "w", encoding="ascii") as fh:
                    fh.write(new_key)
                # Restrict to owner — the key is sensitive.
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass  # best-effort on non-POSIX
                os.replace(tmp_path, path)
            except Exception:
                # Clean up tmp file if rename failed.
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise

            # Re-read after rename in case another worker beat us — we
            # want every worker to converge on the same value.
            try:
                with open(path, "r", encoding="ascii") as fh:
                    final_key = fh.read().strip()
                if final_key and len(final_key) >= 32:
                    _FALLBACK_KEY_CACHE = final_key
                    log.warning(
                        "auth: using file-backed fallback signing key at %s — "
                        "set SESSION_SECRET_KEY in production",
                        path,
                    )
                    return final_key
            except OSError:
                pass
        except OSError as e:
            # No silent process-local fallback here — that would re-
            # introduce the multi-worker bug this whole function exists
            # to fix. If we can't persist the key, the operator MUST
            # know via a hard failure rather than via random 401s in
            # production logs days later. Raise with a remediation
            # pointer so the cause is obvious from the traceback.
            raise RuntimeError(
                f"auth: could not persist session key to {path}: {e}. "
                "Set SESSION_KEY_FILE to a writable path or export "
                "SESSION_SECRET_KEY directly to skip the file-backed "
                "fallback entirely."
            ) from e

        # Defensive: if we reach here without returning a key, raise
        # rather than caching None. Shouldn't be possible given the
        # branching above, but make the failure mode explicit.
        raise RuntimeError(
            f"auth: session key file at {path} ended up empty after "
            "atomic write — refusing to mint per-worker keys"
        )


def _fallback_key() -> str:
    """Return the fallback signing key, hard-failing in production.

    In production (any of JOBSCOUT_ENV / FLASK_ENV / RENDER / DYNO set),
    a missing SESSION_SECRET_KEY *and* missing API_SECRET is a config
    error — silently generating a key would cause random logouts as
    workers cycle. Raise loudly so the operator sees it at startup.
    """
    if _is_production():
        raise RuntimeError(
            "auth: refusing to mint a fallback signing key in production. "
            "Set SESSION_SECRET_KEY (preferred) or API_SECRET in the "
            "environment so all gunicorn workers share the same key."
        )
    return _load_or_create_fallback_key()

# State-changing methods that require CSRF for cookie auth. GET/HEAD/
# OPTIONS are exempt because they're considered safe per RFC 7231 §4.2.1
# and CORS already prevents cross-origin cookie sends without preflight.
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _signing_key() -> str:
    """Resolve the cookie signing key — env first, then fallback.

    Read live so pytest fixtures that ``monkeypatch.setenv`` take effect
    without re-importing. The microsecond cost is negligible compared
    to the SQLite + IO work that follows every authenticated request.

    Precedence:
      1. ``SESSION_SECRET_KEY`` (explicit, recommended for production)
      2. ``API_SECRET`` (re-used so single-secret deployments still work)
      3. Shared file-backed fallback (dev only — see ``_fallback_key``)
    """
    explicit = (
        os.environ.get("SESSION_SECRET_KEY", "").strip()
        or os.environ.get("API_SECRET", "").strip()
    )
    if explicit:
        return explicit
    return _fallback_key()


def _api_secret() -> str:
    """Live read of API_SECRET (matches the pattern in core.config.check_api_secret)."""
    return os.environ.get("API_SECRET", "").strip()


def _serializer() -> URLSafeTimedSerializer:
    """Fresh serializer per call so key rotation via env var takes effect."""
    return URLSafeTimedSerializer(_signing_key(), salt="jobscout-session-v1")


def issue_session() -> Tuple[str, str]:
    """Mint a fresh signed session token + CSRF token.

    Returns ``(cookie_value, csrf_token)``. The CSRF token is embedded
    in the cookie payload so the server can compare it against the
    client-provided header without storing per-session state.
    """
    csrf = secrets.token_urlsafe(24)
    payload = {
        CSRF_FIELD_NAME: csrf,
        "iat": int(time.time()),
    }
    cookie = _serializer().dumps(payload)
    return cookie, csrf


def read_session(cookie_value: str) -> Optional[dict]:
    """Verify + decode a session cookie.

    Returns the payload dict (with ``csrf`` and ``iat``) when the
    signature is valid and the cookie is within ``SESSION_MAX_AGE_SECONDS``.
    Returns ``None`` for tampered, expired, or missing cookies — callers
    treat ``None`` as "not authenticated" without distinguishing why.
    """
    if not cookie_value:
        return None
    try:
        return _serializer().loads(
            cookie_value, max_age=SESSION_MAX_AGE_SECONDS
        )
    except SignatureExpired:
        log.info("session cookie expired")
        return None
    except BadSignature:
        log.warning("session cookie failed signature check")
        return None
    except Exception as e:  # pragma: no cover — defensive
        log.warning("session cookie decode failed: %s", e)
        return None


def _bearer_request_is_safe(request) -> bool:
    """Guard the "Bearer skips CSRF" path against XSS-via-localStorage.

    Threat: an XSS payload in the dashboard can read
    ``localStorage["vault_token"]`` and then issue ``Authorization:
    Bearer ...`` requests. Because Bearer auth bypasses CSRF (the
    standard design — machine clients have no cookies to protect), an
    attacker who exfiltrated only the token can mount fully-authorised
    cross-site writes. The cookie CSRF check is useless here.

    Defence: when a Bearer request also carries a browser-set ``Origin``
    or ``Sec-Fetch-Site`` header, require the ``Origin`` to be in
    ``ALLOWED_ORIGINS``. Browsers set ``Origin`` on all cross-origin
    POST / PUT / PATCH / DELETE (and on same-origin POST too in
    practice); curl / Python ``requests`` / the ``bulk_upload_to_render``
    CLI do not, so the legitimate machine-to-machine path is unaffected.

    Rules:
      * No ``Origin`` AND no ``Sec-Fetch-Site`` → CLI / proxy caller →
        pass.
      * ``Origin`` present and matches one of ``ALLOWED_ORIGINS`` →
        legitimate browser caller (dashboard itself) → pass.
      * ``Origin`` present and ``ALLOWED_ORIGINS`` unset → dev / single-
        origin deploy → pass with a one-time WARN log so operators set
        the allowlist before production.
      * ``Origin`` present but NOT in the allowlist → likely XSS or
        cross-site abuse → reject.

    Safe methods (GET / HEAD / OPTIONS) are exempt; they can't be
    weaponised for state changes anyway.
    """
    if request.method not in _STATE_CHANGING_METHODS:
        return True

    origin = request.headers.get("Origin", "").strip()
    sec_fetch_site = request.headers.get("Sec-Fetch-Site", "").strip()

    # Pure machine caller — neither header present.
    if not origin and not sec_fetch_site:
        return True

    # Browser caller. If the deploy hasn't configured an allowlist,
    # we degrade to "warn but allow" so dev workflows don't break;
    # production operators get a loud log line to fix it.
    allowed = _allowed_origins()
    if not allowed:
        if not _bearer_request_is_safe._warned_no_allowlist:  # type: ignore[attr-defined]
            log.warning(
                "Bearer request from browser context (Origin=%r) but "
                "ALLOWED_ORIGINS is unset — set it in production to block "
                "XSS-via-localStorage Bearer forgery",
                origin or "<missing>",
            )
            _bearer_request_is_safe._warned_no_allowlist = True  # type: ignore[attr-defined]
        return True

    if origin and origin in allowed:
        return True

    log.warning(
        "Bearer request rejected: Origin=%r not in ALLOWED_ORIGINS (browser "
        "context detected via Origin or Sec-Fetch-Site header)",
        origin or "<missing>",
    )
    return False


# Initialise the one-time-warn flag as a function attribute. Cheaper
# than a module global with a lock — re-entrance is fine, we just
# don't want to spam the log on every request.
_bearer_request_is_safe._warned_no_allowlist = False  # type: ignore[attr-defined]


def _allowed_origins() -> list[str]:
    """Resolve ALLOWED_ORIGINS live so operator-changed values take effect
    without restart (matches the rest of this module's live-env pattern).
    """
    raw = os.environ.get("ALLOWED_ORIGINS", "").strip()
    if not raw:
        return []
    return [o.strip() for o in raw.split(",") if o.strip()]


def _cookie_matches(request) -> Optional[dict]:
    """Return the decoded session payload when the cookie is valid."""
    return read_session(request.cookies.get(SESSION_COOKIE_NAME, ""))


def _csrf_ok(request, session: dict) -> bool:
    """Constant-time CSRF compare between session payload and header."""
    expected = session.get(CSRF_FIELD_NAME, "")
    provided = request.headers.get(CSRF_HEADER_NAME, "")
    if not expected or not provided:
        return False
    return secrets.compare_digest(
        expected.encode("utf-8"), provided.encode("utf-8")
    )


def _jwt_secret() -> str:
    """Live read of SUPABASE_JWT_SECRET (sign-in is on when it is set)."""
    return os.environ.get("SUPABASE_JWT_SECRET", "").strip()


def owner_emails() -> frozenset:
    """Lower-cased addresses in OWNER_EMAIL (comma separated). Empty = unset."""
    raw = os.environ.get("OWNER_EMAIL", "")
    return frozenset(e.strip().lower() for e in raw.split(",") if e.strip())


def _remember_caller(method: str, user_id: str = "", email: str = "") -> None:
    """Record who passed the gate for the rest of the request."""
    if flask.has_app_context():
        flask.g.auth_method = method
        if user_id:
            flask.g.user_id = user_id
            flask.g.email = email


def _session_or_none(request) -> Optional[dict]:
    """The decoded session cookie, or None. Never raises.

    Without SESSION_SECRET_KEY or API_SECRET a production process cannot
    sign cookies at all (``_fallback_key`` refuses). A cookie that arrives in
    that setup is simply not a valid session.
    """
    if not request.cookies.get(SESSION_COOKIE_NAME, ""):
        return None
    try:
        return _cookie_matches(request)
    except RuntimeError:
        return None


def require_owner(request) -> Optional[Tuple[dict, int]]:
    """The one gate for routes that touch the owner's data.

    Returns ``None`` when the request is allowed. Otherwise returns a
    ``(body_dict, status_int)`` tuple the caller can ``jsonify`` and return
    directly:

        deny = require_owner(request)
        if deny is not None:
            body, status = deny
            return jsonify(body), status

    See the module docstring for the order and rules. Status codes:

    * 401 ``unauthorized`` -- no credentials, a wrong secret, a bad cookie or
      a JWT that fails verification. 401 ``token_expired`` for an expired JWT
      so the dashboard can say "sign in again".
    * 403 ``not_owner`` -- a valid JWT whose email is not in OWNER_EMAIL.
    * 403 ``csrf_token_invalid`` -- valid cookie, missing or wrong CSRF header
      on a state-changing request.
    * 403 ``origin_not_allowed`` -- API_SECRET Bearer from a browser origin
      that is not in ALLOWED_ORIGINS.
    """
    if request.method == "OPTIONS":
        return None

    api_secret = _api_secret()
    jwt_secret = _jwt_secret()

    # Open development mode: nothing is configured, nothing is protected.
    if not api_secret and not jwt_secret:
        _remember_caller("dev")
        return None

    match = _BEARER_RE.match(request.headers.get("Authorization", ""))
    token = match.group(1) if match else ""

    # API_SECRET Bearer (constant-time compare).
    if api_secret and token and secrets.compare_digest(
        token.encode("utf-8"), api_secret.encode("utf-8")
    ):
        if not _bearer_request_is_safe(request):
            return ({"error": "origin_not_allowed"}, 403)
        _remember_caller("secret", "scraper", "scraper@internal")
        return None

    # Signed session cookie. A cookie with a bad CSRF header is remembered but
    # does not stop a valid JWT on the same request from passing below.
    csrf_failed = False
    session = _session_or_none(request)
    if session is not None:
        if request.method not in _STATE_CHANGING_METHODS or _csrf_ok(request, session):
            _remember_caller("cookie")
            return None
        csrf_failed = True

    # Supabase JWT of the owner.
    if token and jwt_secret:
        try:
            claims = decode_supabase_token(token, jwt_secret)
        except jwt.ExpiredSignatureError:
            return ({"error": "token_expired"}, 401)
        except jwt.InvalidTokenError:
            claims = None
        if claims is not None:
            email = str(claims.get("email") or "").strip().lower()
            owners = owner_emails()
            if owners and email not in owners:
                log.warning("owner gate: valid JWT for a non-owner refused on %s", request.path)
                return ({"error": "not_owner"}, 403)
            _remember_caller("jwt", str(claims["sub"]), email)
            return None

    if csrf_failed:
        return ({"error": "csrf_token_invalid"}, 403)
    return ({"error": "unauthorized"}, 401)


def gate_blueprint(blueprint, public_paths=()):
    """Put the owner gate in front of EVERY route of a blueprint.

    Registers a ``before_request`` hook, so a route added to the blueprint
    later is protected without anyone remembering to call the gate. Paths in
    ``public_paths`` (exact match) skip it. OPTIONS preflights pass inside
    ``require_owner``. Denials are logged with the source address and path
    (never the credential) so brute-force attempts are visible.
    """
    public = frozenset(public_paths)

    @blueprint.before_request
    def _owner_gate():
        if flask.request.path in public:
            return None
        deny = require_owner(flask.request)
        if deny is None:
            return None
        body, status = deny
        log.warning(
            "owner gate refused (%s) from %s for %s",
            status, flask.request.remote_addr, flask.request.path,
        )
        return flask.jsonify(body), status

    return blueprint


def owner_required(view):
    """View decorator form of ``require_owner`` for single routes."""

    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        deny = require_owner(flask.request)
        if deny is not None:
            body, status = deny
            return flask.jsonify(body), status
        return view(*args, **kwargs)

    return wrapper


def current_session(request) -> Optional[dict]:
    """Return the decoded session payload for the request, or None.

    Distinct from ``require_owner`` — this is a non-failing probe for
    routes that want to behave differently for cookie-vs-Bearer callers
    (e.g. emitting CSRF tokens only when the caller is browser-based).
    """
    return _cookie_matches(request)


def set_session_cookie_headers(cookie_value: str) -> dict:
    """Build the headers needed to set the session cookie.

    Flask routes pre-PR #94 returned ``Response`` objects with
    ``set_cookie``; the existing route style here returns
    ``(jsonify(...), status, headers_dict)``. Returning the headers as
    a dict so the route can splat ``{**base, **set_session_cookie_headers(c)}``
    instead of constructing a Response. ``Set-Cookie`` is a multi-value
    header, but we only set one — a dict suffices.
    """
    parts = [
        f"{SESSION_COOKIE_NAME}={cookie_value}",
        "Path=/",
        f"Max-Age={SESSION_MAX_AGE_SECONDS}",
        "HttpOnly",
        "SameSite=Lax",
    ]
    if os.environ.get("COOKIE_SECURE", "").lower() in ("1", "true", "yes"):
        parts.append("Secure")
    return {"Set-Cookie": "; ".join(parts)}


def clear_session_cookie_headers() -> dict:
    """Build the Set-Cookie header to clear the session (logout)."""
    parts = [
        f"{SESSION_COOKIE_NAME}=",
        "Path=/",
        "Max-Age=0",
        "HttpOnly",
        "SameSite=Lax",
    ]
    return {"Set-Cookie": "; ".join(parts)}
