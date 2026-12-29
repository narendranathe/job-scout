"""Supabase JWT helpers.

``require_auth`` and ``check_auth`` only prove that a token is a valid sign-in
for this Supabase project, so anyone who signs up passes. They do NOT check the
owner. Routes use ``routes._auth.require_owner`` instead, which adds the
OWNER_EMAIL rule and accepts the other credentials too.
"""
import os, functools, flask, jwt


def decode_supabase_token(token, secret):
    """Verify a Supabase access token and return its claims.

    HS256 only, audience ``authenticated``, and both ``exp`` and ``sub`` must
    be present (a token that never expires is not accepted). Raises a
    ``jwt.InvalidTokenError`` subclass on any problem; an expired token raises
    ``jwt.ExpiredSignatureError``. Shared by the decorator below and by the
    owner gate in ``routes/_auth.py``.
    """
    return jwt.decode(
        token,
        secret,
        algorithms=["HS256"],
        audience="authenticated",
        options={"require": ["exp", "sub"]},
    )


def require_auth(f):
    @functools.wraps(f)
    def decorated(*args, **kwargs):
        auth_header = flask.request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return flask.jsonify({"error": "authorization required"}), 401
        token = auth_header[7:]
        api_secret = os.environ.get("API_SECRET")
        if api_secret and token == api_secret:
            flask.g.user_id = "scraper"
            flask.g.email = "scraper@internal"
            return f(*args, **kwargs)
        supabase_secret = os.environ.get("SUPABASE_JWT_SECRET")
        if not supabase_secret:
            return flask.jsonify({"error": "server misconfigured: missing SUPABASE_JWT_SECRET"}), 500
        try:
            payload = decode_supabase_token(token, supabase_secret)
            flask.g.user_id = payload["sub"]
            flask.g.email = payload.get("email", "")
            return f(*args, **kwargs)
        except jwt.ExpiredSignatureError:
            return flask.jsonify({"error": "token expired"}), 401
        except jwt.InvalidTokenError:
            return flask.jsonify({"error": "invalid token"}), 401
    return decorated


def check_auth():
    """Function-call version of require_auth for use in before_request hooks.

    Sets flask.g.user_id and flask.g.email on success.
    Returns None on success, or a flask Response tuple (response, status_code) on failure.
    """
    auth_header = flask.request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return flask.jsonify({"error": "authorization required"}), 401
    token = auth_header[7:]
    api_secret = os.environ.get("API_SECRET")
    if api_secret and token == api_secret:
        flask.g.user_id = "scraper"
        flask.g.email = "scraper@internal"
        return None
    supabase_secret = os.environ.get("SUPABASE_JWT_SECRET")
    if not supabase_secret:
        return flask.jsonify({"error": "server misconfigured: missing SUPABASE_JWT_SECRET"}), 500
    try:
        payload = decode_supabase_token(token, supabase_secret)
        flask.g.user_id = payload["sub"]
        flask.g.email = payload.get("email", "")
        return None
    except jwt.ExpiredSignatureError:
        return flask.jsonify({"error": "token expired"}), 401
    except jwt.InvalidTokenError:
        return flask.jsonify({"error": "invalid token"}), 401
