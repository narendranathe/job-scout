"""Guards for the shared test harness (tests/conftest.py).

They pin that the suite is offline, never touches a developer's real database,
vault or session key, and starts without real secrets in the environment.
"""
import os
import socket

import pytest

from tests import conftest


def test_network_is_blocked():
    with pytest.raises(RuntimeError, match="network access is disabled in tests"):
        socket.create_connection(("example.com", 80), timeout=1)


def test_raw_socket_connect_is_blocked():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(RuntimeError, match="network access is disabled in tests"):
            s.connect(("93.184.216.34", 80))
    finally:
        s.close()


def test_loopback_is_allowed():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        port = server.getsockname()[1]
        client = socket.create_connection(("127.0.0.1", port), timeout=2)
        client.close()
    finally:
        server.close()


def test_db_path_points_at_session_tmpdir():
    assert os.environ["DB_PATH"].startswith(pytest.jobscout_tmpdir)


def test_vault_path_points_at_session_tmpdir():
    assert os.environ["RESUME_VAULT_PATH"].startswith(pytest.jobscout_tmpdir)


def test_session_key_file_points_at_session_tmpdir():
    assert os.environ["SESSION_KEY_FILE"].startswith(pytest.jobscout_tmpdir)


def test_secrets_are_scrubbed(request):
    assert "_scrub_secrets" in request.fixturenames
    assert {"GITHUB_TOKEN", "SUPABASE_URL"} <= set(conftest.SCRUBBED_ENV)
    assert "GITHUB_TOKEN" not in os.environ
    assert "SUPABASE_URL" not in os.environ


def test_tmp_db_fixture_creates_jobs_table(tmp_db):
    import sqlite3

    conn = sqlite3.connect(tmp_db)
    try:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()
    assert "jobs" in names


def test_db_conn_fixture_is_usable(db_conn):
    assert db_conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
