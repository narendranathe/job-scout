"""Sweep orchestration: collectors -> store -> stages -> coverage -> run record.

``run_sweep`` is deliberately dependency-injected (targets, collectors,
stages, client, candidate, clock value) so tests run it fully offline.

Private companies (core/private.py) are asked nothing here: what a sweep stores
is published by the exporters.
"""

from __future__ import annotations

import copy
import logging
import sqlite3
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional, Sequence

from core import private
from direct import COVERAGE_SCHEMA_VERSION, coverage_rules, store
from direct.collectors.base import (
    FALLBACK_STATUSES,
    CollectContext,
    CollectResult,
    Collector,
)
from direct.http import BudgetExceeded
from direct.models import (
    COVERAGE_NEUTRAL_STATUSES,
    COVERAGE_OK_STATUSES,
    COVERAGE_STATUSES,
    CoverageEntry,
    NormalizedRole,
    PipelineRole,
    Target,
    iso_utc,
)
from direct.stages.base import Stage, StageContext

log = logging.getLogger(__name__)

#: Fast mode only sweeps these tiers.
FAST_MODE_TIERS = (0, 1)


class SweepResult:
    def __init__(self, run_id: int, coverage: dict, pass_count: int, cut_counts: dict, roles: list[PipelineRole]):
        self.run_id = run_id
        self.coverage = coverage
        self.pass_count = pass_count
        self.cut_counts = cut_counts
        self.roles = roles

    @property
    def errors(self) -> list:
        return self.coverage.get("errors", [])


def _as_dt(now: Any) -> datetime:
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    iso = iso_utc(now)
    if iso is None:
        raise ValueError(f"cannot interpret now={now!r}")
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _group_collectors(collectors: Any) -> dict[str, list[Collector]]:
    if isinstance(collectors, Mapping):
        return {k: list(v) if isinstance(v, (list, tuple)) else [v] for k, v in collectors.items()}
    grouped: dict[str, list[Collector]] = {}
    for c in collectors or []:
        grouped.setdefault(c.ats, []).append(c)
    for bucket in grouped.values():
        bucket.sort(key=lambda c: (c.order, type(c).__name__))
    return grouped


def _previous_counts(conn) -> tuple[Optional[dict], dict[str, int]]:
    runs = store.latest_runs(conn, 1)
    if not runs:
        return None, {}
    cov = runs[0]["coverage"] or {}
    return cov, {t["company"]: t.get("count", 0) for t in cov.get("targets", [])}


def _blank_entry(target: Target, status: str, detail: str) -> CoverageEntry:
    return CoverageEntry(company=target.company, ats=target.ats, status=status, detail=detail)


def _collect_one(
    target: Target,
    chain: Sequence[Collector],
    client: Any,
    ctx: CollectContext,
    errors: list,
) -> CollectResult:
    """Run the collector chain for one target with full isolation."""
    notes: list[str] = []
    result: Optional[CollectResult] = None
    for collector in chain:
        name = type(collector).__name__
        try:
            result = collector.collect(target, client, ctx)
            if not isinstance(result, CollectResult):
                raise TypeError(f"{name}.collect returned {type(result).__name__}, expected CollectResult")
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - per-target isolation
            log.exception("collector %s crashed on %s", name, target.company)
            errors.append({"kind": "collector", "company": target.company, "collector": name,
                           "error": type(exc).__name__, "detail": str(exc)[:300]})
            result = CollectResult([], _blank_entry(target, "error", f"{name} raised {type(exc).__name__}"))
        status = result.coverage.status
        if status not in COVERAGE_STATUSES:
            errors.append({"kind": "coverage_status", "company": target.company, "collector": name,
                           "error": "InvalidStatus", "detail": f"{status!r}"})
            result.coverage.status = "error"
            result.coverage.detail = f"{name} returned invalid status {status!r}"
            status = "error"
        if status not in FALLBACK_STATUSES:
            break
        notes.append(f"{name}:{status}")
    assert result is not None
    if notes and len(chain) > 1:
        suffix = "fallbacks tried: " + ", ".join(notes)
        result.coverage.detail = f"{result.coverage.detail}; {suffix}" if result.coverage.detail else suffix
    return result


