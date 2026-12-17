"""05-A1: digest grouping, splitting, mark-digested-after-delivery, no empty sends, heartbeat once a day."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO

from direct import store
from direct.scheduler import delivery, digest, state

from tests.direct.test_scheduler_support import (NOW, FakeChannel, Sleeps, add_role, add_run, cov_target, hours_ago,
                                                 statuses)


def seed_history(conn):
    """Two recorded runs so the digest is not in 'cold start' (a single run means lost/empty history)."""
    add_run(conn, hours_ago(13), [cov_target("ExampleCo")])
    add_run(conn, hours_ago(1), [cov_target("ExampleCo")])


def run(conn, *senders, now=NOW, **kw):
    kw.setdefault("sleep", Sleeps())
    kw.setdefault("out", StringIO())
    return digest.run_digest(conn, now, [s.sender if isinstance(s, FakeChannel) else s for s in senders], **kw)


# --------------------------------------------------------------------------- grouping / content


def test_groups_by_company_best_score_first_and_shows_freshness_from_first_seen(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1, company="Beta Corp", score=0.71, first_seen=hours_ago(30))
    add_role(tmp_db, 2, company="Alpha Inc", score=0.95, first_seen=hours_ago(2))
    add_role(tmp_db, 3, company="Alpha Inc", score=0.80, first_seen=hours_ago(0.2))
    d = digest.build_digest(tmp_db, True, NOW)
    text = d.render("discord")
    assert d.kind == "digest" and len(d.pass_roles) == 3
    assert text.index("Alpha Inc") < text.index("Beta Corp")           # best score group first
    assert "Alpha Inc** (2)" in text and "Beta Corp** (1)" in text
    assert "30h old" in text and "2h old" in text and "<1h old" in text  # age from first_seen_at, in hours
    assert "<https://jobs.example.test/beta-corp/1>" in text             # apply URL, no unfurl in discord


def test_freshness_ignores_the_aggregator_posted_at(tmp_db):
    seed_history(tmp_db)
    url = add_role(tmp_db, 1, first_seen=hours_ago(3))
    tmp_db.execute("UPDATE roles SET posted_at = ? WHERE url = ?", ("2026-12-01T00:00:00Z", url))
    entry = digest.build_digest(tmp_db, True, NOW).pass_roles[0]
    assert entry["age_hours"] == 3.0


def test_comp_only_when_disclosed_reason_codes_and_claimed_markers(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1, comp=(180000, 220000), claimed_by="agent-7", reasons=[
        {"stage": "semantic", "rule": "above_pass", "detail": "free text that must not be echoed"},
        {"stage": "rerank", "rule": "fit_high", "detail": "x"},
        {"stage": "semantic", "rule": "above_pass", "detail": "duplicate code"},
        {"stage": "knockouts", "rule": "ok_a", "detail": "x"}, {"stage": "knockouts", "rule": "ok_b", "detail": "x"}])
    add_role(tmp_db, 2)
    text = digest.build_digest(tmp_db, True, NOW).render("discord")
    assert "comp 180k-220k" in text
    assert text.count("comp ") == 1                                     # role 2 discloses nothing
    assert "why: semantic.above_pass, rerank.fit_high, knockouts.ok_a" in text   # top 3 unique codes
    assert "ok_b" not in text and "free text that must not be echoed" not in text
    assert "claimed by agent-7" in text


def test_maybe_roles_are_a_separate_shorter_section(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1, verdict="PASS", comp=(100000, 120000))
    add_role(tmp_db, 2, verdict="MAYBE", score=0.5, company="Gamma LLC", comp=(100000, 120000))
    add_role(tmp_db, 3, verdict="LOW")
    add_role(tmp_db, 4, verdict="KNOCKOUT", score=0.0)
    text = digest.build_digest(tmp_db, True, NOW).render("discord")
    pass_part, maybe_part = text.split("**MAYBE (1)**")
    assert "Senior Data Engineer 1" in pass_part and "Gamma LLC" not in pass_part
    assert "Gamma LLC" in maybe_part and "Senior Data Engineer 2" in maybe_part
    assert "comp" not in maybe_part and "score" not in maybe_part       # the shorter form
    assert "Senior Data Engineer 3" not in text and "Senior Data Engineer 4" not in text


def test_only_new_roles_are_included_and_closed_roles_are_not(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1, status="digested")
    add_role(tmp_db, 2, status="claimed", claimed_by="a")
    closed = add_role(tmp_db, 3)
    tmp_db.execute("UPDATE roles SET closed_at = ?, status = 'closed' WHERE url = ?", ("2026-12-16T00:00:00Z", closed))
    add_role(tmp_db, 4)
    d = digest.build_digest(tmp_db, True, NOW)
    assert [e["title"] for e in d.pass_roles] == ["Senior Data Engineer 4"]


def test_awaiting_approval_section_lists_open_approvals(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1)
    add_role(tmp_db, 2, status="awaiting_approval", claimed_by="agent-9", company="Zeta")
    text = digest.build_digest(tmp_db, True, NOW).render("discord")
    assert "Awaiting your approval (1)" in text and "[claimed by agent-9]" in text


def test_payload_is_structured_and_json_serialisable(tmp_db):
    import json

    seed_history(tmp_db)
    add_role(tmp_db, 1, comp=(1, 2))
    payload = digest.build_digest(tmp_db, True, NOW).payload()
    json.dumps(payload)
    assert payload["kind"] == "digest" and payload["pass"][0]["comp_min"] == 1
    assert payload["health"]["has_run"] is True and payload["pass"][0]["reasons"] == ["semantic.above_pass"]


def test_telegram_flavor_escapes_markdown_control_characters(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1, title="Data_Engineer [Platform] *Core*", company="Snake_Case Co")
    text = digest.build_digest(tmp_db, True, NOW).render("telegram")
    assert "Data\\_Engineer \\[Platform] \\*Core\\*" in text and "Snake\\_Case Co" in text


# --------------------------------------------------------------------------- splitting


def test_messages_are_split_to_channel_limits(tmp_db):
    seed_history(tmp_db)
    for n in range(1, 41):
        add_role(tmp_db, n, company=f"Company {n % 7}", score=0.5 + n / 1000,
                 title="Senior Staff Machine Learning Platform Engineer " + "x" * 40, comp=(150000, 200000))
    disc, tele = FakeChannel("discord"), FakeChannel("telegram")
    out = run(tmp_db, disc, tele)
    assert out.sent and out.marked == 40
    assert len(disc.messages) > 1 and len(tele.messages) >= 1 and len(tele.messages) < len(disc.messages)
    assert all(len(m) <= 2000 for m in disc.messages)
    assert all(len(m) <= 4096 for m in tele.messages)
    assert disc.messages[0].startswith("[1/") and disc.messages[-1].startswith(f"[{len(disc.messages)}/")
    for n in range(1, 41):  # nothing lost in the split
        assert any(f"/{n}>" in m for m in disc.messages if "company-" in m)


def test_split_message_boundaries():
    assert delivery.split_message("", 2000) == []
    assert delivery.split_message("   \n", 2000) == []
    assert delivery.split_message("short", 2000) == ["short"]
    exact = "a" * 2000
    assert delivery.split_message(exact, 2000) == [exact]
    chunks = delivery.split_message("b" * 2001, 2000)
    assert len(chunks) == 2 and all(len(c) <= 2000 for c in chunks)
    big_line = "\n\n".join("line %d " % i + "z" * 300 for i in range(30))
    chunks = delivery.split_message(big_line, 4096)
    assert all(len(c) <= 4096 for c in chunks) and len(chunks) > 1
    assert "".join(c.split("] ", 1)[1] for c in chunks).count("line ") == 30


def test_pass_cap_leaves_the_rest_for_the_next_digest(tmp_db):
    seed_history(tmp_db)
    for n in range(1, 6):
        add_role(tmp_db, n, score=n / 10)
    ch = FakeChannel()
    out = run(tmp_db, ch, pass_cap=2)
    assert out.marked == 2 and "+3 more queued" in ch.messages[0]
    st = statuses(tmp_db)
    assert sorted(st.values()) == ["digested"] * 2 + ["new"] * 3
    assert [r["title"] for r in tmp_db.execute("SELECT title FROM roles WHERE status='digested' ORDER BY title")] == [
        "Senior Data Engineer 4", "Senior Data Engineer 5"]                  # the best two went first


def test_maybe_overflow_is_counted_and_marked(tmp_db):
    seed_history(tmp_db)
    for n in range(1, 6):
        add_role(tmp_db, n, verdict="MAYBE", score=0.4)
    ch = FakeChannel()
    out = run(tmp_db, ch, maybe_cap=2)
    assert "+3 more MAYBE" in ch.messages[0] and out.marked == 5


# --------------------------------------------------------------------------- mark digested only after delivery


def test_roles_stay_new_when_delivery_fails_and_go_out_next_time(tmp_db):
    seed_history(tmp_db)
    urls = [add_role(tmp_db, n) for n in (1, 2)]
    bad = FakeChannel(default=False)
    out = run(tmp_db, bad)
    assert not out.sent and out.marked == 0
    assert set(statuses(tmp_db).values()) == {"new"}
    assert store.get_kv(tmp_db, state.KV_LAST_DIGEST) is None             # watermark did not move either
    good = FakeChannel()
    out = run(tmp_db, good, now=NOW + timedelta(hours=4))
    assert out.sent and out.marked == 2 and set(statuses(tmp_db).values()) == {"digested"}
    assert all(u in good.messages[0] for u in [f"{u}" for u in urls])


def test_partial_delivery_of_a_split_digest_does_not_mark(tmp_db):
    seed_history(tmp_db)
    for n in range(1, 31):
        add_role(tmp_db, n, title="Senior Data Platform Engineer " + "y" * 60)
    flaky = FakeChannel(script=[True, False, False, False], default=False)    # chunk 1 ok, chunk 2 fails 3x
    out = run(tmp_db, flaky)
    assert len(flaky.messages) == 4 and not out.sent
    assert set(statuses(tmp_db).values()) == {"new"}


def test_one_good_channel_is_enough_and_the_failure_is_recorded(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1)
    out = run(tmp_db, FakeChannel("discord", default=False), FakeChannel("telegram"))
    assert out.sent and out.marked == 1
    rows = {r["channel"]: r["ok"] for r in tmp_db.execute("SELECT channel, ok FROM scheduler_deliveries")}
    assert rows == {"discord": 0, "telegram": 1}


def test_running_twice_is_idempotent(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1)
    ch = FakeChannel()
    first = run(tmp_db, ch)
    second = run(tmp_db, ch, now=NOW + timedelta(hours=4))
    assert first.sent and first.marked == 1
    assert second.kind == "empty" and not second.sent
    assert len(ch.messages) == 1


def test_a_role_claimed_during_delivery_is_not_overwritten(tmp_db):
    seed_history(tmp_db)
    url = add_role(tmp_db, 1)

    def claim_while_sending(_text):
        assert store.claim_role(tmp_db, url, "agent-1", NOW)
        return True

    out = run(tmp_db, delivery.Sender("discord", 2000, claim_while_sending))
    assert out.sent and out.marked == 0
    assert store.get_role(tmp_db, url)["status"] == "claimed"


def test_mark_digested_is_atomic_with_the_watermark(tmp_db):
    add_role(tmp_db, 1)
    add_role(tmp_db, 2)
    urls = [r["url"] for r in tmp_db.execute("SELECT url FROM roles")]
    assert digest.mark_digested(tmp_db, urls, NOW) == 2
    assert store.get_kv(tmp_db, state.KV_LAST_DIGEST) == "2026-12-16T12:00:00Z"
    assert store.get_kv(tmp_db, state.KV_LAST_HEARTBEAT_DATE) == "2026-12-16"
    assert not tmp_db.in_transaction


# --------------------------------------------------------------------------- never empty, heartbeat once a day


def test_no_new_roles_and_heartbeat_already_sent_means_no_message(tmp_db):
    seed_history(tmp_db)
    store.set_kv(tmp_db, state.KV_LAST_HEARTBEAT_DATE, "2026-12-16", "2026-12-16T01:00:00Z")
    ch = FakeChannel()
    out = run(tmp_db, ch)
    assert out.kind == "empty" and ch.messages == []


def test_digest_never_sends_an_empty_message_even_with_only_non_pass_roles(tmp_db):
    seed_history(tmp_db)
    store.set_kv(tmp_db, state.KV_LAST_HEARTBEAT_DATE, "2026-12-16", "2026-12-16T01:00:00Z")
    add_role(tmp_db, 1, verdict="LOW")
    add_role(tmp_db, 2, verdict="KNOCKOUT", score=0.0)
    ch = FakeChannel()
    assert run(tmp_db, ch).kind == "empty" and ch.messages == []


def test_heartbeat_at_most_once_a_day_and_carries_coverage_health(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("A"), cov_target("B")])
    add_run(tmp_db, hours_ago(1), [cov_target("A"), cov_target("B", "error"), cov_target("C", "blocked")],
            flags={"degraded": ["rerank: ollama unreachable"]})
    ch = FakeChannel()
    first = run(tmp_db, ch)
    assert first.kind == "heartbeat" and first.sent and len(ch.messages) == 1
    msg = ch.messages[0]
    assert "heartbeat" in msg and "1/3 targets ok" in msg and "1 error" in msg and "1 blocked" in msg
    assert "degraded: rerank" in msg and "last sweep 1h ago" in msg
    same_day = run(tmp_db, ch, now=NOW + timedelta(hours=6))
    assert same_day.kind == "empty" and len(ch.messages) == 1
    next_day = run(tmp_db, ch, now=NOW + timedelta(hours=26))
    assert next_day.kind == "heartbeat" and len(ch.messages) == 2


def test_failed_heartbeat_delivery_is_retried_the_same_day(tmp_db):
    seed_history(tmp_db)
    assert not run(tmp_db, FakeChannel(default=False)).sent
    ok = FakeChannel()
    assert run(tmp_db, ok, now=NOW + timedelta(hours=3)).sent and len(ok.messages) == 1


def test_a_full_digest_counts_as_the_days_heartbeat(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1)
    ch = FakeChannel()
    assert run(tmp_db, ch).kind == "digest"
    later = run(tmp_db, ch, now=NOW + timedelta(hours=5))
    assert later.kind == "empty" and len(ch.messages) == 1


def test_heartbeat_without_any_recorded_run(tmp_db):
    ch = FakeChannel()
    out = run(tmp_db, ch)
    assert out.kind == "heartbeat" and "no sweep recorded yet" in ch.messages[0]


# --------------------------------------------------------------------------- cold start (lost or empty history)


def test_single_run_history_is_baselined_not_flooded(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("ExampleCo")])
    for n in range(1, 4):
        add_role(tmp_db, n)
    ch = FakeChannel()
    out = run(tmp_db, ch)
    assert out.kind == "cold_start" and out.sent and out.marked == 3
    assert len(ch.messages) == 1 and "3 PASS" in ch.messages[0] and "baselined" in ch.messages[0]
    assert "jobs.example.test" not in ch.messages[0]
    assert set(statuses(tmp_db).values()) == {"digested"}


def test_send_initial_sends_the_roles_on_a_single_run_history(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("ExampleCo")])
    add_role(tmp_db, 1)
    ch = FakeChannel()
    out = run(tmp_db, ch, send_initial=True)
    assert out.kind == "digest" and "jobs.example.test" in ch.messages[0]


# --------------------------------------------------------------------------- dry run


def test_dry_run_prints_and_changes_nothing(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1)
    buf = StringIO()
    ch = FakeChannel()
    out = digest.run_digest(tmp_db, NOW, [ch.sender], dry_run=True, out=buf)
    assert out.kind == "digest" and not out.sent and out.marked == 0
    assert ch.messages == []
    assert "dry run" in buf.getvalue() and "Senior Data Engineer 1" in buf.getvalue()
    assert statuses(tmp_db) == {"https://jobs.example.test/exampleco/1": "new"}
    assert store.get_kv(tmp_db, state.KV_LAST_DIGEST) is None
    assert not state.table_exists(tmp_db, "scheduler_deliveries")


# --------------------------------------------------------------------------- placeholder candidate profile (CI)


def seed_example_history(conn):
    add_run(conn, hours_ago(13), [cov_target("ExampleCo")], flags={"candidate_is_example": True})
    add_run(conn, hours_ago(1), [cov_target("ExampleCo")], flags={"candidate_is_example": True})


def test_placeholder_profile_withholds_roles_and_sends_only_a_labelled_heartbeat(tmp_db):
    seed_example_history(tmp_db)
    for n in range(1, 4):
        add_role(tmp_db, n)
    ch = FakeChannel()
    out = run(tmp_db, ch, env={})
    assert out.kind == "heartbeat" and out.sent and out.marked == 0
    assert len(ch.messages) == 1 and "WITHHELD" in ch.messages[0] and "3 PASS" in ch.messages[0]
    assert "jobs.example.test" not in ch.messages[0] and "Senior Data Engineer" not in ch.messages[0]
    assert set(statuses(tmp_db).values()) == {"new"}              # nothing marked: they are not lost
    assert run(tmp_db, ch, env={}, now=NOW + timedelta(hours=5)).kind == "empty"   # heartbeat once a day
    assert len(ch.messages) == 1


def test_placeholder_profile_override_env_sends_the_digest(tmp_db):
    seed_example_history(tmp_db)
    add_role(tmp_db, 1)
    ch = FakeChannel()
    out = run(tmp_db, ch, env={digest.ENV_ALLOW_EXAMPLE_DIGEST: "1"})
    assert out.kind == "digest" and out.marked == 1 and "jobs.example.test" in ch.messages[0]
    assert "placeholder candidate profile" in ch.messages[0]        # still labelled in the footer


def test_real_profile_is_unaffected_by_the_gate(tmp_db):
    seed_history(tmp_db)
    add_role(tmp_db, 1)
    assert run(tmp_db, FakeChannel(), env={}).kind == "digest"
