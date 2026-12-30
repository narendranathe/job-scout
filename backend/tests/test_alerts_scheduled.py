"""The scheduled scrape sends one Discord message for newly seen dream jobs.

`python main.py --send-alerts` runs after the scrape. What it has already dealt
with is one time stamp in the meta table, `alerts_watermark`.

Offline: a temporary database and a fake requests.post. Two tests use the real
HTTP library against this machine only.
"""
import gc
import hashlib
import importlib
import logging
import os
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import requests

import alerts
from core import ingest
from storage.db import get_conn, meta_get, upsert_job

BACKEND = Path(__file__).resolve().parents[1]
TOKEN = "tok-3f9a1c-not-a-real-token"
HOOK_PATH = "/api/webhooks/112233445566/" + TOKEN
WEBHOOK = "https://discord.example.test" + HOOK_PATH
DASHBOARD = "https://example.test/job-scout/"
ALERT_ENV = ("DREAM_COMPANIES", "DREAM_ROLE_KEYWORDS", "DREAM_ALERT_SCORE",
             "ALERT_OPTIONS", "DASHBOARD_URL", "DISCORD_WEBHOOK_URL")


def _load_notifier(monkeypatch):
    """A notifier that read the environment as it is now; the old one returns after."""
    monkeypatch.setattr(alerts, "notifier", getattr(alerts, "notifier", None), raising=False)
    monkeypatch.delitem(sys.modules, "alerts.notifier", raising=False)
    return importlib.import_module("alerts.notifier")


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    for name in ALERT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", WEBHOOK)
    monkeypatch.setenv("DASHBOARD_URL", DASHBOARD)
    _load_notifier(monkeypatch)


class Reply:
    def __init__(self, status=204, body=None, headers=None, text=""):
        self.status_code = status
        self.ok = status < 400
        self.headers = headers or {}
        self.text = text
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class Discord:
    """Stands in for requests.post: answers from `script`, then 204."""

    def __init__(self):
        self.calls, self.script = [], []

    def __call__(self, url, json=None, timeout=None, **kwargs):
        self.calls.append({"url": url, "json": json, "timeout": timeout, **kwargs})
        reply = self.script.pop(0) if self.script else Reply()
        if isinstance(reply, BaseException):
            raise reply
        return reply

    @property
    def messages(self):
        return [call["json"] for call in self.calls]


@pytest.fixture
def discord(monkeypatch):
    fake = Discord()
    monkeypatch.setattr(requests, "post", fake)
    return fake