def run_sweep(
    conn,
    targets: Iterable[Target],
    collectors: Any,
    stages: Sequence[Stage],
    client: Any,
    candidate: Any,
    now: Any,
    mode: str = "full",
    *,
    run_flags: Optional[dict] = None,
    import_errors: Optional[Mapping[str, str]] = None,
    progress: Optional[Any] = None,
) -> SweepResult:
    """Execute one sweep and persist everything.  See CONTRACT.md.

    ``BudgetExceeded`` from the client aborts the sweep (propagates); every
    other failure is isolated per target / per stage and reported in coverage.
    ``progress(stage, done, total)`` (optional, counts only) hears about collection
    and, through ``StageContext.tick``, about the slow stages; None keeps it silent.
    """
    if mode not in ("full", "fast"):
        raise ValueError("mode must be 'full' or 'fast'")
    now_dt = _as_dt(now)
    started_at = iso_utc(now_dt)
    wall_start = time.monotonic()
    targets = list(targets)
    by_ats = _group_collectors(collectors)
    prev_cov, prev_counts = _previous_counts(conn)

    errors: list[dict] = [
        {"kind": "import", "module": mod, "error": msg} for mod, msg in sorted((import_errors or {}).items())
    ]
    cut_counts: Counter = Counter()
    entries: list[CoverageEntry] = []
    seen: list[PipelineRole] = []
    seen_urls_global: set[str] = set()

    todo = [t for t in targets if mode != "fast" or t.tier in FAST_MODE_TIERS]
    if progress:
        progress("collect", 0, len(todo))
    for n, target in enumerate(todo, 1):
        entry, roles = _sweep_target(
            conn, target, by_ats.get(target.ats, []), client, now_dt, mode, prev_counts, errors, cut_counts,
            candidate,
        )
        entries.append(entry)
        for pr in roles:
            if pr.url in seen_urls_global:
                cut_counts["collect.duplicate_url"] += 1
                continue
            seen_urls_global.add(pr.url)
            seen.append(pr)
        if progress:
            progress("collect", n, len(todo))

    # ----------------------------------------------------------- stages ---
    ctx = StageContext(
        conn=conn, candidate=candidate, client=client, now=now_dt,
        run_flags=dict(run_flags or {}), cut_counts=cut_counts, targets=targets, mode=mode, progress=progress,
    )
    snapshots = {pr.url: _snapshot(pr) for pr in seen}
    stages_run: list[str] = []
    current = list(seen)
    for index, stage in enumerate(sorted(stages, key=lambda s: (s.order, s.name))):
        savepoint: Optional[str] = None
        before: Optional[dict] = None
        try:
            if not stage.should_run(ctx):
                continue
            # every stage is atomic: its database writes and its in-memory changes
            # are undone together if it crashes (see CONTRACT.md, "Atomic stages")
            savepoint = _open_savepoint(conn, index)
            before = _stage_state(ctx, current)
            out = stage.apply(ctx, current)
            _release_savepoint(conn, savepoint)
        except BudgetExceeded:
            _rollback_savepoint(conn, savepoint)
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("stage %s crashed", stage.name)
            rolled_back = _rollback_savepoint(conn, savepoint)
            if before is not None:
                _restore_stage_state(ctx, current, before)
            errors.append({"kind": "stage", "stage": stage.name, "error": type(exc).__name__,
                           "detail": str(exc)[:300], "rolled_back": rolled_back})
            ctx.degrade(stage.name, f"crashed with {type(exc).__name__}"
                        + ("; changes rolled back" if rolled_back else ""))
            stages_run.append(stage.name)
            continue
        stages_run.append(stage.name)
        if out is not None and {r.url for r in out} != {r.url for r in current}:
            errors.append({"kind": "stage", "stage": stage.name, "error": "ContractViolation",
                           "detail": "stage returned a different set of roles; result ignored"})
            continue
        # keep mutations made in place; adopt the returned objects if it rebuilt them
        if out is not None:
            current = list(out)

    # ---------------------------------------------------------- persist ---
    pass_count = 0
    verdict_counts: Counter = Counter()
    new_pass = 0
    for pr in current:
        if pr.verdict == "KNOCKOUT" and not pr.reasons:
            cut_counts["pipeline.knockout_without_reason"] += 1
            pr.add_reason("pipeline", "knockout_without_reason", "stage set KNOCKOUT without a reason")
        pr.role.refresh_hash()
        verdict_counts[pr.verdict] += 1
        if pr.verdict == "PASS":
            pass_count += 1
            if pr.is_new:
                new_pass += 1
        try:
            _persist(conn, pr, snapshots.get(pr.url), now_dt)
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - one unstorable role must not lose the run record
            log.exception("persisting stage results failed")
            cut_counts["pipeline.persist_failed"] += 1
            errors.append({"kind": "persist", "company": pr.role.company, "error": type(exc).__name__,
                           "detail": f"{str(exc)[:200]} (role {str(pr.url)[:200]})"})

    # --------------------------------------------------------- coverage ---
    status_counts = Counter(e.status for e in entries)
    coverage = {
        "schema_version": COVERAGE_SCHEMA_VERSION,
        "started_at": started_at,
        "mode": mode,
        "targets": [e.to_dict() for e in entries],
        "flags": {
            "candidate_is_example": bool(getattr(candidate, "is_example", False)),
            "degraded": list(ctx.degraded),
            "run": _exportable_run_flags(ctx.run_flags),
            **coverage_rules.compliance_flags(targets, now_dt),  # robots drift / ToS review clock
        },
        "request_counts": dict(client.request_counts) if hasattr(client, "request_counts") else {},
        "stages_run": stages_run,
        "errors": errors,
        "summary": {
            "targets": len(entries),
            "status_counts": dict(status_counts),
            "roles_seen": len(current),
            "new_roles": sum(1 for pr in current if pr.is_new),
            "new_pass": new_pass,
            "verdict_counts": dict(verdict_counts),
            "duration_ms": int((time.monotonic() - wall_start) * 1000),
        },
    }
    cut_dict = dict(sorted(cut_counts.items()))
    run_id = store.record_run(
        conn, started_at, coverage, pass_count, cut_dict, finished_at=now_dt, mode=mode
    )
    return SweepResult(run_id, coverage, pass_count, cut_dict, current)


