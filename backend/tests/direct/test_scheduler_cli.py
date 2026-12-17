"""05-A5: ``python -m direct digest --dry-run`` and ``alarms`` work offline against a temp DB."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from direct import store
from direct.cli import build_parser, main
from direct.scheduler import state

from tests.direct.test_scheduler_support import add_role, add_run, cov_target
from tests.direct.test_scheduler_support import hours_ago as _hours_ago

def hours_ago(h):
    """The CLI uses the real clock, so seeded data is relative to the real now."""
    return _hours_ago(h, datetime.now(timezone.utc))


BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


@pytest.fixture(autouse=True)
def no_channels(monkeypatch):
    """Whatever the developer's shell exports, these tests never see a webhook."""
    from alerts import notifier

    monkeypatch.setattr(notifier, "DISCORD_WEBHOOK", "")
    monkeypatch.setattr(notifier, "TELEGRAM_TOKEN", "")
    monkeypatch.setattr(notifier, "TELEGRAM_CHAT_ID", "")
    for var in ("DIRECT_STATE_RESTORED", "DIRECT_SWEEP_OUTCOME", "DIRECT_EXPECTED_DEGRADED"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def seeded(tmp_path):
    path = tmp_path / "cli.db"
    conn = store.open_db(path)
    add_run(conn, hours_ago(13), [cov_target("ExampleCo"), cov_target("Other")])
    add_run(conn, hours_ago(1), [cov_target("ExampleCo"), cov_target("Other", "error")])
    add_role(conn, 1, company="ExampleCo", first_seen=hours_ago(2), comp=(150000, 190000))
    add_role(conn, 2, verdict="MAYBE", score=0.5, company="Other")
    conn.close()
    return path


def snapshot(path):
    conn = store.open_db(path)
    try:
        return ([tuple(r) for r in conn.execute("SELECT url, status FROM roles ORDER BY url")],
                [tuple(r) for r in conn.execute("SELECT key, value FROM kv ORDER BY key")],
                [r[0] for r in conn.execute("SELECT name FROM sqlite_master ORDER BY name")])
    finally:
        conn.close()


def test_commands_are_registered():
    parser = build_parser()
    help_text = parser.format_help()
    assert "digest" in help_text and "alarms" in help_text and "unavailable commands" not in help_text


def test_digest_dry_run_prints_the_digest_and_changes_nothing(seeded, capsys):
    before = snapshot(seeded)
    assert main(["--db", str(seeded), "digest", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "JobScout Direct digest" in out and "Senior Data Engineer 1" in out and "dry run" in out
    assert "comp 150k-190k" in out and "2h old" in out and "MAYBE (1)" in out
    assert "digest (digest): 1 PASS, 1 MAYBE listed, 0 marked digested" in out
    assert snapshot(seeded) == before                           # no status flip, no watermark, no new table


def test_digest_dry_run_is_repeatable(seeded, capsys):
    main(["--db", str(seeded), "digest", "--dry-run"])
    first = capsys.readouterr().out
    main(["--db", str(seeded), "digest", "--dry-run"])
    second = capsys.readouterr().out
    body = lambda text: [ln for ln in text.splitlines() if "JobScout Direct digest" not in ln]  # noqa: E731 (timestamp line)
    assert body(first) == body(second) and "Senior Data Engineer 1" in second


def test_digest_dry_run_on_an_empty_database_prints_a_heartbeat_not_an_empty_digest(tmp_path, capsys):
    path = tmp_path / "empty.db"
    store.open_db(path).close()
    assert main(["--db", str(path), "digest", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "heartbeat" in out and "no sweep recorded yet" in out


def test_digest_without_channels_sends_nothing_and_marks_nothing(seeded, capsys):
    before = snapshot(seeded)
    assert main(["--db", str(seeded), "digest"]) == 0
    out = capsys.readouterr().out
    assert "no channel configured" in out and "not delivered" in out
    conn = store.open_db(seeded)
    assert {r["status"] for r in conn.execute("SELECT status FROM roles")} == {"new"}
    conn.close()
    assert before[0] == snapshot(seeded)[0]


def test_digest_strict_exits_4_when_delivery_fails(seeded):
    assert main(["--db", str(seeded), "digest", "--strict"]) == 4


def test_alarms_dry_run_lists_notices_and_persists_nothing(seeded, capsys):
    before = snapshot(seeded)
    assert main(["--db", str(seeded), "alarms", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "NEW (" in out and "Other (examplehub): ok -> error" in out
    assert "alarms: 1 active; notices new=1" in out
    assert snapshot(seeded) == before and not state.table_exists(store.open_db(seeded), "scheduler_alarms")


def test_alarms_without_channels_does_not_crash_and_notices_stay_due(seeded, capsys):
    assert main(["--db", str(seeded), "alarms"]) == 0
    assert "not delivered" in capsys.readouterr().out
    conn = store.open_db(seeded)
    assert conn.execute("SELECT COUNT(*) FROM scheduler_alarms WHERE last_notified_at IS NULL").fetchone()[0] >= 1
    conn.close()
    assert main(["--db", str(seeded), "alarms", "--strict"]) == 4


def test_alarms_reads_the_state_and_sweep_environment(seeded, capsys, monkeypatch):
    monkeypatch.setenv("DIRECT_STATE_RESTORED", "false")
    monkeypatch.setenv("DIRECT_SWEEP_OUTCOME", "failure")
    main(["--db", str(seeded), "alarms", "--dry-run"])
    out = capsys.readouterr().out
    assert "freshness is unreliable" in out and "sweep step failed" in out


def test_real_module_invocation_is_offline_and_exits_zero(seeded):
    env = {**os.environ, "DIRECT_CACHE_DIR": str(seeded.parent / "cache"), "DISCORD_WEBHOOK_URL": "",
           "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}
    for cmd in (["digest", "--dry-run"], ["alarms", "--dry-run"]):
        done = subprocess.run([sys.executable, "-m", "direct", "--db", str(seeded), *cmd], cwd=BACKEND, env=env,
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        assert "dry run" in done.stdout or "NEW" in done.stdout
