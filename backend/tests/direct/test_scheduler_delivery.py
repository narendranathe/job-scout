"""05-A3: delivery failure paths with fake senders; the sweep never crashes."""

from __future__ import annotations

import sqlite3
from io import StringIO

import pytest

from direct.scheduler import alarms, delivery, digest, state

from tests.direct.test_scheduler_support import NOW, FakeChannel, Sleeps, add_role, add_run, cov_target, hours_ago

WEBHOOK = "https://discord.example.test/api/webhooks/123/SECRET-TOKEN"


def go(texts, senders, conn=None, **kw):
    kw.setdefault("sleep", Sleeps())
    kw.setdefault("out", StringIO())
    return delivery.deliver(texts, [s.sender if isinstance(s, FakeChannel) else s for s in senders], kind="digest",
                            conn=conn, now=NOW, **kw)


def test_success_sends_once_without_retry():
    ch, sleeps = FakeChannel(), Sleeps()
    res = go({"discord": "hello"}, [ch], sleep=sleeps)
    assert res.ok and ch.messages == ["hello"] and sleeps.calls == []


def test_rejection_is_retried_with_exponential_backoff_then_reported():
    ch, sleeps = FakeChannel(default=False), Sleeps()
    res = go({"discord": "hello"}, [ch], sleep=sleeps, retries=3, backoff=2.0)
    assert not res.ok and len(ch.messages) == 3
    assert sleeps.calls == [2.0, 4.0]                      # no sleep after the last attempt
    assert res.channels[0].error == "rejected" and res.channels[0].attempts == 3
    assert "NOT delivered" in res.summary()


def test_a_transient_failure_recovers_on_retry():
    ch = FakeChannel(script=[False, True])
    res = go({"discord": "hello"}, [ch])
    assert res.ok and len(ch.messages) == 2 and res.channels[0].attempts == 2


def test_exceptions_never_escape_and_their_text_is_not_leaked(tmp_db):
    boom = FakeChannel(default=None, script=[RuntimeError(WEBHOOK)] * 3)
    res = go({"discord": "hello"}, [boom], conn=tmp_db)
    assert not res.ok and res.channels[0].error == "RuntimeError"
    assert WEBHOOK not in res.summary() and "SECRET-TOKEN" not in res.summary()
    rows = tmp_db.execute("SELECT * FROM scheduler_deliveries").fetchall()
    assert len(rows) == 1 and rows[0]["ok"] == 0 and rows[0]["error"] == "RuntimeError"
    assert "SECRET-TOKEN" not in repr([tuple(r) for r in rows])


def test_failure_is_recorded_without_message_text(tmp_db):
    go({"discord": "private-looking message body"}, [FakeChannel(default=False)], conn=tmp_db)
    row = tmp_db.execute("SELECT * FROM scheduler_deliveries").fetchone()
    assert row["kind"] == "digest" and row["channel"] == "discord" and row["chunks_total"] == 1
    assert "private-looking" not in repr(tuple(row))


def test_channels_are_independent_and_split_per_channel_limit():
    discord, telegram = FakeChannel("discord", default=False), FakeChannel("telegram")
    text = "\n\n".join("block %03d " % i + "q" * 200 for i in range(40))
    res = go({"discord": text, "telegram": text}, [discord, telegram])
    assert res.ok                                           # telegram got everything
    assert [c.ok for c in res.channels] == [False, True]
    assert res.channels[0].chunks_sent == 0                 # a failing channel stops at its first chunk
    assert all(len(m) <= 4096 for m in telegram.messages) and len(telegram.messages) == res.channels[1].chunks_total


def test_all_channels_failing_is_not_ok():
    res = go({"discord": "x"}, [FakeChannel("discord", default=False), FakeChannel("telegram", default=False)])
    assert not res.ok


def test_no_channels_configured_is_a_non_delivery_not_a_crash():
    res = go({"discord": "x"}, [])
    assert not res.ok and "no channels" in res.summary()
    assert not delivery.deliver({"discord": "x"}, None, kind="digest", out=StringIO()).ok


def test_empty_text_is_never_sent():
    ch = FakeChannel()
    for texts in ({"discord": ""}, {"discord": "  \n"}, {}):
        assert not go(texts, [ch]).ok
    assert ch.messages == []


def test_dry_run_prints_instead_of_sending_and_records_nothing(tmp_db):
    ch, buf = FakeChannel(), StringIO()
    res = delivery.deliver({"discord": "hello dry"}, [ch.sender], kind="digest", conn=tmp_db, now=NOW,
                           dry_run=True, out=buf)
    assert res.ok and res.dry_run and ch.messages == []
    assert "hello dry" in buf.getvalue() and "dry run" in buf.getvalue()
    assert not state.table_exists(tmp_db, "scheduler_deliveries")


def test_dry_run_without_senders_previews_both_channel_limits():
    buf = StringIO()
    res = delivery.deliver({"discord": "d" * 3000, "telegram": "t" * 3000}, None, kind="digest", dry_run=True, out=buf)
    assert res.ok and "message 1/2" in buf.getvalue() and "telegram: 1 message(s)" in buf.getvalue()


