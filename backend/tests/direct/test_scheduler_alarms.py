"""05-A2: alarm dedupe, re-alert timing, resolution notice, and every trigger type."""

from __future__ import annotations

import re
from datetime import timedelta
from io import StringIO

from direct.scheduler import alarms, state

from tests.direct.test_scheduler_support import NOW, FakeChannel, Sleeps, add_run, cov_target, hours_ago

ENV: dict = {}


def tick(conn, ch, at, *, env=None, **kw):
    kw.setdefault("sleep", Sleeps())
    kw.setdefault("out", StringIO())
    return alarms.run_alarms(conn, at, [ch.sender], env=ENV if env is None else env, **kw)


def two_runs(conn, before, after, *, flags=None, errors=None, at=1):
    add_run(conn, hours_ago(at + 12), before)
    add_run(conn, hours_ago(at), after, flags=flags, errors=errors)


def keys(out):
    return sorted(out.active)


def rows(conn):
    return {r["key"]: dict(r) for r in conn.execute("SELECT * FROM scheduler_alarms")}


# --------------------------------------------------------------------------- each trigger type


def test_ok_to_failure_statuses_raise_new_failure(tmp_db):
    for status in ("error", "blocked", "timeout"):
        tmp_db.execute("DELETE FROM runs")
        tmp_db.execute("DELETE FROM scheduler_alarms") if state.table_exists(tmp_db, "scheduler_alarms") else None
        two_runs(tmp_db, [cov_target("A")], [cov_target("A", status, count=0)])
        ch = FakeChannel()
        out = tick(tmp_db, ch, NOW)
        assert "new_failure:A" in keys(out), status
        assert f"ok -> {status}" in ch.messages[0]


def test_failure_severity_critical_for_error_and_timeout_warning_for_blocked(tmp_db):
    two_runs(tmp_db, [cov_target("A"), cov_target("B"), cov_target("C")],
             [cov_target("A", "error"), cov_target("B", "timeout"), cov_target("C", "rate_limited")])
    out = tick(tmp_db, FakeChannel(), NOW)
    assert {k: a.severity for k, a in out.active.items()} == {
        "new_failure:A": "critical", "new_failure:B": "critical", "new_failure:C": "warning"}


def test_a_target_that_was_already_failing_does_not_raise_new_failure(tmp_db):
    two_runs(tmp_db, [cov_target("A", "error")], [cov_target("A", "error")])
    assert keys(tick(tmp_db, FakeChannel(), NOW)) == []


def test_neutral_statuses_are_not_alarms(tmp_db):
    two_runs(tmp_db, [cov_target("A"), cov_target("B")],
             [cov_target("A", "restricted"), cov_target("B", "unsupported")])
    assert keys(tick(tmp_db, FakeChannel(), NOW)) == []


def test_count_drop_over_half_raises_and_exactly_half_does_not(tmp_db):
    two_runs(tmp_db, [cov_target("A", count=100), cov_target("B", count=100)],
             [cov_target("A", count=49), cov_target("B", count=50)])
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW)
    assert keys(out) == ["count_drop:A"] and "fell 100 -> 49" in ch.messages[0]


def test_tenant_migrated_is_critical_even_on_the_first_run(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("Walmart", "tenant_migrated", count=0, ats="workday",
                                                 detail="host moved wd1 -> wd504")])
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW)
    assert out.active["tenant_migrated:Walmart"].severity == "critical"
    assert "tenant migrated" in ch.messages[0] and "wd504" in ch.messages[0]


def test_token_404_raises(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("Klarna", "not_found", count=0, ats="greenhouse")])
    ch = FakeChannel()
    assert keys(tick(tmp_db, ch, NOW)) == ["token_404:Klarna"]
    assert "404" in ch.messages[0]


def test_collector_import_errors_raise(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("A")],
            errors=[{"kind": "import", "module": "direct.collectors.portal_x", "error": "ImportError: no module"}])
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW)
    assert keys(out) == ["import_error:direct.collectors.portal_x"]
    assert "failed to import" in ch.messages[0]


