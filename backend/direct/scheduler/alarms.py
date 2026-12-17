"""Coverage alarms with de-duplication state.

Inputs: the foundation's ``pipeline.diff_coverage`` (target went ok -> failure,
count drop > 50%, tenant_migrated, 404 token) plus level checks on the latest
run (collector import errors, placeholder candidate, degraded-model flags, stale
sweep) and on the environment (state not restored).

State machine (table ``scheduler_alarms``, one row per alarm key):

* condition appears            -> row opened, ONE "NEW" notice
* condition still holds        -> silent, except a "STILL UNRESOLVED" reminder
                                  every ``realert_hours`` (default 24)
* condition gone               -> row resolved, ONE "RESOLVED" notice (only if the
                                  alarm had been announced)
* condition returns            -> row re-opened, new notice

Notices are derived from the rows, so a failed delivery is simply retried on the
next run (``last_notified_at`` / ``resolved_notified_at`` only advance after a
successful delivery).  Failure alarms are *level* triggered: ``diff_coverage``
only reports the ok -> failure edge, so an open alarm is kept while the target
is still failing, and the edges of every run since the last evaluation are
considered, so a skipped ``alarms`` step cannot lose an alarm.  A ``count_drop``
alarm expires after ``count_drop_expire_hours`` (a board that legitimately
shrank must not nag forever).

Environment inputs (set by the workflow): ``DIRECT_STATE_RESTORED`` (``false`` =>
``state_not_restored`` alarm, ``DIRECT_STATE_DETAIL`` optional text) and
``DIRECT_EXPECTED_DEGRADED`` (comma list of components, e.g. ``rerank``, whose
degradation is expected and therefore not alarmed) and ``DIRECT_SWEEP_OUTCOME``
(``failure`` / ``cancelled`` => ``sweep_failed`` alarm; the sweep step of the
workflow is allowed to fail without skipping the digest and alarms steps).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Mapping, Optional, Sequence, TextIO

from direct import coverage_rules, store
from direct.models import COVERAGE_NEUTRAL_STATUSES, COVERAGE_OK_STATUSES, COVERAGE_STATUSES
from direct.pipeline import diff_coverage
from direct.scheduler import delivery, state
from direct.scheduler.delivery import Fmt, Sender

DEFAULT_REALERT_HOURS = 24.0
DEFAULT_STALE_HOURS = 14.0          # the digest schedule's longest gap is ~11.4h
DEFAULT_COUNT_DROP_EXPIRE_HOURS = 72.0
DEFAULT_EMPTY_RUNS = coverage_rules.DEFAULT_EMPTY_RUNS   # PRD #160: consecutive empty runs before "suspicious_empty"
HISTORY_WINDOW = 12                 # runs examined for un-evaluated edges
DETAIL_CLIP = 160

FAILURE_STATUSES = COVERAGE_STATUSES - COVERAGE_OK_STATUSES - COVERAGE_NEUTRAL_STATUSES
_OWN_KIND_STATUSES = {"tenant_migrated", "not_found"}
_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}

ENV_STATE_RESTORED = "DIRECT_STATE_RESTORED"
ENV_STATE_DETAIL = "DIRECT_STATE_DETAIL"
ENV_SWEEP_OUTCOME = "DIRECT_SWEEP_OUTCOME"
ENV_EXPECTED_DEGRADED = "DIRECT_EXPECTED_DEGRADED"


@dataclass
class Alarm:
    key: str
    kind: str
    severity: str
    title: str
    detail: str = ""
    company: Optional[str] = None
    context: dict = field(default_factory=dict)


def _clip(text: Any, limit: int = DETAIL_CLIP) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


# --------------------------------------------------------------------------- #
# Building alarms
# --------------------------------------------------------------------------- #


def _from_diff(c: Mapping) -> Alarm:
    kind, company, ats = c["kind"], c["company"], c.get("ats") or "?"
    who = f"{company} ({ats})"
    detail = _clip(c.get("detail"))
    if kind == "new_failure":
        sev = "critical" if c.get("status") in ("error", "timeout") else "warning"
        return Alarm(f"new_failure:{company}", kind, sev,
                     f"{who}: {c.get('previous_status')} -> {c.get('status')}", detail, company)
    if kind == "count_drop":
        return Alarm(f"count_drop:{company}", kind, "warning",
                     f"{who}: job count fell {c.get('previous_count')} -> {c.get('count')}", detail, company,
                     {"baseline": c.get("previous_count") or 0})
    if kind == "tenant_migrated":
        return Alarm(f"tenant_migrated:{company}", kind, "critical",
                     f"{who}: tenant migrated, endpoint needs updating", detail, company)
    return Alarm(f"token_404:{company}", "token_404", "warning",
                 f"{who}: board token / slug answers 404", detail, company)


def _from_rule(f: Mapping) -> Alarm:
    """Alarm for one ``coverage_rules`` finding (PRD #160)."""
    company, ats = f.get("company"), f.get("ats") or "?"
    who = f"{company} ({ats})"
    if f["kind"] == "suspicious_empty":
        return Alarm(
            f"suspicious_empty:{company}", "suspicious_empty", "warning",
            f"{who}: {f['empty_runs']} consecutive empty runs after {f['last_nonzero_count']} roles",
            "the board may have moved or been emptied by a bug; its roles stay open (an empty board never closes "
            "roles automatically): check the careers page, then close them by hand or fix the target",
            company, {"baseline": f["last_nonzero_count"]})
    raise ValueError(f"unknown coverage rule kind {f['kind']!r}")


def _alarm_from_row(row: Mapping) -> Alarm:
    try:
        ctx = json.loads(row["context"] or "{}")
    except ValueError:
        ctx = {}
    return Alarm(row["key"], row["kind"], row["severity"], row["title"], row["detail"] or "", row["company"], ctx)


def _target(cov: Mapping, company: Optional[str]) -> Optional[Mapping]:
    for t in cov.get("targets", []):
        if t.get("company") == company:
            return t
    return None


def run_mode(run: Mapping) -> Optional[str]:
    return run.get("mode") or (run.get("coverage") or {}).get("mode")


def still_holds(alarm: Alarm, latest_cov: Mapping, first_raised: Optional[datetime], now: datetime,
                count_drop_expire_hours: float, *, latest_is_full: bool = False) -> bool:
    """Does the condition behind ``alarm`` still hold in the latest coverage?

    A target absent from the latest coverage is UNKNOWN, not fixed: fast sweeps only visit the
    tier 0/1 targets.  Only a full sweep that lacks the target (it was removed from the target
    list) closes its alarm.
    """
    kind = alarm.kind
    if kind in ("new_failure", "count_drop", "tenant_migrated", "token_404"):
        t = _target(latest_cov, alarm.company)
        if t is None:
            return not latest_is_full
        status = t.get("status")
        if kind == "new_failure":
            return status in FAILURE_STATUSES and status not in _OWN_KIND_STATUSES
        if kind == "tenant_migrated":
            return status == "tenant_migrated"
        if kind == "token_404":
            return status == "not_found"
        if first_raised and state.hours_between(now, first_raised) > count_drop_expire_hours:
            return False
        baseline = alarm.context.get("baseline") or 0
        return status in COVERAGE_OK_STATUSES and (t.get("count") or 0) < 0.5 * baseline
    if kind == "import_error":
        return any(e.get("kind") == "import" and f"import_error:{e.get('module')}" == alarm.key
                   for e in latest_cov.get("errors", []))
    return True  # level alarms are recomputed from scratch every run


def expected_degraded(env: Mapping[str, str]) -> set[str]:
    return {c.strip() for c in (env.get(ENV_EXPECTED_DEGRADED) or "").split(",") if c.strip()}


def global_alarms(latest: Optional[Mapping], now: datetime, env: Mapping[str, str], stale_hours: float,
                  expected: set[str]) -> list[Alarm]:
    out: list[Alarm] = []
    if (env.get(ENV_STATE_RESTORED) or "").strip().lower() == "false":
        out.append(Alarm("state_not_restored", "state_not_restored", "critical",
                         "persisted state was NOT restored: first_seen_at history restarted, freshness is unreliable",
                         _clip(env.get(ENV_STATE_DETAIL) or "the previous direct.db could not be restored; a fresh database is in use")))
    out.extend(state.protection_alarms(env))  # PRD #159: persistence switched off for a real profile
    if (env.get(ENV_SWEEP_OUTCOME) or "").strip().lower() in ("failure", "cancelled", "timed_out"):
        out.append(Alarm("sweep_failed", "sweep_failed", "critical",
                         "the scheduled sweep step failed or did not finish",
                         "see the workflow run log; the database holds the previous run's coverage only"))
    if latest is None:
        out.append(Alarm("stale_sweep", "stale_sweep", "critical", "no sweep has ever been recorded in this database"))
        return out
    started = state.parse_ts(latest.get("started_at"))
    if started is not None and state.hours_between(now, started) > stale_hours:
        age = state.hours_between(now, started)
        out.append(Alarm("stale_sweep", "stale_sweep", "critical",
                         f"no sweep for {age:.0f}h (limit {stale_hours:g}h): the scheduled sweep is failing or not running",
                         f"last sweep started {latest.get('started_at')}"))
    cov = latest.get("coverage") or {}
    for e in cov.get("errors", []):
        if e.get("kind") == "import":
            mod = e.get("module")
            out.append(Alarm(f"import_error:{mod}", "import_error", "critical",
                             f"collector/stage module failed to import: {mod}", _clip(e.get("error"))))
    flags = cov.get("flags", {}) or {}
    out.extend(compliance_alarms(flags.get("compliance")))
    if flags.get("candidate_is_example"):
        out.append(Alarm("candidate_is_example", "candidate_is_example", "warning",
                         "sweep ran with the placeholder candidate profile: scores and knockouts are not meaningful",
                         "provide backend/direct/candidate.local.json (see CONTRACT.md); never commit it"))
    for entry in flags.get("degraded", []) or []:
        component = str(entry).split(":", 1)[0].strip()
        if component in expected:
            continue
        out.append(Alarm(f"degraded:{component}", "degraded", "warning",
                         f"degraded component: {component}", _clip(entry)))
    return out


def compliance_alarms(block: Optional[Mapping]) -> list[Alarm]:
    """Alarms from ``flags.compliance`` of the latest run (PRD #160); level alarms, recomputed every run."""
    out: list[Alarm] = []
    block = block or {}
    for d in block.get("robots_drift") or []:
        host = d.get("host")
        names = ", ".join(d.get("companies") or [])
        out.append(Alarm(
            f"robots_drift:{host}", "robots_drift", "critical",
            f"robots.txt on {host} now disallows a collected path ({len(d.get('companies') or [])} target(s))",
            _clip(f"paths: {', '.join(d.get('paths') or [])}; targets: {names}. The polite client already refuses "
                  "these paths; re-review the host's terms, then disable the targets or accept the new robots.txt"),
            context={"host": host}))
    stale = block.get("tos_review_stale")
    if stale:
        out.append(Alarm("tos_review_stale", "tos_review_stale", "warning",
                         f"{stale.get('count')} target(s) have a ToS review older than "
                         f"{coverage_rules.TOS_STALE_AFTER_DAYS} days",
                         _clip(", ".join(stale.get("companies") or []))))
    vs = block.get("verification_stale")
    if vs:
        out.append(Alarm("verification_stale", "verification_stale", "info",
                         f"{vs.get('count')} target(s) not verified live in the last {coverage_rules.STALE_AFTER_DAYS} days",
                         f"oldest result {vs.get('oldest_checked_on')}; run 'python -m direct verify-targets --budget N'"))
    return out


def _previous_view(earlier: Sequence[Mapping], cur: Mapping) -> Optional[dict]:
    """Per-target baseline for ``cur``: each target's entry from the latest EARLIER run that has it.

    Fast sweeps omit the tier 2/3 targets, so comparing with the immediately previous run alone
    would lose the ok -> failure edge of a target the previous (fast) run never visited.
    """
    if not earlier:
        return None
    want = {t.get("company") for t in cur.get("targets", [])}
    found: dict[str, dict] = {}
    for run in reversed(earlier):                              # newest first
        for t in (run.get("coverage") or {}).get("targets", []):
            c = t.get("company")
            if c in want and c not in found:
                found[c] = t
        if len(found) == len(want):
            break
    return {"targets": list(found.values())}


def _read_rows(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    if not state.table_exists(conn, "scheduler_alarms"):
        return {}
    return {r["key"]: r for r in conn.execute("SELECT * FROM scheduler_alarms")}


def evaluate(conn: sqlite3.Connection, now: Any, *, env: Optional[Mapping[str, str]] = None,
             stale_hours: float = DEFAULT_STALE_HOURS,
             count_drop_expire_hours: float = DEFAULT_COUNT_DROP_EXPIRE_HOURS,
             empty_runs: int = DEFAULT_EMPTY_RUNS) -> tuple[dict[str, Alarm], Optional[int]]:
    """The alarms whose conditions hold now, keyed by alarm key; plus the latest run id.  Read-only."""
    env = os.environ if env is None else env
    now_dt = state.to_dt(now)
    runs = store.latest_runs(conn, HISTORY_WINDOW)            # newest first
    latest = runs[0] if runs else None
    rows = _read_rows(conn)
    active: dict[str, Alarm] = {}
    if latest is not None:
        cov = latest["coverage"] or {}
        asc = list(reversed(runs))
        latest_is_full = run_mode(latest) == "full"
        last_eval = int(store.get_kv(conn, state.KV_ALARMS_LAST_RUN, "0") or 0)
        candidates: dict[str, Alarm] = {}
        for i, run in enumerate(asc):
            if run["id"] <= last_eval:
                continue
            for c in diff_coverage(_previous_view(asc[:i], run["coverage"] or {}), run["coverage"] or {}):
                a = _from_diff(c)
                candidates[a.key] = a
        for row in rows.values():                              # sustain open alarms
            if row["resolved_at"] is None and row["key"] not in candidates and row["kind"] in (
                    "new_failure", "count_drop", "tenant_migrated", "token_404"):
                candidates[row["key"]] = _alarm_from_row(row)
        for key, a in candidates.items():
            row = rows.get(key)
            first = state.parse_ts(row["first_raised_at"]) if row is not None and row["resolved_at"] is None else None
            if still_holds(a, cov, first, now_dt, count_drop_expire_hours, latest_is_full=latest_is_full):
                active[key] = a
        for f in coverage_rules.suspicious_empty(runs, min_runs=empty_runs):   # level alarm from run history
            a = _from_rule(f)
            active[a.key] = a
        for row in rows.values():            # keep it open after the non-zero baseline left the history window
            if row["resolved_at"] is None and row["kind"] == "suspicious_empty" and row["key"] not in active:
                t = _target(cov, row["company"])
                if (t is None and not latest_is_full) or (t is not None and t.get("status") == "empty"):
                    active[row["key"]] = _alarm_from_row(row)
    else:                                                       # no run evidence: leave open diff alarms alone
        for row in rows.values():
            if row["resolved_at"] is None and row["kind"] in ("new_failure", "count_drop", "tenant_migrated", "token_404"):
                active[row["key"]] = _alarm_from_row(row)
    for a in global_alarms(latest, now_dt, env, stale_hours, expected_degraded(env)):
        active[a.key] = a
    return active, (latest["id"] if latest else None)


# --------------------------------------------------------------------------- #
# State machine
# --------------------------------------------------------------------------- #


def reconcile(conn: sqlite3.Connection, active: Mapping[str, Alarm], now: Any) -> None:
    """Open / refresh / resolve rows to match ``active`` (no delivery here)."""
    now_iso = state.iso(state.to_dt(now))
    rows = _read_rows(conn)
    for key, a in active.items():
        ctx = json.dumps(a.context, sort_keys=True)
        row = rows.get(key)
        if row is None:
            conn.execute(
                "INSERT INTO scheduler_alarms (key, kind, company, severity, title, detail, context, first_raised_at, last_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (key, a.kind, a.company, a.severity, a.title, a.detail, ctx, now_iso, now_iso))
        elif row["resolved_at"] is not None:                   # came back
            conn.execute(
                "UPDATE scheduler_alarms SET kind=?, company=?, severity=?, title=?, detail=?, context=?, first_raised_at=?, "
                "last_seen_at=?, last_notified_at=NULL, notify_count=0, resolved_at=NULL, resolved_notified_at=NULL WHERE key=?",
                (a.kind, a.company, a.severity, a.title, a.detail, ctx, now_iso, now_iso, key))
        else:
            conn.execute("UPDATE scheduler_alarms SET severity=?, title=?, detail=?, last_seen_at=? WHERE key=?",
                         (a.severity, a.title, a.detail, now_iso, key))
    for key, row in rows.items():
        if row["resolved_at"] is None and key not in active:
            silent = row["last_notified_at"] is None            # never announced => nothing to resolve out loud
            conn.execute("UPDATE scheduler_alarms SET resolved_at=?, resolved_notified_at=? WHERE key=?",
                         (now_iso, now_iso if silent else None, key))


@dataclass
class Notice:
    type: str            # new | reminder | resolved
    row: dict


def pending_notices(conn: sqlite3.Connection, now: Any, realert_hours: float) -> list[Notice]:
    now_dt = state.to_dt(now)
    notices: list[Notice] = []
    for r in _read_rows(conn).values():
        row = dict(r)
        if row["resolved_at"] is None:
            last = state.parse_ts(row["last_notified_at"])
            if last is None:
                notices.append(Notice("new", row))
            elif state.hours_between(now_dt, last) >= realert_hours:
                notices.append(Notice("reminder", row))
        elif row["resolved_notified_at"] is None:
            notices.append(Notice("resolved", row))
    notices.sort(key=lambda n: ({"new": 0, "reminder": 1, "resolved": 2}[n.type],
                                _SEVERITY_ORDER.get(n.row["severity"], 9), n.row["key"]))
    return notices


def mark_notified(conn: sqlite3.Connection, notices: Sequence[Notice], now: Any) -> None:
    now_iso = state.iso(state.to_dt(now))
    with store.transaction(conn):
        for n in notices:
            if n.type == "resolved":
                conn.execute("UPDATE scheduler_alarms SET resolved_notified_at=? WHERE key=?", (now_iso, n.row["key"]))
            else:
                conn.execute("UPDATE scheduler_alarms SET last_notified_at=?, notify_count=notify_count+1 WHERE key=?",
                             (now_iso, n.row["key"]))


def render_notices(notices: Sequence[Notice], now: Any, f: Fmt, realert_hours: float) -> str:
    if not notices:
        return ""
    now_dt = state.to_dt(now)
    stamp = state.iso(now_dt).replace("T", " ").replace("Z", " UTC")
    blocks = [f"{f.b('JobScout Direct coverage alarms')} {f.t(stamp)}"]
    titles = {"new": "NEW", "reminder": f"STILL UNRESOLVED (re-alert every {realert_hours:g}h)", "resolved": "RESOLVED"}
    for kind in ("new", "reminder", "resolved"):
        group = [n for n in notices if n.type == kind]
        if not group:
            continue
        lines = [f.b(f"{titles[kind]} ({len(group)})")]
        for n in group:
            r = n.row
            raised = state.parse_ts(r["first_raised_at"])
            open_h = f"{state.hours_between(now_dt, raised):.0f}h" if raised else "?"
            if kind == "resolved":
                resolved = state.parse_ts(r["resolved_at"])
                dur = f"{state.hours_between(resolved, raised):.0f}h" if raised and resolved else "?"
                lines.append(f"- {f.t(r['title'])} (resolved after {f.t(dur)})")
                continue
            tail = f" (open {open_h})" if kind == "reminder" else ""
            lines.append(f"- {f.t('[' + r['severity'] + '] ' + r['title'])}{f.t(tail)}")
            if r["detail"]:
                lines.append("  " + f.t(r["detail"]))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


@dataclass
class AlarmOutcome:
    active: dict
    notices: list
    sent: bool
    delivery: Optional[delivery.DeliveryResult]


def run_alarms(
    conn: sqlite3.Connection,
    now: Any = None,
    senders: Optional[Sequence[Sender]] = None,
    *,
    dry_run: bool = False,
    env: Optional[Mapping[str, str]] = None,
    realert_hours: float = DEFAULT_REALERT_HOURS,
    stale_hours: float = DEFAULT_STALE_HOURS,
    count_drop_expire_hours: float = DEFAULT_COUNT_DROP_EXPIRE_HOURS,
    empty_runs: int = DEFAULT_EMPTY_RUNS,
    retries: int = 3,
    backoff: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    out: Optional[TextIO] = None,
) -> AlarmOutcome:
    """Evaluate, reconcile state, deliver the due notices, then mark them notified.

    A dry run does the same inside a transaction that is rolled back, so the
    printed result is exactly what a real run would send and nothing persists.
    """
    out = out or sys.stdout
    now_dt = state.to_dt(now if now is not None else time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        state.ensure_tables(conn)
        active, latest_id = evaluate(conn, now_dt, env=env, stale_hours=stale_hours,
                                     count_drop_expire_hours=count_drop_expire_hours, empty_runs=empty_runs)
        reconcile(conn, active, now_dt)
        if latest_id is not None:
            store.set_kv(conn, state.KV_ALARMS_LAST_RUN, str(latest_id), state.iso(now_dt))
        notices = pending_notices(conn, now_dt, realert_hours)
        conn.execute("ROLLBACK" if dry_run else "COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    if not notices:
        return AlarmOutcome(active, [], False, None)
    texts = {fl: render_notices(notices, now_dt, delivery.formatter(fl), realert_hours) for fl in delivery.FORMATTERS}
    result = delivery.deliver(texts, senders, kind="alarms", conn=None if dry_run else conn, now=now_dt,
                              retries=retries, backoff=backoff, sleep=sleep, dry_run=dry_run, out=out)
    if result.ok and not dry_run:
        mark_notified(conn, notices, now_dt)
    return AlarmOutcome(active, notices, result.ok and not dry_run, result)
