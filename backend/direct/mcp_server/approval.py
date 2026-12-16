"""Verify/consume side of the human approval gate.

A one-time approval code is minted ONLY by the human CLI
(``python -m direct approve <url>``, see ``direct/commands/approve.py``).  This
module holds what the agent-facing tools need to *check* a code, and nothing
that can create one: there is deliberately no mint function in this file, in
``tools.py`` or in ``server.py`` (a test enforces it).

Storage uses the foundation ``kv`` table.  Per role url (keyed by the sha256 of
the url, so a code is bound to exactly one url):

* ``approval:<digest>``       JSON ``{salt, hash, minted_at, expires_at, used}``;
  the code itself is never stored, only a salted PBKDF2 hash of it.
* ``approval_fail:<digest>``  consecutive failed attempts for that url; after
  :data:`MAX_FAILED_ATTEMPTS` the url is locked until the human mints again.
* ``approval_req:<digest>``   the agent's approval request (agent id + note),
  shown to the human by ``approve --list``.

:func:`verify_and_consume` must run inside ``store.transaction(conn)`` so the
check and the one-time consumption are atomic across processes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any, Optional

from direct.models import iso_utc

#: Lifetime of a minted code.
APPROVAL_TTL_SECONDS = 15 * 60
#: Consecutive wrong/expired/used attempts per url before it is locked.
MAX_FAILED_ATTEMPTS = 5
#: Characters in a code (Crockford base32 without I, L, O, U), shown as XXXXX-XXXXX.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 10
PBKDF2_ITERATIONS = 60_000

_CODE_RE = re.compile(r"^[0-9A-Z]{%d}$" % CODE_LENGTH)


def url_digest(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:40]


def record_key(url: str) -> str:
    return "approval:" + url_digest(url)


def fail_key(url: str) -> str:
    return "approval_fail:" + url_digest(url)


def request_key(url: str) -> str:
    return "approval_req:" + url_digest(url)


def lease_key(url: str) -> str:
    return "claim_lease:" + url_digest(url)


def normalize_code(code: Any) -> Optional[str]:
    """Upper-case, drop hyphens/spaces; None when it cannot be a code."""
    if not isinstance(code, str) or len(code) > 64:
        return None
    text = re.sub(r"[\s-]+", "", code).upper()
    return text if _CODE_RE.match(text) else None


def hash_code(code: str, salt_hex: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", code.encode("ascii"), bytes.fromhex(salt_hex), PBKDF2_ITERATIONS
    ).hex()


def kv_get(conn, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def kv_delete(conn, key: str) -> None:
    conn.execute("DELETE FROM kv WHERE key = ?", (key,))


def _fail_count(conn, url: str) -> int:
    try:
        return int(kv_get(conn, fail_key(url)) or 0)
    except ValueError:
        return 0


def _set_fail_count(conn, url: str, n: int, ts: str) -> None:
    conn.execute(
        "INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (fail_key(url), str(n), ts),
    )


def is_locked(conn, url: str) -> bool:
    return _fail_count(conn, url) >= MAX_FAILED_ATTEMPTS


def has_active_code(conn, url: str, now: Any) -> bool:
    """True when an unexpired, unused code exists for the url (never the code)."""
    raw = kv_get(conn, record_key(url))
    if not raw:
        return False
    try:
        rec = json.loads(raw)
    except ValueError:
        return False
    return (not rec.get("used")) and str(rec.get("expires_at", "")) > (iso_utc(now) or "")


def verify_and_consume(conn, url: str, code: Any, now: Any) -> str:
    """Check ``code`` for ``url`` and consume it.  Returns ``""`` on success,
    otherwise a reason: ``locked``, ``bad_format``, ``no_code``, ``used``,
    ``expired`` or ``mismatch``.  Call inside ``store.transaction(conn)``.

    Every failure except ``locked`` counts toward the url's lockout; a success
    consumes the code (single use, compare-and-swap) and resets the counter.
    """
    ts = iso_utc(now) or ""
    fails = _fail_count(conn, url)
    if fails >= MAX_FAILED_ATTEMPTS:
        return "locked"
    reason = ""
    normalized = normalize_code(code)
    raw = kv_get(conn, record_key(url))
    rec: dict = {}
    if normalized is None:
        reason = "bad_format"
    elif not raw:
        reason = "no_code"
    else:
        try:
            rec = json.loads(raw)
            if rec.get("used"):
                reason = "used"
            elif str(rec["expires_at"]) <= ts:
                reason = "expired"
            elif not hmac.compare_digest(hash_code(normalized, rec["salt"]), str(rec["hash"])):
                reason = "mismatch"
        except (ValueError, KeyError, TypeError):
            reason = "no_code"
    if reason:
        _set_fail_count(conn, url, fails + 1, ts)
        return reason
    rec["used"] = True
    rec["used_at"] = ts
    cur = conn.execute(
        "UPDATE kv SET value = ?, updated_at = ? WHERE key = ? AND value = ?",
        (json.dumps(rec, sort_keys=True), ts, record_key(url), raw),
    )
    if cur.rowcount != 1:  # lost a race: someone else consumed it
        _set_fail_count(conn, url, fails + 1, ts)
        return "used"
    _set_fail_count(conn, url, 0, ts)
    return ""


def revoke(conn, url: str) -> None:
    """Drop any outstanding code for the url (never mints)."""
    kv_delete(conn, record_key(url))