def test_placeholder_candidate_raises(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("A")], flags={"candidate_is_example": True})
    assert keys(tick(tmp_db, FakeChannel(), NOW)) == ["candidate_is_example"]


def test_degraded_model_flags_raise_per_component_and_expected_ones_are_suppressed(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("A")],
            flags={"degraded": ["semantic: embedder missing", "rerank: rerank=skipped (ollama unreachable)"]})
    assert keys(tick(tmp_db, FakeChannel(), NOW)) == ["degraded:rerank", "degraded:semantic"]
    out = tick(tmp_db, FakeChannel(), NOW + timedelta(minutes=5), env={"DIRECT_EXPECTED_DEGRADED": "rerank"})
    assert keys(out) == ["degraded:semantic"]


def test_state_not_restored_comes_from_the_environment(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("A")])
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW, env={"DIRECT_STATE_RESTORED": "false", "DIRECT_STATE_DETAIL": "no database file was restored"})
    assert out.active["state_not_restored"].severity == "critical"
    assert "freshness is unreliable" in ch.messages[0] and "no database file was restored" in ch.messages[0]
    assert keys(tick(tmp_db, FakeChannel(), NOW + timedelta(hours=1), env={"DIRECT_STATE_RESTORED": "true"})) == []


def test_stale_sweep_when_no_recent_run_or_no_run_at_all(tmp_db):
    ch = FakeChannel()
    assert keys(tick(tmp_db, ch, NOW)) == ["stale_sweep"] and "no sweep has ever" in ch.messages[0]
    add_run(tmp_db, hours_ago(20), [cov_target("A")])
    out = tick(tmp_db, FakeChannel(), NOW + timedelta(minutes=1))
    assert keys(out) == ["stale_sweep"] and "no sweep for 20h" in out.active["stale_sweep"].title
    add_run(tmp_db, hours_ago(1), [cov_target("A")])
    assert keys(tick(tmp_db, FakeChannel(), NOW + timedelta(minutes=2))) == []


def test_failed_sweep_step_raises_from_the_environment(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("A")])
    out = tick(tmp_db, FakeChannel(), NOW, env={"DIRECT_SWEEP_OUTCOME": "failure"})
    assert keys(out) == ["sweep_failed"]
    assert keys(tick(tmp_db, FakeChannel(), NOW, env={"DIRECT_SWEEP_OUTCOME": "success"})) == []


# --------------------------------------------------------------------------- dedupe


def test_the_same_alarm_is_not_resent_every_run(tmp_db):
    two_runs(tmp_db, [cov_target("A")], [cov_target("A", "error")])
    ch = FakeChannel()
    first = tick(tmp_db, ch, NOW)
    assert len(first.notices) == 1 and first.sent and len(ch.messages) == 1
    add_run(tmp_db, NOW - timedelta(minutes=30), [cov_target("A", "error")])          # still failing
    second = tick(tmp_db, ch, NOW + timedelta(hours=4))
    assert second.notices == [] and len(ch.messages) == 1 and keys(second) == ["new_failure:A"]
    assert rows(tmp_db)["new_failure:A"]["notify_count"] == 1


def test_open_alarm_survives_runs_with_no_new_edge(tmp_db):
    two_runs(tmp_db, [cov_target("A", count=50)], [cov_target("A", count=10)])
    tick(tmp_db, FakeChannel(), NOW)
    for i in range(3):                                                  # steady at 10, never recovering
        add_run(tmp_db, NOW + timedelta(hours=i), [cov_target("A", count=10)])
    out = tick(tmp_db, FakeChannel(), NOW + timedelta(hours=3))
    assert keys(out) == ["count_drop:A"] and out.notices == []