# --------------------------------------------------------------------------- #
# Atomic stages: a savepoint per stage plus an in-memory snapshot
# --------------------------------------------------------------------------- #


def _open_savepoint(conn, index: int) -> str:
    name = f"direct_stage_{index}"
    conn.execute(f"SAVEPOINT {name}")
    return name


def _release_savepoint(conn, name: Optional[str]) -> None:
    if name is not None:
        conn.execute(f"RELEASE {name}")


def _rollback_savepoint(conn, name: Optional[str]) -> bool:
    """Undo everything since the savepoint.  False when there was none or it is
    gone (a stage that committed or rolled back on its own cannot be undone)."""
    if name is None:
        return False
    try:
        conn.execute(f"ROLLBACK TO {name}")
        conn.execute(f"RELEASE {name}")
    except sqlite3.Error:
        log.warning("could not roll back savepoint %s", name)
        return False
    return True


def _stage_state(ctx: StageContext, roles: Sequence[PipelineRole]) -> dict:
    """What a stage may mutate in memory, copied so a crash can restore it."""
    per_role = {}
    for pr in roles:
        role_state = dict(vars(pr.role))
        role_state["extra"] = copy.deepcopy(role_state.get("extra"))
        per_role[id(pr)] = (
            pr.verdict, pr.score, [dict(r) if isinstance(r, dict) else r for r in pr.reasons], pr.status,
            pr.embedding, pr.embedding_model, dict(pr.flags), pr.is_new, pr.content_changed, role_state,
        )
    return {
        "roles": per_role,
        "cuts": Counter(ctx.cut_counts),
        "run_flags": dict(ctx.run_flags),
        "degraded": list(ctx.degraded),
    }


def _restore_stage_state(ctx: StageContext, roles: Sequence[PipelineRole], saved: dict) -> None:
    for pr in roles:
        state = saved["roles"].get(id(pr))
        if state is None:
            continue
        (pr.verdict, pr.score, pr.reasons, pr.status, pr.embedding, pr.embedding_model, pr.flags,
         pr.is_new, pr.content_changed, role_state) = state
        vars(pr.role).clear()
        vars(pr.role).update(role_state)
    ctx.cut_counts.clear()
    ctx.cut_counts.update(saved["cuts"])
    ctx.run_flags.clear()
    ctx.run_flags.update(saved["run_flags"])
    ctx.degraded[:] = saved["degraded"]


def _exportable_run_flags(run_flags: Mapping) -> dict:
    """The scalar run flags stages set (rerank=skipped, semantic_mode=lane_only, ...).

    Injected services (embedder, clients, clocks) are not JSON scalars and are left out.
    """
    out: dict = {}
    for key, value in sorted(run_flags.items()):
        if isinstance(value, (bool, int, float)) or value is None:
            out[str(key)] = value
        elif isinstance(value, str):
            out[str(key)] = value[:120]
    return out


def _snapshot(pr: PipelineRole) -> tuple:
    r = pr.role
    return (r.description, r.comp_min, r.comp_max)


