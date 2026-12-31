"""Shared pytest harness: offline, isolated from real data, no inherited secrets.

* Session-wide temp paths for the database, resume vault and session key, set
  before any test module is imported so nothing writes to a developer's real
  data, the repository or the home directory.
* Network access to anything but loopback and unix sockets raises.
* Secrets and webhook URLs are removed from the environment for every test.
"""
import os
import shutil
import socket
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

SCRUBBED_ENV = (
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
    # With a JWT secret set the API stops being open, so a value that leaked
    # in from a test module or the shell would silently change the auth mode
    # of every test that expects the open development default.
    "SUPABASE_JWT_SECRET",
    "OWNER_EMAIL",
    "GITHUB_TOKEN",
    "DISCORD_WEBHOOK_URL",
    "SLACK_WEBHOOK_URL",
    "TELEGRAM_BOT_TOKEN",
    # Private companies are collected only where a test says so. GitHub's runner
    # sets GITHUB_ACTIONS, which switches collecting off whatever else is set.
    "COLLECT_PRIVATE",
    "GITHUB_ACTIONS",
)

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def pytest_configure(config):
    tmp = tempfile.mkdtemp(prefix="jobscout-tests-")
    pytest.jobscout_tmpdir = tmp
    # Always override: a value exported in the shell must never reach a test.
    os.environ["DB_PATH"] = os.path.join(tmp, "jobscout.db")
    os.environ["RESUME_VAULT_PATH"] = os.path.join(tmp, "vault")
    os.environ["SESSION_KEY_FILE"] = os.path.join(tmp, "session-key")


def pytest_unconfigure(config):
    tmp = getattr(pytest, "jobscout_tmpdir", None)
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)


def _host_of(address):
    if isinstance(address, (tuple, list)) and address:
        return address[0]
    return None


def _check_allowed(host):
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    if host not in _LOOPBACK:
        raise RuntimeError("network access is disabled in tests")


@pytest.fixture(autouse=True)
def _block_network(monkeypatch):
    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        if self.family != socket.AF_UNIX:
            _check_allowed(_host_of(address))
        return real_connect(self, address)

    real_create = socket.create_connection

    def guarded_create(address, *args, **kwargs):
        _check_allowed(_host_of(address))
        return real_create(address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", guarded_create)


@pytest.fixture(autouse=True)
def _scrub_secrets(monkeypatch):
    for name in SCRUBBED_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def tmp_db(tmp_path):
    from storage.db import init_db

    path = str(tmp_path / "test.db")
    init_db(path)
    return path


@pytest.fixture
def db_conn(tmp_db):
    from storage.db import get_conn

    conn = get_conn(tmp_db)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def set_profile(monkeypatch):
    """Set PROFILE values for one test; they are restored afterwards.

    The shipped defaults are a neutral template, so tests that depend on a
    location or the sponsorship flag set what they need here. Call it before
    constructing a RelevanceEngine, which reads PROFILE once.
    """
    from config.profile import PROFILE

    def _set(**values):
        for key, value in values.items():
            monkeypatch.setitem(PROFILE, key, value)

    return _set
