"""Passphrase encryption of the state file with the ``openssl`` CLI (present on GitHub runners).

Format: ``openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt`` (OpenSSL 1.1.1+ / 3.x), the
``Salted__`` container.  The passphrase is read by openssl from an **environment
variable** (``-pass env:NAME``): it never appears in an argument list, a log line
or an error message.  Outputs are written to a temporary file and moved into place
only when the operation succeeded; a failed or wrong-passphrase decrypt leaves
nothing at the destination.

CBC carries no authentication tag, so a decrypt is additionally accepted only when
the result starts with the SQLite header (``expect_sqlite=True``, the default): a
wrong passphrase that happens to pass the padding check is still rejected.

The workflow can run the same commands by hand (see the shell-replay test)::

    openssl enc    -aes-256-cbc -pbkdf2 -iter 200000 -salt -in direct.db -out direct.db.enc -pass env:DIRECT_STATE_PASSPHRASE
    openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000       -in direct.db.enc -out direct.db -pass env:DIRECT_STATE_PASSPHRASE
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Mapping, Optional, Union

ENV_PASSPHRASE = "DIRECT_STATE_PASSPHRASE"
PBKDF2_ITERATIONS = "200000"
SQLITE_MAGIC = b"SQLite format 3\x00"
_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TIMEOUT_SECONDS = 120

PathLike = Union[str, os.PathLike]


class StateCryptError(RuntimeError):
    """Encrypting or decrypting the state failed.  The message never contains the passphrase."""


def openssl_path() -> Optional[str]:
    return shutil.which("openssl")


def openssl_version() -> Optional[str]:
    exe = openssl_path()
    if exe is None:
        return None
    try:
        out = subprocess.run([exe, "version"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def passphrase_set(env: Optional[Mapping[str, str]] = None, var: str = ENV_PASSPHRASE) -> bool:
    value = (os.environ if env is None else env).get(var)
    return value is not None and bool(value.strip())


def _run(mode: str, src: Path, dst: Path, var: str, env: Mapping[str, str]) -> None:
    exe = openssl_path()
    if exe is None:
        raise StateCryptError("openssl is not installed; state cannot be encrypted or decrypted")
    if not _VAR_RE.match(var):
        raise StateCryptError("the passphrase variable name is not a valid environment variable name")
    if not passphrase_set(env, var):
        raise StateCryptError(f"{var} is not set; refusing to continue without a passphrase")
    cmd = [exe, "enc", "-aes-256-cbc", "-pbkdf2", "-iter", PBKDF2_ITERATIONS]
    cmd += ["-salt"] if mode == "encrypt" else ["-d"]
    cmd += ["-in", str(src), "-out", str(dst), "-pass", f"env:{var}"]
    child_env = {**os.environ, **{k: v for k, v in env.items() if isinstance(v, str)}}
    try:
        res = subprocess.run(cmd, env=child_env, capture_output=True, timeout=TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StateCryptError(f"openssl could not be run ({type(exc).__name__})") from None
    if res.returncode != 0:
        first = (res.stderr or b"").decode("utf-8", "replace").strip().splitlines()[:1]
        hint = " (wrong passphrase or corrupted file)" if mode == "decrypt" else ""
        raise StateCryptError(f"openssl {mode} failed with exit code {res.returncode}{hint}: "
                              + (first[0][:120] if first else "no message"))


def _transform(mode: str, src: PathLike, dst: PathLike, var: str, env: Optional[Mapping[str, str]],
               expect_sqlite: bool) -> Path:
    source, target = Path(src), Path(dst)
    if not source.is_file():
        raise StateCryptError(f"{mode} input file not found")
    environment = os.environ if env is None else env
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp-" + str(os.getpid()))
    try:
        _run(mode, source, tmp, var, environment)
        if mode == "decrypt" and expect_sqlite:
            with open(tmp, "rb") as fh:
                if fh.read(len(SQLITE_MAGIC)) != SQLITE_MAGIC:
                    raise StateCryptError("decrypted data is not a SQLite database (wrong passphrase?)")
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return target


def encrypt_file(src: PathLike, dst: PathLike, *, passphrase_env: str = ENV_PASSPHRASE,
                 env: Optional[Mapping[str, str]] = None) -> Path:
    """Encrypt ``src`` to ``dst`` (mode 0600)."""
    return _transform("encrypt", src, dst, passphrase_env, env, expect_sqlite=False)


def decrypt_file(src: PathLike, dst: PathLike, *, passphrase_env: str = ENV_PASSPHRASE,
                 env: Optional[Mapping[str, str]] = None, expect_sqlite: bool = True) -> Path:
    """Decrypt ``src`` to ``dst`` (mode 0600); nothing is left at ``dst`` on failure."""
    return _transform("decrypt", src, dst, passphrase_env, env, expect_sqlite)