def _persist(conn, pr: PipelineRole, snap: Optional[tuple], now_dt: datetime) -> None:
    explicit: dict[str, Any] = {}
    if pr.verdict != "UNSCORED":
        explicit.update(verdict=pr.verdict, score=pr.score, reasons=pr.reasons)
    elif pr.reasons:
        # still UNSCORED: verdict and score stay as stored, but what the stages said is kept
        explicit["reasons"] = _unscored_reasons(pr)
    if pr.status:
        explicit["status"] = pr.status
    if pr.embedding is not None:
        explicit.update(embedding=pr.embedding, embedding_model=pr.embedding_model)
    changed = snap is not None and snap != _snapshot(pr)
    if explicit or changed:  # raw collector data was already upserted at collection time
        store.upsert_role(conn, pr.role, now_dt, **explicit)


def _unscored_reasons(pr: PipelineRole) -> list:
    """Reasons to store for a role that stays UNSCORED.

    When an earlier run stored a real verdict, its reasons explain that verdict,
    so the new ones are appended (exact duplicates skipped, so repeated runs do
    not grow the list).  Otherwise the new reasons replace the stored ones.
    """
    prior = pr.prior or {}
    kept = list(prior.get("reasons") or []) if prior.get("verdict") not in (None, "UNSCORED") else []
    for reason in pr.reasons:
        if reason not in kept:
            kept.append(reason)
    return kept


def _role_problem(role: Any) -> Optional[str]:
    """Why ``role`` cannot be stored (None when it is fine).  Never echoes values."""
    if not isinstance(role, NormalizedRole):
        return f"collector returned {type(role).__name__}, expected NormalizedRole"
    if not isinstance(role.url, str) or not role.url.strip():
        return "missing url (url must be a non-empty string)"
    if not isinstance(role.title, str) or not role.title.strip():
        return f"missing title for {role.url[:200]} (title must be a non-empty string)"
    if role.company is not None and not isinstance(role.company, str):
        return f"company is {type(role.company).__name__}, expected str"
    return None


def _sweep_target(
    conn, target: Target, chain: Sequence[Collector], client, now_dt: datetime, mode: str,
    prev_counts: dict, errors: list, cut_counts: Counter, candidate: Any = None,
) -> tuple[CoverageEntry, list[PipelineRole]]:
    started = time.monotonic()
    requests_before = client.total_requests if hasattr(client, "total_requests") else 0
    previous = prev_counts.get(target.company)

    if not target.enabled or target.restricted:
        why = "disabled in targets" if not target.enabled else f"tos={target.access.get('tos')}"
        note = target.access.get("note")
        entry = _blank_entry(target, "restricted", f"{why}; no request made" + (f" ({note})" if note else ""))
        entry.previous_count = previous
        return entry, []
    # A "portal_unsupported" target sends nothing and only says where to look.
    if private.is_private(target.company) and target.ats != "portal_unsupported":
        entry = _blank_entry(target, "restricted",
                             "private company, read for the owner only; no request made")
        entry.previous_count = previous
        return entry, []
    if not chain:
        entry = _blank_entry(target, "unsupported", f"no collector registered for ats {target.ats!r}")
        entry.previous_count = previous
        return entry, []

    ctx = CollectContext(now=now_dt, mode=mode, previous_count=previous, candidate=candidate)
    result = _collect_one(target, chain, client, ctx, errors)
    entry = result.coverage
    entry.company = entry.company or target.company
    entry.ats = entry.ats or target.ats
    entry.previous_count = previous
    entry.duration_ms = int((time.monotonic() - started) * 1000)
    entry.requests = (client.total_requests - requests_before) if hasattr(client, "total_requests") else 0

    roles: dict[str, NormalizedRole] = {}
    rewritten = invalid = 0
    raw_roles = result.roles
    if isinstance(raw_roles, (str, bytes, dict)) or not hasattr(raw_roles, "__iter__"):
        errors.append({"kind": "collector", "company": target.company, "error": "InvalidResult",
                       "detail": f"CollectResult.roles is {type(raw_roles).__name__}, expected a list"})
        raw_roles = []
    for role in raw_roles:
        problem = _role_problem(role)
        if problem:
            errors.append({"kind": "role", "company": target.company, "error": "InvalidRole",
                           "detail": f"dropped an invalid role: {problem}"})
            cut_counts["collect.invalid_role"] += 1
            invalid += 1
            continue
        if role.url in roles:
            cut_counts["collect.duplicate_url"] += 1
        if not role.company:
            role.company = target.company
        elif role.company != target.company:
            # reconcile_closed / previous_count are keyed by target.company
            role.company = target.company
            rewritten += 1
        if not role.ats:
            role.ats = target.ats
        roles[role.url] = role
    if rewritten:
        cut_counts["collect.company_rewritten"] += rewritten
        errors.append({"kind": "role", "company": target.company, "error": "CompanyMismatch",
                       "detail": f"{rewritten} role(s) carried a company different from the target; "
                                 "rewritten to target.company"})
    entry.count = len(roles)
    coverage_rules.refine_status(entry, len(roles))  # a truncated listing is `partial`, never closes roles
    if entry.status == "ok" and not roles:
        if invalid:
            entry.status = "error"
            entry.detail = f"{entry.detail}; all {invalid} role(s) were invalid" if entry.detail else (
                f"all {invalid} role(s) were invalid")
        else:
            entry.status = "empty"

    pipeline_roles: list[PipelineRole] = []
    try:
        with store.transaction(conn):
            for url, role in roles.items():
                prior = store.get_role(conn, url)
                if prior is not None:
                    # hydrate fields list endpoints omit from what detail_fetch stored earlier
                    if not role.description and prior.get("description"):
                        role.description = prior["description"]
                    if role.comp_min is None and prior.get("comp_min") is not None:
                        role.comp_min = prior["comp_min"]
                    if role.comp_max is None and prior.get("comp_max") is not None:
                        role.comp_max = prior["comp_max"]
                    if (role.comp_min is not None or role.comp_max is not None) and prior.get("comp_currency") \
                            and not role.extra.get("comp_currency") \
                            and (role.comp_min, role.comp_max) == (prior.get("comp_min"), prior.get("comp_max")):
                        # the figures are the stored ones, so the stored currency still applies
                        role.extra["comp_currency"] = prior["comp_currency"]
                    role.refresh_hash()
                store.upsert_role(conn, role, now_dt)
                pipeline_roles.append(
                    PipelineRole(
                        role=role,
                        is_new=prior is None,
                        prior=prior,
                        content_changed=prior is not None and prior.get("content_hash") != role.content_hash,
                    )
                )
            closed = store.reconcile_closed(conn, target.company, roles.keys(), entry.status == "ok" and not invalid, now_dt)
    except BudgetExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 - a bad role must not abort the other targets
        # the transaction rolled back: nothing from this target was stored
        log.exception("persisting roles of %s failed", target.company)
        errors.append({"kind": "persist", "company": target.company, "error": type(exc).__name__,
                       "detail": str(exc)[:300]})
        entry.status = "error"
        entry.count = 0
        note = f"persisting roles failed: {type(exc).__name__}"
        entry.detail = f"{entry.detail}; {note}" if entry.detail else note
        return entry, []
    if closed:
        cut_counts["pipeline.closed"] += len(closed)
    return entry, pipeline_roles