def test_a_broken_database_does_not_stop_delivery(tmp_path):
    conn = sqlite3.connect(tmp_path / "x.db")
    conn.close()                                            # every statement on it now raises ProgrammingError
    ch = FakeChannel()
    res = go({"discord": "hello"}, [ch], conn=conn)         # recording fails, delivery still reports ok
    assert res.ok and ch.messages == ["hello"]


def test_a_sleep_that_raises_does_not_crash_delivery():
    def bad_sleep(_s):
        raise OSError("clock broken")

    res = go({"discord": "x"}, [FakeChannel(default=False)], sleep=bad_sleep)
    assert not res.ok


# --------------------------------------------------------------------------- the sweep never crashes


def test_run_digest_survives_a_raising_sender_and_keeps_roles_new(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("ExampleCo")])
    add_run(tmp_db, hours_ago(1), [cov_target("ExampleCo")])
    add_role(tmp_db, 1)
    out = digest.run_digest(tmp_db, NOW, [FakeChannel(default=None, script=[ConnectionError(WEBHOOK)] * 3).sender],
                            sleep=Sleeps(), out=StringIO())
    assert not out.sent and out.marked == 0
    assert tmp_db.execute("SELECT status FROM roles").fetchone()[0] == "new"


def test_run_digest_without_any_channel_does_not_crash_or_mark(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("ExampleCo")])
    add_run(tmp_db, hours_ago(1), [cov_target("ExampleCo")])
    add_role(tmp_db, 1)
    out = digest.run_digest(tmp_db, NOW, [], out=StringIO())
    assert not out.sent and tmp_db.execute("SELECT status FROM roles").fetchone()[0] == "new"


def test_run_alarms_survives_a_raising_sender_and_retries_next_run(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("A")])
    add_run(tmp_db, hours_ago(1), [cov_target("A", "error")])
    bad = FakeChannel(default=None, script=[RuntimeError(WEBHOOK)] * 3)
    out = alarms.run_alarms(tmp_db, NOW, [bad.sender], env={}, sleep=Sleeps(), out=StringIO())
    assert out.notices and not out.sent
    good = FakeChannel()
    out2 = alarms.run_alarms(tmp_db, NOW, [good.sender], env={}, sleep=Sleeps(), out=StringIO())
    assert out2.sent and any("A (examplehub)" in m for m in good.messages)


# --------------------------------------------------------------------------- the real senders (notifier reuse, no network)


class FakeResponse:
    def __init__(self, status):
        self.status_code, self.ok, self.text = status, 200 <= status < 300, ""


@pytest.fixture
def notifier_env(monkeypatch):
    from alerts import notifier

    posts = []
    monkeypatch.setattr(notifier, "DISCORD_WEBHOOK", WEBHOOK)
    monkeypatch.setattr(notifier, "TELEGRAM_TOKEN", "tok")
    monkeypatch.setattr(notifier, "TELEGRAM_CHAT_ID", "chat")
    return notifier, posts


def test_default_senders_follow_the_configured_environment(monkeypatch):
    from alerts import notifier

    monkeypatch.setattr(notifier, "DISCORD_WEBHOOK", "")
    monkeypatch.setattr(notifier, "TELEGRAM_TOKEN", "")
    monkeypatch.setattr(notifier, "TELEGRAM_CHAT_ID", "")
    assert delivery.default_senders() == []
    monkeypatch.setattr(notifier, "DISCORD_WEBHOOK", WEBHOOK)
    assert [s.name for s in delivery.default_senders()] == ["discord"]
    monkeypatch.setattr(notifier, "TELEGRAM_TOKEN", "tok")
    monkeypatch.setattr(notifier, "TELEGRAM_CHAT_ID", "chat")
    assert [(s.name, s.limit) for s in delivery.default_senders()] == [("discord", 2000), ("telegram", 4096)]


def test_discord_sender_reports_the_http_status_of_the_notifier_call(notifier_env, monkeypatch):
    notifier, posts = notifier_env
    status = {"v": 204}

    def fake_post(url, json=None, timeout=None):
        posts.append((url, json))
        return FakeResponse(status["v"])

    monkeypatch.setattr(notifier.requests, "post", fake_post)
    assert delivery._send_discord("hi") is True
    assert posts == [(WEBHOOK, {"content": "hi"})]
    status["v"] = 500
    assert delivery._send_discord("hi") is False            # the notifier itself swallows this; we still know
    monkeypatch.setattr(notifier.requests, "post", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert delivery._send_discord("hi") is False            # swallowed by the notifier, reported as failure


def test_discord_sender_without_webhook_is_a_failure(monkeypatch):
    from alerts import notifier

    monkeypatch.setattr(notifier, "DISCORD_WEBHOOK", "")
    assert delivery._send_discord("hi") is False


def test_telegram_sender_returns_the_notifier_result(notifier_env, monkeypatch):
    notifier, _ = notifier_env
    monkeypatch.setattr(notifier.requests, "post", lambda *a, **k: FakeResponse(200))
    assert delivery._send_telegram("hi") is True
    monkeypatch.setattr(notifier.requests, "post", lambda *a, **k: FakeResponse(400))
    assert delivery._send_telegram("hi") is False
    monkeypatch.setattr(notifier.requests, "post", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert delivery._send_telegram("hi") is False


def test_escape_telegram():
    assert delivery.escape_telegram("a_b*c`d[e\\f") == "a\\_b\\*c\\`d\\[e\\\\f"