def test_an_edge_between_two_alarm_evaluations_is_not_lost(tmp_db):
    add_run(tmp_db, hours_ago(30), [cov_target("A"), cov_target("B")])
    tick(tmp_db, FakeChannel(), hours_ago(29))                         # evaluated up to run 1
    add_run(tmp_db, hours_ago(20), [cov_target("A", "error"), cov_target("B")])   # the edge
    add_run(tmp_db, hours_ago(8), [cov_target("A", "error"), cov_target("B")])    # alarms step was skipped for both
    out = tick(tmp_db, FakeChannel(), hours_ago(1))
    assert "new_failure:A" in keys(out)


def test_distinct_alarms_are_batched_in_one_message(tmp_db):
    two_runs(tmp_db, [cov_target("A"), cov_target("B"), cov_target("C", count=100)],
             [cov_target("A", "error"), cov_target("B", "tenant_migrated"), cov_target("C", count=10)])
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW)
    assert len(out.notices) == 3 and len(ch.messages) == 1


# --------------------------------------------------------------------------- re-alert timing


def test_unresolved_alarm_is_reminded_after_n_hours_not_before(tmp_db):
    two_runs(tmp_db, [cov_target("A")], [cov_target("A", "error")])
    ch = FakeChannel()
    tick(tmp_db, ch, NOW, realert_hours=24)
    add_run(tmp_db, NOW + timedelta(hours=10), [cov_target("A", "error")])
    assert tick(tmp_db, ch, NOW + timedelta(hours=23, minutes=59), realert_hours=24).notices == []
    out = tick(tmp_db, ch, NOW + timedelta(hours=24), realert_hours=24)
    assert [n.type for n in out.notices] == ["reminder"] and "STILL UNRESOLVED" in ch.messages[-1]
    assert "open 24h" in ch.messages[-1]
    add_run(tmp_db, NOW + timedelta(hours=24), [cov_target("A", "error")])
    assert tick(tmp_db, ch, NOW + timedelta(hours=25), realert_hours=24).notices == []     # timer restarted
    assert rows(tmp_db)["new_failure:A"]["notify_count"] == 2


def test_realert_interval_is_configurable(tmp_db):
    two_runs(tmp_db, [cov_target("A")], [cov_target("A", "error")])
    ch = FakeChannel()
    tick(tmp_db, ch, NOW, realert_hours=6)
    add_run(tmp_db, NOW + timedelta(hours=5), [cov_target("A", "error")])
    assert [n.type for n in tick(tmp_db, ch, NOW + timedelta(hours=6), realert_hours=6).notices] == ["reminder"]


# --------------------------------------------------------------------------- resolution


def test_resolution_notice_is_sent_once_when_the_target_recovers(tmp_db):
    two_runs(tmp_db, [cov_target("A")], [cov_target("A", "error")], at=12)
    ch = FakeChannel()
    tick(tmp_db, ch, NOW - timedelta(hours=11))
    add_run(tmp_db, NOW - timedelta(hours=1), [cov_target("A")])      # fixed
    out = tick(tmp_db, ch, NOW)
    assert [n.type for n in out.notices] == ["resolved"] and out.sent
    assert "RESOLVED" in ch.messages[-1] and "resolved after 11h" in ch.messages[-1]
    assert rows(tmp_db)["new_failure:A"]["resolved_at"] is not None
    again = tick(tmp_db, ch, NOW + timedelta(hours=4))
    assert again.notices == [] and len(ch.messages) == 2


def test_count_drop_resolves_when_the_count_recovers(tmp_db):
    two_runs(tmp_db, [cov_target("A", count=100)], [cov_target("A", count=10)], at=12)
    ch = FakeChannel()
    tick(tmp_db, ch, hours_ago(11))
    add_run(tmp_db, hours_ago(1), [cov_target("A", count=90)])
    assert [n.type for n in tick(tmp_db, ch, NOW).notices] == ["resolved"]


def test_level_alarms_resolve_when_the_condition_clears(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("A")], flags={"candidate_is_example": True})
    ch = FakeChannel()
    tick(tmp_db, ch, hours_ago(12))
    add_run(tmp_db, hours_ago(1), [cov_target("A")])
    out = tick(tmp_db, ch, NOW)
    assert [n.type for n in out.notices] == ["resolved"]


