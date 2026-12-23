"""State owned by the scheduler package (tables created with CREATE TABLE IF NOT EXISTS).

Two tables, both additive to the foundation schema:

* ``scheduler_alarms``     one row per alarm key (open or resolved); see ``alarms.py``
* ``scheduler_deliveries`` one row per delivery attempt group; no message text and
  no webhook/token is ever stored (only the exception *class name* on failure)

The digest watermark and the heartbeat date live in the foundation ``kv`` table
(``scheduler.*`` keys).
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from direct.models import iso_utc

log = logging.getLogger(__name__)

KV_LAST_DIGEST = "scheduler.last_digest_at"
KV_LAST_HEARTBEAT_DATE = "scheduler.last_heartbeat_date"
KV_ALARMS_LAST_RUN = "scheduler.alarms_last_run_id"

ENV_PASSPHRASE = "DIRECT_STATE_PASSPHRASE"
ENV_STATE_UNPROTECTED = "DIRECT_STATE_UNPROTECTED"
ENV_STATE_UNPROTECTED_REASON = "DIRECT_STATE_UNPROTECTED_REASON"
ENV_STATE_PROTECTION = "DIRECT_STATE_PROTECTION"
STATE_PLAIN_NAME = "direct.db"
STATE_ENCRYPTED_NAME = "direct.db.enc"
MIN_PASSPHRASE_LENGTH = 16
CODE_NO_PASSPHRASE = "no_passphrase"
CODE_PASSPHRASE_TOO_SHORT = "passphrase_too_short"
CODE_NO_OPENSSL = "no_openssl"

SCHEMA = """
CREATE TABLE IF NOT EXISTS scheduler_alarms (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    company TEXT,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT,
    context TEXT,
    first_raised_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_notified_at TEXT,
    notify_count INTEGER NOT NULL DEFAULT 0,
    resolved_at TEXT,
    resolved_notified_at TEXT
);
CREATE TABLE IF NOT EXISTS scheduler_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    channel TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    ok INTEGER NOT NULL,
    chunks_sent INTEGER NOT NULL DEFAULT 0,
    chunks_total INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
