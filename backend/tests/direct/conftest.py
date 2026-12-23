"""Shared fixtures for every direct-sourcing test module (all streams).

Fixtures: ``tmp_db``, ``fake_client``, ``synthetic_candidate``, ``make_role``,
``fixed_clock``, ``fixed_now``.  Tests must be offline: the fixtures give a
FakeTransport-backed PoliteClient that never sleeps or touches the network.
"""

import itertools
import os
import sys
from datetime import datetime, timezone

import pytest

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from direct import store  # noqa: E402
from direct.http import PoliteClient  # noqa: E402
from direct.models import NormalizedRole  # noqa: E402
from direct.testing import FakeClock, FakeTransport, make_candidate  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_direct_env(monkeypatch, tmp_path):
    """Never let a developer's real DB / candidate / cache leak into a test."""
    monkeypatch.setenv("DIRECT_DB_PATH", str(tmp_path / "env-direct.db"))
    monkeypatch.setenv("DIRECT_CACHE_DIR", str(tmp_path / "env-cache"))
    monkeypatch.delenv("DIRECT_CANDIDATE_PATH", raising=False)
    monkeypatch.delenv("DIRECT_CANDIDATE_JSON_B64", raising=False)
    monkeypatch.delenv("DIRECT_STATE_PASSPHRASE", raising=False)   # a developer's passphrase must not change what a test saves or scans
    # A developer who has run `init` has a real backend/direct/candidate.local.json.  Tests
    # that expect "no local profile, so the example loads" must not pick it up.
    from direct import config as _config

    monkeypatch.setattr(_config, "LOCAL_CANDIDATE_PATH", tmp_path / "no-local-candidate.json")
    monkeypatch.setenv(_config.LOCAL_CANDIDATE_ENV_VAR, str(tmp_path / "no-local-candidate.json"))


@pytest.fixture(autouse=True)
def _offline_and_no_real_sleep(monkeypatch):
    """R7 guard: any socket use or real sleep inside a direct test is a bug."""
    import socket
    import time

    def no_network(*args, **kwargs):
        raise AssertionError("direct tests must be offline: network access attempted")

    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    real_sleep = time.sleep

    def guarded_sleep(seconds):
        if seconds > 0.05:
            raise AssertionError(f"direct tests must not really sleep ({seconds}s); use FakeClock")
        real_sleep(seconds)

    monkeypatch.setattr(time, "sleep", guarded_sleep)


@pytest.fixture
def fixed_clock():
    return FakeClock()


@pytest.fixture
def fixed_now():
    return datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def tmp_db(tmp_path):
    """A fresh file-backed WAL database (so threads can open their own conns)."""
    path = tmp_path / "direct-test.db"
    conn = store.open_db(path)
    yield conn
    conn.close()


@pytest.fixture
def db_path(tmp_db):
    return tmp_db.execute("PRAGMA database_list").fetchone()["file"]


@pytest.fixture
def fake_client(tmp_path, fixed_clock):
    """PoliteClient over a FakeTransport; ``.transport`` / ``.clock`` are exposed."""
    transport = FakeTransport()
    return PoliteClient(transport, fixed_clock, cache_dir=tmp_path / "http-cache")


@pytest.fixture
def synthetic_candidate():
    return make_candidate()


@pytest.fixture
def make_role():
    counter = itertools.count(1)

    def factory(**kw):
        n = next(counter)
        data = {
            "url": f"https://jobs.example.test/role/{n}",
            "company": "ExampleCo",
            "title": f"Data Engineer {n}",
            "location": "Remote",
            "ats": "examplehub",
            "description": f"Build pipelines with fakeskill-a. Role {n}.",
        }
        data.update(kw)
        return NormalizedRole(**data)

    return factory
