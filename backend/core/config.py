"""Shared backend configuration — environment-driven constants.

Extracted from server.py to split up the server.py monolith.
Module-leaf by design: anything else can import from here, but
this module imports only from the stdlib. Keeps the dependency graph
acyclic so new route blueprints don't have to ``import server``.

Environment variables consumed:
  DB_PATH        — SQLite database path (default: backend/jobscout.db)
  FAST_INTERVAL  — seconds between background scrape cycles (default: 300)
  PRIVATE_INTERVAL - seconds between reads of the private companies (default:
                   21600, at least 3600). Only where COLLECT_PRIVATE is on,
                   which core/private.py reads.
  PORT           — HTTP port (default: 10000, matches Render)
  API_SECRET     — Bearer-token gate for write endpoints (optional;
                   when unset, auth is bypassed = dev mode)
  ENABLED_ATS    - comma list of ATS types to scrape (default:
                   greenhouse,lever,ashby,workday,bamboohr,careers_page,eightfold)
  SCRAPE_BROWSER - "1" also scrapes the browser-only career pages
  SCRAPE_ONLY    - comma list of company names to scrape (empty: all)
  SCRAPE_DELAY   - seconds to wait between companies (default: 1.0)
"""
import os
import re
import secrets

# Path to backend/ so the default DB sits alongside the package.
_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DB_PATH = os.environ.get("DB_PATH", os.path.join(_BACKEND_DIR, "jobscout.db"))
FAST_INTERVAL = int(os.environ.get("FAST_INTERVAL", "300"))
PRIVATE_INTERVAL = max(3600, int(os.environ.get("PRIVATE_INTERVAL", "21600")))
PORT = int(os.environ.get("PORT", "10000"))

# .strip() so trailing whitespace from .env files / shell exports doesn't
# silently invalidate every auth attempt with a mysterious 401.
API_SECRET = os.environ.get("API_SECRET", "").strip()



def _comma_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


# SmartRecruiters is off by default: its API robots.txt disallows generic agents.
# Stored postings of a board type left out here close once unseen for 96 hours.
ENABLED_ATS = tuple(
    name.lower()
    for name in _comma_list(
        os.environ.get("ENABLED_ATS")
        or "greenhouse,lever,ashby,workday,bamboohr,careers_page,eightfold"
    )
)


# The scrape settings below are read on each call, so a value set after import
# (main.py --delay) still applies.
def scrape_browser_enabled() -> bool:
    return os.environ.get("SCRAPE_BROWSER") == "1"


def scrape_only() -> list[str]:
    """Company names to limit a run to; empty means no filter."""
    return _comma_list(os.environ.get("SCRAPE_ONLY", ""))


def scrape_delay() -> float:
    return float(os.environ.get("SCRAPE_DELAY", "1.0"))


# CORS values shared by the app-level hook in server.py and by the vault and
# admin blueprints, which set their own. PATCH is used by the application
# tracker; X-CSRF-Token is sent with cookie-authenticated writes.
CORS_ALLOW_METHODS = "GET, POST, PATCH, DELETE, OPTIONS"
CORS_ALLOW_HEADERS = "Content-Type, Authorization, X-CSRF-Token"

# RFC 7235: auth scheme is case-insensitive ("Bearer" / "bearer" / "BEARER"
# all valid). Pre-compiled so the per-request hot path is one regex match.
_BEARER_RE = re.compile(r"^Bearer\s+(\S+)\s*$", re.IGNORECASE)


def check_api_secret(request) -> bool:
    """Returns True if the request is authorized (or no secret is configured).

    Hardened against:
    - Bearer scheme case (RFC 7235): "bearer", "Bearer", "BEARER" all match.
    - Timing side-channels: ``secrets.compare_digest`` runs in constant time
      so an attacker can't probe the secret byte-by-byte over many requests.

    Reads ``os.environ`` live on each call rather than the module-level
    ``API_SECRET`` constant. This matters because pytest fixtures (and
    operators rotating secrets without process restart) expect
    ``monkeypatch.setenv("API_SECRET", "...")`` to take effect immediately.
    Microsecond cost is negligible compared to the DB / IO work that
    follows. The module-level constant is kept for startup-time uses
    (e.g. logging "API_SECRET is unset" warnings) where the at-import
    value is the right semantic.

    Takes the Flask ``request`` object as a parameter rather than importing
    it at module level so this module stays Flask-free (testable without a
    Flask context, no implicit thread-local dependency).
    """
    live_secret = os.environ.get("API_SECRET", "").strip()
    if not live_secret:
        return True  # dev mode passthrough
    m = _BEARER_RE.match(request.headers.get("Authorization", ""))
    if not m:
        return False
    token = m.group(1)
    return secrets.compare_digest(token.encode("utf-8"), live_secret.encode("utf-8"))