"""


def ensure_tables(conn: sqlite3.Connection) -> None:
    """Create this package's tables (idempotent)."""
    for stmt in SCHEMA.split(";"):
        if stmt.strip():
            conn.execute(stmt)


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def to_dt(value: Any) -> datetime:
    """datetime / ISO string -> aware UTC datetime."""
    iso = iso_utc(value)
    if iso is None:
        raise ValueError("cannot interpret value as a timestamp")
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def parse_ts(value: Optional[str]) -> Optional[datetime]:
    """Tolerant parse for stored timestamps; None when empty/unparseable."""
    if not value:
        return None
    try:
        return to_dt(value)
    except (ValueError, TypeError):
        return None


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hours_between(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds() / 3600.0


def record_delivery(conn: Optional[sqlite3.Connection], kind: str, channel: str, now: Any, *, ok: bool,
                    chunks_sent: int, chunks_total: int, attempts: int, error: Optional[str]) -> None:
    """Persist one delivery outcome; a storage problem is logged, never raised."""
    if conn is None:
        return
    try:
        ensure_tables(conn)
        conn.execute(
            "INSERT INTO scheduler_deliveries (kind, channel, attempted_at, ok, chunks_sent, chunks_total, attempts, error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, channel, iso_utc(now), 1 if ok else 0, chunks_sent, chunks_total, attempts, error),
        )
    except sqlite3.Error as exc:
        log.warning("could not record delivery outcome: %s", type(exc).__name__)


# --------------------------------------------------------------------------- #
# Protected state persistence
#
# What leaves the runner (cache, artifact) is the *staging directory*.  A usable
# passphrase means the state is ALWAYS saved encrypted, whichever profile is loaded:
# the encrypted state restored by a run may hold a real profile's verdicts even when
# this run loads the placeholder (the profile secret was removed but the passphrase
# kept), so the profile of the current run cannot decide whether plain is safe.
# Without a passphrase the placeholder profile may save the state as is (nothing
# about the owner is in it); a real profile saves nothing at all and the
# ``state_unprotected`` alarm says so.  A plain artifact of a real-profile run
# can therefore never exist.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class StateProtection:
    mode: str  # "plain" | "encrypted" | "disabled"
    reason: str = ""
    #: why persistence is off (``disabled`` only): no_passphrase | passphrase_too_short | no_openssl
    code: str = ""

    @property
    def unprotected(self) -> bool:
        """True when persistence is OFF only because no safe way to save the state exists."""
        return self.mode == "disabled"


@dataclass(frozen=True)
class RestoreResult:
    status: str  # restored_encrypted | restored_plain | missing | decrypt_failed | encrypted_no_passphrase
    detail: str = ""

    @property
    def restored(self) -> bool:
        return self.status.startswith("restored")


def passphrase_problem(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """A problem with a configured passphrase (``None`` when unset or fine)."""
    from direct.safe import statecrypt

    if not statecrypt.passphrase_set(env):
        return None
    value = (os.environ if env is None else env)[ENV_PASSPHRASE]
    if len(value) < MIN_PASSPHRASE_LENGTH:
        return f"{ENV_PASSPHRASE} is shorter than {MIN_PASSPHRASE_LENGTH} characters"
    return None


def passphrase_usable(env: Optional[Mapping[str, str]] = None) -> bool:
    """True when a passphrase is set and long enough to encrypt the state with.

    A blank value counts as unset (as in :func:`direct.safe.statecrypt.passphrase_set`); a value
    shorter than :data:`MIN_PASSPHRASE_LENGTH` is set but never used.
    """
    from direct.safe import statecrypt

    return statecrypt.passphrase_set(env) and passphrase_problem(env) is None


def decide_protection(real_profile: bool, env: Optional[Mapping[str, str]] = None,
                      openssl_available: Optional[bool] = None) -> StateProtection:
    """How the state may be saved: a usable passphrase means ``encrypted`` for every profile.

    A passphrase shorter than :data:`MIN_PASSPHRASE_LENGTH` is unusable: it is treated as if none
    were set (placeholder profile: plain; real profile: nothing is saved), and the reason says so
    without ever carrying the value.
    """
    from direct.safe import statecrypt

    if passphrase_usable(env):
        if openssl_available is None:
            openssl_available = statecrypt.openssl_path() is not None
        if not openssl_available:
            return StateProtection("disabled", "a passphrase is set and openssl is not installed: the state cannot be encrypted",
                                   CODE_NO_OPENSSL)
        return StateProtection("encrypted", "a passphrase is set; the state is saved encrypted")
    too_short = (f"the passphrase is too short ({ENV_PASSPHRASE} needs {MIN_PASSPHRASE_LENGTH}+ characters) "
                 "and is never used to encrypt") if passphrase_problem(env) else ""
    if not real_profile:
        return StateProtection("plain", "placeholder profile: the state holds nothing about the candidate"
                               + (f"; {too_short}" if too_short else " and no passphrase is set"))
    if too_short:
        return StateProtection("disabled", f"a real profile is loaded and {too_short}", CODE_PASSPHRASE_TOO_SHORT)
    return StateProtection("disabled", f"a real profile is loaded and no passphrase is set ({ENV_PASSPHRASE})", CODE_NO_PASSPHRASE)


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def save_state(db_path: Any, staging_dir: Any, *, real_profile: bool, env: Optional[Mapping[str, str]] = None,
               openssl_available: Optional[bool] = None) -> StateProtection:
    """Put the state file into ``staging_dir`` in the only form allowed here.

    A usable passphrase means ciphertext whatever the profile; without one only the
    placeholder profile saves a plain copy.  Never leaves a plain copy next to a real
    profile or a passphrase, and clears whatever the other modes would have left behind.  Raises
    :class:`direct.safe.statecrypt.StateCryptError` when encryption fails (nothing plain is written).
    """
    from direct.safe import statecrypt

    decision = decide_protection(real_profile, env, openssl_available)
    stage = Path(staging_dir)
    plain, enc = stage / STATE_PLAIN_NAME, stage / STATE_ENCRYPTED_NAME
    db = Path(db_path)
    if decision.mode == "disabled":
        for p in (plain, enc):
            _remove(p)
        return decision
    stage.mkdir(parents=True, exist_ok=True)
    if decision.mode == "encrypted":
        _remove(plain)
        if db.is_file():
            statecrypt.encrypt_file(db, enc, env=env)
        return decision
    _remove(enc)
    if db.is_file():
        tmp = plain.with_name(plain.name + ".tmp")
        shutil.copyfile(db, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, plain)
    return decision


def restore_state(staging_dir: Any, db_path: Any, *, real_profile: bool, env: Optional[Mapping[str, str]] = None) -> RestoreResult:
    """Turn what the cache or artifact restored into the working database file.

    With a real profile, or with a usable passphrase, a plain ``direct.db`` found in staging (left by an
    earlier placeholder-profile run) is used if nothing better exists and then removed, so the
    publication guard never sees a plain state next to a real profile or a passphrase.
    """
    result = _restore(staging_dir, db_path, env)
    if real_profile or passphrase_usable(env):
        _remove(Path(staging_dir) / STATE_PLAIN_NAME)
    return result


def _restore(staging_dir: Any, db_path: Any, env: Optional[Mapping[str, str]]) -> RestoreResult:
    from direct.safe import statecrypt

    stage = Path(staging_dir)
    plain, enc = stage / STATE_PLAIN_NAME, stage / STATE_ENCRYPTED_NAME
    target = Path(db_path)
    if enc.is_file():
        if not passphrase_usable(env):
            # A passphrase shorter than the minimum is never used, to decrypt either: opening the state
            # with it would leave a real profile's verdicts in a database a placeholder run saves plain.
            why = "is too short to use" if passphrase_problem(env) else "is not set"
            return RestoreResult("encrypted_no_passphrase", f"encrypted state found but {ENV_PASSPHRASE} {why}")
        try:
            statecrypt.decrypt_file(enc, target, env=env)
        except statecrypt.StateCryptError as exc:
            return RestoreResult("decrypt_failed", f"{exc}; if the passphrase was rotated, start a bootstrap run")
        return RestoreResult("restored_encrypted", "state decrypted")
    if plain.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(plain, target)
        return RestoreResult("restored_plain", "plain state copied")
    return RestoreResult("missing", "no saved state found")


#: ``DIRECT_STATE_UNPROTECTED_REASON`` code -> (alarm title, alarm detail); texts never carry a value
_PROTECTION_ALARM_TEXT = {
    CODE_NO_PASSPHRASE: (
        "state persistence is OFF: a real candidate profile is loaded but no encryption passphrase is configured",
        f"set the repository secret {ENV_PASSPHRASE} (16+ characters) to save the state encrypted; until then every "
        "run starts from an empty database and first_seen_at freshness is unreliable"),
    CODE_PASSPHRASE_TOO_SHORT: (
        "state persistence is OFF: the encryption passphrase is too short to use",
        f"the repository secret {ENV_PASSPHRASE} is shorter than {MIN_PASSPHRASE_LENGTH} characters and is never used "
        f"to encrypt; replace it with {MIN_PASSPHRASE_LENGTH}+ characters to save the state encrypted; until then every "
        "run starts from an empty database and first_seen_at freshness is unreliable"),
    CODE_NO_OPENSSL: (
        "state persistence is OFF: a passphrase is set but openssl is not installed, so the state cannot be encrypted",
        "install openssl on the runner (it is present on GitHub-hosted runners); until then every run starts from an "
        "empty database and first_seen_at freshness is unreliable"),
}


def protection_alarms(env: Optional[Mapping[str, str]] = None) -> list:
    """``state_unprotected`` when the workflow reported that persistence was switched off for safety."""
    source = os.environ if env is None else env
    if (source.get(ENV_STATE_UNPROTECTED) or "").strip().lower() != "true":
        return []
    from direct.scheduler.alarms import Alarm

    code = (source.get(ENV_STATE_UNPROTECTED_REASON) or "").strip()
    title, detail = _PROTECTION_ALARM_TEXT.get(code, _PROTECTION_ALARM_TEXT[CODE_NO_PASSPHRASE])
    return [Alarm("state_unprotected", "state_unprotected", "critical", title, detail)]