def test_an_alarm_that_was_never_announced_resolves_silently(tmp_db):
    two_runs(tmp_db, [cov_target("A")], [cov_target("A", "error")], at=12)
    tick(tmp_db, FakeChannel(default=False), hours_ago(11))            # delivery failed: never announced
    add_run(tmp_db, hours_ago(1), [cov_target("A")])
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW)
    assert out.notices == [] and ch.messages == []                     # nothing to resolve out loud


def test_a_returning_alarm_is_announced_again(tmp_db):
    two_runs(tmp_db, [cov_target("A")], [cov_target("A", "error")], at=30)
    ch = FakeChannel()
    tick(tmp_db, ch, hours_ago(29))
    add_run(tmp_db, hours_ago(20), [cov_target("A")])
    tick(tmp_db, ch, hours_ago(19))                                    # resolved
    add_run(tmp_db, hours_ago(8), [cov_target("A", "blocked")])
    out = tick(tmp_db, ch, hours_ago(7))
    assert [n.type for n in out.notices] == ["new"]
    assert rows(tmp_db)["new_failure:A"]["notify_count"] == 1


def test_count_drop_alarm_expires_so_a_shrunk_board_does_not_nag_forever(tmp_db):
    two_runs(tmp_db, [cov_target("A", count=100)], [cov_target("A", count=10)], at=100)
    ch = FakeChannel()
    tick(tmp_db, ch, hours_ago(99))
    for h in (80, 40, 5):
        add_run(tmp_db, hours_ago(h), [cov_target("A", count=10)])
    out = tick(tmp_db, ch, NOW, count_drop_expire_hours=72)
    assert [n.type for n in out.notices] == ["resolved"]


# --------------------------------------------------------------------------- delivery interplay and dry run


def test_failed_delivery_keeps_the_notice_due_so_it_is_retried(tmp_db):
    two_runs(tmp_db, [cov_target("A")], [cov_target("A", "error")])
    assert not tick(tmp_db, FakeChannel(default=False), NOW).sent
    assert rows(tmp_db)["new_failure:A"]["last_notified_at"] is None
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW + timedelta(minutes=30))
    assert out.sent and [n.type for n in out.notices] == ["new"]


def test_dry_run_prints_what_would_be_sent_and_persists_nothing(tmp_db):
    two_runs(tmp_db, [cov_target("A")], [cov_target("A", "error")])
    buf, ch = StringIO(), FakeChannel()
    out = alarms.run_alarms(tmp_db, NOW, [ch.sender], env=ENV, dry_run=True, out=buf)
    assert len(out.notices) == 1 and not out.sent and ch.messages == []
    assert "NEW (1)" in buf.getvalue()
    assert not state.table_exists(tmp_db, "scheduler_alarms")          # even the table creation was rolled back
    live = tick(tmp_db, FakeChannel(), NOW)                            # the real run still sees it as new
    assert [n.type for n in live.notices] == ["new"]


def test_notices_are_split_to_the_channel_limit(tmp_db):
    names = [f"Company-{i:03d}" for i in range(80)]
    two_runs(tmp_db, [cov_target(n) for n in names], [cov_target(n, "error", detail="x" * 150) for n in names])
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW)
    assert out.sent and len(ch.messages) > 1 and all(len(m) <= 2000 for m in ch.messages)


def test_no_alarms_and_nothing_to_resolve_sends_nothing(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("A")])
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW)
    assert out.notices == [] and ch.messages == [] and out.delivery is None


def test_alarm_text_never_echoes_secret_looking_env_or_candidate_values(tmp_db):
    add_run(tmp_db, hours_ago(1), [cov_target("A")], flags={"candidate_is_example": True})
    ch = FakeChannel()
    tick(tmp_db, ch, NOW, env={"DISCORD_WEBHOOK_URL": "https://discord.example.test/hook/SECRET"})
    assert "SECRET" not in "".join(ch.messages)