# --------------------------------------------------------------------------- #
# Alarm candidates
# --------------------------------------------------------------------------- #

_FAILURE_STATUSES = COVERAGE_STATUSES - COVERAGE_OK_STATUSES - COVERAGE_NEUTRAL_STATUSES


def diff_coverage(prev: Optional[Mapping], cur: Mapping, *, min_previous: int = 1) -> list[dict]:
    """Structured alarm candidates from two coverage documents.

    ``prev`` may be None (first run).  Kinds:

    * ``new_failure``      was ok/empty last run, now a failure status
    * ``count_drop``       ok/empty both times and count fell by more than 50%
    * ``tenant_migrated``  current status is tenant_migrated
    * ``token_404``        current status is not_found (dead slug / board token)
    """
    prev_by = {t["company"]: t for t in (prev or {}).get("targets", [])}
    alarms: list[dict] = []
    for t in cur.get("targets", []):
        company, status = t["company"], t["status"]
        p = prev_by.get(company)
        base = {
            "company": company,
            "ats": t.get("ats"),
            "status": status,
            "previous_status": p.get("status") if p else None,
            "count": t.get("count", 0),
            "previous_count": p.get("count") if p else None,
            "detail": t.get("detail", ""),
        }
        if status == "tenant_migrated":
            alarms.append({**base, "kind": "tenant_migrated"})
        if status == "not_found":
            alarms.append({**base, "kind": "token_404"})
        if p and p.get("status") in COVERAGE_OK_STATUSES and status in _FAILURE_STATUSES and status not in (
            "tenant_migrated", "not_found"
        ):
            alarms.append({**base, "kind": "new_failure"})
        if (
            p
            and p.get("status") in COVERAGE_OK_STATUSES
            and status in COVERAGE_OK_STATUSES
            and (p.get("count") or 0) >= min_previous
            and (t.get("count") or 0) < 0.5 * (p.get("count") or 0)
        ):
            alarms.append({**base, "kind": "count_drop"})
    return sorted(alarms, key=lambda a: (a["kind"], a["company"]))