@pytest.fixture
def waits(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    return slept


def _store(path, ext_id, *, title="Senior Data Engineer", company="Acme", ats="greenhouse",
           score=0.8, tier="platinum", description=None, **extra):
    """One posting, first seen now. Its content is its own unless a description is given."""
    job = {"external_id": ext_id, "title": title, "company": company, "ats": ats,
           "tier": tier, "relevance_score": score, "location": "Remote",
           "url": f"https://jobs.example.test/{ext_id}",
           "description": description or f"Role {ext_id}", **extra}
    conn = get_conn(path)
    upsert_job(conn, job)
    conn.commit()
    conn.close()


def _sql(path, statement, *args):
    conn = get_conn(path)
    conn.execute(statement, args)
    conn.commit()
    conn.close()


def _watermark(path):
    conn = get_conn(path)
    value = meta_get(conn, "alerts_watermark")
    conn.close()
    return value


def _send(path):
    from alerts.scheduled import send_alerts

    send_alerts(path)


def _titles(message):
    return [embed["title"] for embed in message.get("embeds", [])]


def _fields(embed):
    return {field["name"]: field["value"] for field in embed["fields"]}


@pytest.fixture
def running(tmp_db, discord):
    """Alerts are already on, and one Acme greenhouse posting was seen before."""
    _store(tmp_db, "old-1")
    _send(tmp_db)
    discord.calls.clear()
    return tmp_db


# --- no webhook ------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "   "])
def test_without_a_webhook_nothing_is_sent_and_the_database_is_unchanged(
        tmp_db, discord, monkeypatch, caplog, value):
    _store(tmp_db, "a")
    if value is None:
        monkeypatch.delenv("DISCORD_WEBHOOK_URL")
    else:
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", value)
    before = hashlib.sha256(Path(tmp_db).read_bytes()).hexdigest()

    with caplog.at_level(logging.DEBUG):
        caplog.clear()
        _send(tmp_db)

    assert discord.calls == []
    assert hashlib.sha256(Path(tmp_db).read_bytes()).hexdigest() == before
    assert _watermark(tmp_db) is None
    assert len(caplog.records) == 1
    assert "DISCORD_WEBHOOK_URL" in caplog.text


# --- first run -------------------------------------------------------------

def test_first_run_sends_one_message_that_alerts_are_on(tmp_db, discord):
    for name in ("a", "b", "c"):
        _store(tmp_db, name)
    _store(tmp_db, "other", title="Product Designer")

    _send(tmp_db)
    _send(tmp_db)

    assert len(discord.calls) == 1
    assert discord.calls[0]["url"] == WEBHOOK
    assert discord.messages[0] == {"content": "Alerts are on. 3 open roles match now.",
                                   "allowed_mentions": {"parse": []}}
    assert _watermark(tmp_db)


def test_empty_state_says_alerts_are_on_once(tmp_path, discord):
    path = str(tmp_path / "new.db")

    _send(path)
    _send(path)

    assert [m["content"] for m in discord.messages] == [
        "Alerts are on. 0 open roles match now."]


def test_one_open_role_is_worded_in_the_singular(tmp_db, discord):
    _store(tmp_db, "a")

    _send(tmp_db)

    assert discord.messages[0]["content"] == "Alerts are on. 1 open role matches now."


def test_first_message_that_fails_is_tried_again(tmp_db, discord):
    _store(tmp_db, "a")
    discord.script = [Reply(500)]

    _send(tmp_db)
    assert _watermark(tmp_db) is None
    _send(tmp_db)

    assert discord.messages[0] == discord.messages[1]
    assert _watermark(tmp_db)


# --- which postings are sent ----------------------------------------------

def test_a_run_with_nothing_new_sends_nothing_and_moves_on(running, discord):
    before = _watermark(running)

    _send(running)

    assert discord.calls == []
    assert _watermark(running) > before


def test_a_new_match_at_a_company_already_read_is_sent_once(running, discord):
    _store(running, "new-1", salary_min=200000, salary_max=240000, location="Denver")

    _send(running)
    _store(running, "new-1", salary_min=200000, salary_max=240000, location="Denver")
    _send(running)

    assert len(discord.calls) == 1
    message = discord.messages[0]
    assert message["content"] == "1 new matching role"
    assert message["allowed_mentions"] == {"parse": []}
    assert len(message["embeds"]) == 1
    embed = message["embeds"][0]
    assert embed["title"] == "Senior Data Engineer"
    assert embed["url"] == "https://jobs.example.test/new-1"
    assert _fields(embed) == {"Company": "Acme", "Location": "Denver", "Match": "80%",
                              "Salary": "$200K-$240K"}
    assert "timestamp" not in embed and "timestamp" not in message


@pytest.mark.parametrize("change", [
    {"title": "Data Engineer Recruiter"},               # a keyword title users never see
    {"title": "Data Specialist"},                       # no dream keyword
    {"tier": "tier3", "score": 0.6},                    # below the tier's bar
])
def test_a_posting_that_does_not_match_is_not_sent(running, discord, change):
    _store(running, "new-1", **change)

    _send(running)

    assert discord.calls == []


def test_a_closed_posting_is_not_sent(running, discord):
    _store(running, "new-1")
    _sql(running, "UPDATE jobs SET is_active = 0 WHERE external_id = 'new-1'")

    _send(running)

    assert discord.calls == []


def test_the_company_list_still_limits_alerts(running, discord, monkeypatch):
    monkeypatch.setenv("DREAM_COMPANIES", "Globex")
    _load_notifier(monkeypatch)
    _store(running, "seen-before", company="Globex")
    _sql(running, "UPDATE jobs SET first_seen_at = ? WHERE external_id = 'seen-before'",
         "2000-01-01T00:00:00+00:00")
    _store(running, "new-acme")
    _store(running, "new-globex", company="Globex")

    _send(running)

    assert [_fields(e)["Company"] for e in discord.messages[0]["embeds"]] == ["Globex"]


def test_a_newly_added_company_sends_none_of_its_backlog(running, discord):
    for name in ("g1", "g2", "g3"):
        _store(running, name, company="Globex")

    _send(running)
    assert discord.calls == []

    _store(running, "g4", company="Globex")
    _send(running)
    assert [e["url"] for e in discord.messages[0]["embeds"]] == [
        "https://jobs.example.test/g4"]


def test_a_company_moved_to_another_board_type_sends_none_of_its_backlog(running, discord):
    for name in ("lever-1", "lever-2"):
        _store(running, name, ats="lever")

    _send(running)

    assert discord.calls == []


@pytest.mark.parametrize("closed_days_ago", [None, 5, 29])
def test_a_repost_with_a_new_id_sends_nothing(running, discord, closed_days_ago):
    if closed_days_ago is not None:
        closed = datetime.now(timezone.utc) - timedelta(days=closed_days_ago)
        _sql(running, "UPDATE jobs SET is_active = 0, closed_at = ? WHERE external_id = 'old-1'",
             closed.isoformat())
    _store(running, "new-id", description="Role old-1")

    _send(running)

    assert discord.calls == []


def test_the_same_content_long_after_it_closed_is_sent_again(running, discord):
    closed = datetime.now(timezone.utc) - timedelta(days=31)
    _sql(running, "UPDATE jobs SET is_active = 0, closed_at = ? WHERE external_id = 'old-1'",
         closed.isoformat())
    _store(running, "new-id", description="Role old-1")

    _send(running)

    assert len(discord.messages[0]["embeds"]) == 1


def test_two_ids_with_the_same_content_are_sent_as_one(running, discord):
    _store(running, "twin-1", description="The same text")
    _store(running, "twin-2", description="The same text")

    _send(running)

    assert len(discord.messages[0]["embeds"]) == 1
    assert discord.messages[0]["content"] == "1 new matching role"


def test_a_twin_on_a_board_read_for_the_first_time_does_not_hide_the_other(running, discord):
    # The first of the two is skipped as backlog; the second is still news.
    _store(running, "twin-new-board", ats="lever", score=0.9, description="The same text")
    _store(running, "twin-known-board", description="The same text")

    _send(running)

    assert [e["url"] for e in discord.messages[0]["embeds"]] == [
        "https://jobs.example.test/twin-known-board"]


def test_postings_stored_by_the_scrape_itself_are_picked_up(monkeypatch, db_conn, tmp_db, discord):
    """The same columns the real ingest writes: tier, board type and content."""
    from core import scrape_orchestrator
    from scrapers import playwright_scraper
    from scrapers.utils import FetchResult

    board = []

    class Board:
        @staticmethod
        def fetch(company):
            return FetchResult(list(board))

    def posting(n, extra=""):
        return {"external_id": n, "title": "Senior Data Engineer", "location": "Remote",
                "url": f"https://jobs.example.test/{n}",
                "description": extra + "Python SQL Spark Kafka Airflow ETL data pipeline on "
                               "AWS and Databricks. Senior role, 5+ years."}

    monkeypatch.setattr(scrape_orchestrator, "COMPANIES",
                        [{"name": "Acme", "ats": "greenhouse", "slug": "acme", "tier": 0}])
    monkeypatch.setattr(scrape_orchestrator, "SCRAPERS", {"greenhouse": Board})
    monkeypatch.setattr(scrape_orchestrator, "_load_scrapers", lambda: None)
    monkeypatch.setattr(playwright_scraper, "PLAYWRIGHT_TARGETS", [])
    monkeypatch.setenv("SCRAPE_DELAY", "0")

    def scrape(*postings):
        board[:] = postings
        scrape_orchestrator.run_scrape(db_conn)

    scrape(posting("v1"))
    _send(tmp_db)
    scrape(posting("v1"), posting("v2", "Streaming team. "))
    _send(tmp_db)
    scrape(posting("v1-again"), posting("v2", "Streaming team. "))  # v1 reposted
    _send(tmp_db)

    assert len(discord.calls) == 2
    assert discord.messages[0]["content"] == "Alerts are on. 1 open role matches now."
    assert [e["url"] for e in discord.messages[1]["embeds"]] == ["https://jobs.example.test/v2"]


# --- the message -----------------------------------------------------------

def test_twenty_five_matches_make_one_message_of_ten_and_are_not_resent(running, discord):
    for n in range(25):
        _store(running, f"n{n:02d}", title=f"Data Engineer {n:02d}", score=0.50 + n / 100)

    _send(running)
    _send(running)

    assert len(discord.calls) == 1
    message = discord.messages[0]
    assert _titles(message) == [f"Data Engineer {n:02d}" for n in range(24, 14, -1)]
    assert message["content"].startswith("25 new matching roles")
    assert "+15 more" in message["content"]
    assert DASHBOARD in message["content"]


def test_more_than_ten_without_a_dashboard_address_still_counts_the_rest(
        running, discord, monkeypatch):
    monkeypatch.delenv("DASHBOARD_URL")
    for n in range(11):
        _store(running, f"n{n}")

    _send(running)

    assert discord.messages[0]["content"] == "11 new matching roles\n+1 more"


def test_long_text_is_cut_and_the_message_stays_within_discord_limits(running, discord):
    for n in range(10):
        _store(running, f"n{n}", title="Data Engineer " + "t" * 400 + str(n),
               location="L" * 400, salary_min=200000, salary_max=240000)

    _send(running)

    embeds = discord.messages[0]["embeds"]
    assert len(embeds) == 10
    total = 0
    for embed in embeds:
        assert len(embed["title"]) == 200
        assert len(_fields(embed)["Location"]) == 100
        total += len(embed["title"]) + sum(
            len(f["name"]) + len(f["value"]) for f in embed["fields"])
    assert total <= 6000


def test_missing_salary_location_and_link_are_left_out_or_named(running, discord):
    _store(running, "bare", location="", url="")

    _send(running)

    embed = discord.messages[0]["embeds"][0]
    assert "url" not in embed
    assert _fields(embed) == {"Company": "Acme", "Location": "Not specified", "Match": "80%"}


@pytest.mark.parametrize("url", [
    "https://", "http://[not-an-address", "javascript:alert(1)", "/jobs/1",
    "https://jobs.example.test/" + "x" * 2100,
])
def test_a_link_discord_would_refuse_is_left_out(running, discord, url):
    # One refused field would make the same message fail on every later run.
    _store(running, "odd", url=url, location="   ")

    _send(running)

    embed = discord.messages[0]["embeds"][0]
    assert "url" not in embed
    assert _fields(embed)["Location"] == "Not specified"


def test_a_link_with_spaces_is_escaped(running, discord):
    _store(running, "spaced", url="https://jobs.example.test/data engineer")

    _send(running)

    assert discord.messages[0]["embeds"][0]["url"] == (
        "https://jobs.example.test/data%20engineer")


def test_a_title_with_everyone_pings_nobody(tmp_db, discord):
    _send(tmp_db)
    _store(tmp_db, "seen")
    _sql(tmp_db, "UPDATE jobs SET first_seen_at = '2000-01-01T00:00:00+00:00'")
    _store(tmp_db, "ping", title="Senior Data Engineer @everyone", location="@here")

    _send(tmp_db)

    assert _titles(discord.messages[1]) == ["Senior Data Engineer @everyone"]
    for message in discord.messages:
        assert message["allowed_mentions"] == {"parse": []}
        assert "@" not in message["content"]


# --- failures ---------------------------------------------------------------

def _failures():
    quoted = f"Max retries exceeded with url: {HOOK_PATH}"
    return {
        "timeout": [requests.Timeout(quoted)],
        "connection": [requests.ConnectionError(quoted)],
        "bad-address": [requests.exceptions.MissingSchema(WEBHOOK)],
        "unexpected": [RuntimeError(WEBHOOK)],
        "429-twice": [Reply(429, {"retry_after": 1}, text=WEBHOOK)] * 2,
        "404": [Reply(404, text=WEBHOOK)],
        "500": [Reply(500, text=WEBHOOK)],
        "400": [Reply(400, {"message": WEBHOOK}, text=WEBHOOK)],
        "redirect": [Reply(302, headers={"Location": WEBHOOK}, text=WEBHOOK)],
    }


@pytest.mark.parametrize("name", list(_failures()))
def test_a_failed_message_keeps_the_jobs_for_the_next_run(
        running, discord, waits, caplog, name):
    _store(running, "new-1")
    before = _watermark(running)
    discord.script = _failures()[name]

    with caplog.at_level(logging.DEBUG):
        _send(running)  # does not raise

    assert _watermark(running) == before
    assert any(r.levelno >= logging.WARNING for r in caplog.records)
    assert TOKEN not in caplog.text and "/api/webhooks" not in caplog.text

    discord.calls.clear()
    _send(running)
    assert len(discord.messages[0]["embeds"]) == 1
    assert _watermark(running) > before


@pytest.mark.parametrize("status", [200, 204])
def test_200_and_204_both_count_as_delivered(running, discord, status):
    _store(running, "new-1")
    discord.script = [Reply(status)]

    _send(running)
    _send(running)

    assert len(discord.calls) == 1


def test_each_post_has_a_time_limit_and_follows_no_redirect(running, discord):
    _store(running, "new-1")

    _send(running)

    assert 0 < discord.calls[0]["timeout"] <= 10
    assert discord.calls[0]["allow_redirects"] is False


@pytest.mark.parametrize("reply, wait", [
    (Reply(429, {"retry_after": 2.5}), 2.5),
    (Reply(429, {"retry_after": 600}), 10),
    (Reply(429, headers={"Retry-After": "3"}), 3),
])
def test_a_429_waits_as_asked_once_and_tries_again(running, discord, waits, reply, wait):
    _store(running, "new-1")
    before = _watermark(running)
    discord.script = [reply]

    _send(running)

    assert waits == [wait]
    assert len(discord.calls) == 2
    assert _watermark(running) > before


def test_a_429_is_retried_only_once(running, discord, waits):
    _store(running, "new-1")
    discord.script = [Reply(429, {"retry_after": 1})] * 3

    _send(running)

    assert len(discord.calls) == 2
    assert waits == [1]


def test_a_404_says_to_make_a_new_webhook(running, discord, caplog):
    _store(running, "new-1")
    discord.script = [Reply(404)]

    _send(running)

    assert "404" in caplog.text
    assert "new one" in caplog.text


class _Hook(BaseHTTPRequestHandler):
    received: list = []

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        type(self).received.append(self.path)
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


def _no_proxy_env():
    return {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}


def test_the_http_library_does_not_log_the_webhook(tmp_db, monkeypatch, caplog):
    """At debug level the library writes each request path into the log."""
    for name in list(os.environ):
        if "proxy" in name.lower():
            monkeypatch.delenv(name)
    _Hook.received = []
    server = HTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    disabled = logging.root.manager.disable
    try:
        monkeypatch.setenv("DISCORD_WEBHOOK_URL",
                           f"http://127.0.0.1:{server.server_port}{HOOK_PATH}")
        with caplog.at_level(logging.DEBUG):
            _send(tmp_db)
    finally:
        server.shutdown()
        server.server_close()

    assert _Hook.received == [HOOK_PATH]
    assert _watermark(tmp_db)
    assert TOKEN not in caplog.text and "/api/webhooks" not in caplog.text
    assert logging.root.manager.disable == disabled  # logging is as it was


def _command(db, **env):
    return subprocess.run(
        [sys.executable, "main.py", "--send-alerts", "--db", str(db)],
        cwd=str(BACKEND), capture_output=True, text=True, timeout=120,
        env={**_no_proxy_env(), "PYTHONDONTWRITEBYTECODE": "1", **env},
    )


def test_the_command_stays_green_when_discord_cannot_be_reached(tmp_db):
    res = _command(tmp_db, DISCORD_WEBHOOK_URL="http://127.0.0.1:1" + HOOK_PATH)

    assert res.returncode == 0, res.stderr
    assert "ConnectionError" in res.stdout + res.stderr
    assert TOKEN not in res.stdout + res.stderr
    assert "/api/webhooks" not in res.stdout + res.stderr
    assert _watermark(tmp_db) is None


def test_the_command_stays_green_when_the_database_cannot_be_read(tmp_path):
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a database" * 100)

    res = _command(broken, DISCORD_WEBHOOK_URL="http://127.0.0.1:1" + HOOK_PATH)

    assert res.returncode == 0, res.stderr
    assert "Traceback" not in res.stderr


def test_the_command_without_a_webhook_touches_no_database(tmp_path):
    path = tmp_path / "none.db"

    res = _command(path, DISCORD_WEBHOOK_URL="")

    assert res.returncode == 0, res.stderr
    assert not path.exists()


def test_what_was_sent_is_saved_in_the_database_file_itself(tmp_db, discord, tmp_path):
    # The workflow uploads the database file alone, without its write-ahead log,
    # so nothing may stay open. No garbage collection to tidy up behind it.
    gc.collect()
    gc.disable()
    try:
        _send(tmp_db)
        copy = tmp_path / "copy.db"
        shutil.copyfile(tmp_db, copy)
    finally:
        gc.enable()

    assert _watermark(str(copy))


# --- the other senders in the notifier --------------------------------------

def _other_senders():
    job = {"title": "Senior Data Engineer", "company": "Acme", "tier": "platinum",
           "relevance_score": 0.9, "url": "https://jobs.example.test/1"}
    return {
        "plain-discord": lambda n: n._send_discord_message("hi"),
        "discord": lambda n: n._send_discord("Acme", "Role", "", "u", "80%", "", ""),
        "telegram": lambda n: n._send_telegram("hi"),
        "slack": lambda n: n._send_slack("Acme", "Role", "", "u", "80%", "", ""),
        "whatsapp": lambda n: n._send_whatsapp("hi"),
        "unscraped": lambda n: n.notify_unscraped_tracking(["Globex"]),
        "tailor": lambda n: n._tailor_resume_for_job(job),
        "dream-job": lambda n: n.notify_dream_job(job),
    }


@pytest.fixture
def every_channel(monkeypatch):
    for name, value in {
        "DISCORD_WEBHOOK_URL": WEBHOOK, "TELEGRAM_BOT_TOKEN": TOKEN,
        "TELEGRAM_CHAT_ID": "1", "SLACK_WEBHOOK_URL": WEBHOOK,
        "TWILIO_ACCOUNT_SID": TOKEN, "TWILIO_AUTH_TOKEN": TOKEN,
        "TWILIO_WHATSAPP_TO": "whatsapp:+10000000000",
        "TAILOR_RESUME_API_URL": "https://tailor.example.test" + HOOK_PATH,
    }.items():
        monkeypatch.setenv(name, value)
    return _load_notifier(monkeypatch)


@pytest.mark.parametrize("answer", ["error", "refused"])
@pytest.mark.parametrize("name", list(_other_senders()))
def test_no_sender_logs_the_address_or_the_reply(
        every_channel, monkeypatch, caplog, name, answer):
    def post(*args, **kwargs):
        if answer == "error":
            raise requests.ConnectionError(f"Max retries exceeded with url: {HOOK_PATH}")
        return Reply(500, text=WEBHOOK)

    monkeypatch.setattr(requests, "post", post)

    with caplog.at_level(logging.DEBUG):
        _other_senders()[name](every_channel)

    assert TOKEN not in caplog.text and "/api/webhooks" not in caplog.text


# --- settings ---------------------------------------------------------------

@pytest.mark.parametrize("value", ["", "   ", " , ,"])
def test_an_empty_keyword_setting_behaves_like_the_default_list(
        tmp_db, discord, monkeypatch, value):
    defaults = _load_notifier(monkeypatch).DREAM_ROLE_KEYWORDS
    monkeypatch.setenv("DREAM_ROLE_KEYWORDS", value)

    assert _load_notifier(monkeypatch).DREAM_ROLE_KEYWORDS == defaults
    assert "data engineer" in defaults
    _store(tmp_db, "a")
    _send(tmp_db)
    assert discord.messages[0]["content"] == "Alerts are on. 1 open role matches now."


def test_a_keyword_setting_replaces_the_default_list(running, discord, monkeypatch):
    monkeypatch.setenv("DREAM_ROLE_KEYWORDS", "Analytics Engineer")
    _load_notifier(monkeypatch)
    _store(running, "de")
    _store(running, "ae", title="Analytics Engineer")

    _send(running)

    assert _titles(discord.messages[0]) == ["Analytics Engineer"]


# --- the optional sponsorship preference ------------------------------------

@pytest.mark.parametrize("value", [None, "", "yes", "something-else"])
def test_every_posting_is_sent_unless_the_sponsorship_option_is_named(
        running, discord, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("ALERT_OPTIONS", value)
    _store(running, "says-no", sponsorship=-1)

    _send(running)

    assert len(discord.messages[0]["embeds"]) == 1


def test_the_sponsorship_setting_leaves_out_postings_that_say_not_provided(
        running, discord, monkeypatch, caplog):
    monkeypatch.setenv("ALERT_OPTIONS", " other, skip-no-sponsorship ")
    _store(running, "says-no", sponsorship=-1)
    _store(running, "silent", sponsorship=0)
    _store(running, "says-yes", sponsorship=1)

    with caplog.at_level(logging.DEBUG):
        caplog.clear()
        _send(running)
        _send(running)

    assert len(discord.calls) == 1
    assert sorted(e["url"].rsplit("/", 1)[1] for e in discord.messages[0]["embeds"]) == [
        "says-yes", "silent"]
    assert discord.messages[0]["content"] == "2 new matching roles"
    # Run logs can be public, so they do not say the preference is on.
    said = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("alerts"))
    assert said and "sponsor" not in said.lower()


def test_the_setting_follows_what_ingest_read_in_the_posting(running, discord, monkeypatch):
    monkeypatch.setenv("ALERT_OPTIONS", "skip-no-sponsorship")
    company = {"name": "Acme", "ats": "greenhouse", "slug": "acme", "tier": "platinum"}
    conn = get_conn(running)
    for ext_id, text in (("refuses", "This role does not offer visa sponsorship."),
                         ("offers", "Visa sponsorship is available.")):
        ingest.ingest_posting(conn, {
            "external_id": ext_id, "title": "Senior Data Engineer", "location": "Remote",
            "url": f"https://jobs.example.test/{ext_id}", "description": f"<p>{text}</p>",
        }, company)
        conn.execute("UPDATE jobs SET relevance_score = 0.8 WHERE external_id = ?", (ext_id,))
    conn.commit()
    conn.close()

    _send(running)

    assert [e["url"].rsplit("/", 1)[1] for e in discord.messages[0]["embeds"]] == ["offers"]


def test_the_first_count_follows_the_sponsorship_setting(tmp_db, discord, monkeypatch):
    monkeypatch.setenv("ALERT_OPTIONS", " other, skip-no-sponsorship ")
    _store(tmp_db, "says-no", sponsorship=-1)
    _store(tmp_db, "silent")

    _send(tmp_db)

    assert discord.messages[0]["content"] == "Alerts are on. 1 open role matches now."