# --------------------------------------------------------------------------- fast sweeps omit tier 2/3 targets


def _resolved_notice(message: str) -> bool:
    return re.search(r"(?<!UN)RESOLVED \(", message) is not None


def test_failure_alarm_survives_fast_runs_that_omit_the_target(tmp_db):
    """full(error), fast(absent), fast(absent), full(error): one NEW, never a false RESOLVED."""
    add_run(tmp_db, hours_ago(40), [cov_target("A"), cov_target("T1")], mode="full")
    add_run(tmp_db, hours_ago(30), [cov_target("A", "error", count=0), cov_target("T1")], mode="full")
    ch = FakeChannel()
    out = tick(tmp_db, ch, hours_ago(29))
    assert keys(out) == ["new_failure:A"] and len(ch.messages) == 1
    for h in (20, 10):
        add_run(tmp_db, hours_ago(h), [cov_target("T1")], mode="fast")
        out = tick(tmp_db, ch, hours_ago(h - 0.5))
        assert keys(out) == ["new_failure:A"], h
        assert not any(_resolved_notice(m) for m in ch.messages)
        assert rows(tmp_db)["new_failure:A"]["resolved_at"] is None
    add_run(tmp_db, hours_ago(1), [cov_target("A", "error", count=0), cov_target("T1")], mode="full")
    out = tick(tmp_db, ch, NOW)
    assert keys(out) == ["new_failure:A"]
    assert not any(_resolved_notice(m) for m in ch.messages), ch.messages


def test_edge_is_found_against_the_latest_earlier_run_that_has_the_target(tmp_db):
    """full(ok), fast(absent), full(error) still raises the ok -> error edge."""
    add_run(tmp_db, hours_ago(30), [cov_target("A"), cov_target("T1")], mode="full")
    add_run(tmp_db, hours_ago(20), [cov_target("T1")], mode="fast")
    add_run(tmp_db, hours_ago(1), [cov_target("A", "error", count=0), cov_target("T1")], mode="full")
    ch = FakeChannel()
    out = tick(tmp_db, ch, NOW)
    assert keys(out) == ["new_failure:A"] and "ok -> error" in ch.messages[0]


def test_edge_is_not_lost_when_the_failing_run_is_a_fast_run_after_a_fast_run_without_the_target(tmp_db):
    add_run(tmp_db, hours_ago(30), [cov_target("T1"), cov_target("T0")], mode="full")
    add_run(tmp_db, hours_ago(20), [cov_target("T0")], mode="fast")
    add_run(tmp_db, hours_ago(1), [cov_target("T1", "error", count=0), cov_target("T0")], mode="full")
    assert keys(tick(tmp_db, FakeChannel(), NOW)) == ["new_failure:T1"]


def test_alarm_resolves_when_a_full_run_shows_the_target_ok_and_when_a_full_run_drops_it(tmp_db):
    add_run(tmp_db, hours_ago(30), [cov_target("A"), cov_target("B")], mode="full")
    add_run(tmp_db, hours_ago(20), [cov_target("A", "error"), cov_target("B", "error")], mode="full")
    ch = FakeChannel()
    tick(tmp_db, ch, hours_ago(19))
    add_run(tmp_db, hours_ago(1), [cov_target("A")], mode="full")      # A fixed; B removed from the list
    out = tick(tmp_db, ch, NOW)
    assert keys(out) == []
    assert any("RESOLVED (2)" in m for m in ch.messages)


def test_count_drop_alarm_also_survives_a_fast_run_gap(tmp_db):
    add_run(tmp_db, hours_ago(30), [cov_target("A", count=100), cov_target("T1")], mode="full")
    add_run(tmp_db, hours_ago(20), [cov_target("A", count=10), cov_target("T1")], mode="full")
    ch = FakeChannel()
    tick(tmp_db, ch, hours_ago(19))
    add_run(tmp_db, hours_ago(10), [cov_target("T1")], mode="fast")
    assert keys(tick(tmp_db, ch, hours_ago(9))) == ["count_drop:A"]
