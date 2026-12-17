"""Coverage rules for PRD #160: partial listings, suspicious emptiness, verification
results, compliance drift and the ToS review clock.

Everything here is pure (no network, no database writes, no clock of its own):
callers inject ``now`` / ``today`` so tests are deterministic.  The pipeline and the
scheduler call into this module through one-line hooks; the verification command
(``commands/verify_targets.py``) and the collectors never import the scheduler.

Rule index
----------
* ``refine_status``      an ``error`` that still returned roles is ``partial``
* ``suspicious_empty``   N consecutive ``empty`` runs after a non-zero count -> alarm
* verification file      ``targets/verified.json`` (see the section further down)
* compliance             robots.txt hash drift and the 180-day ToS review clock
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional, Sequence

from direct.models import COVERAGE_OK_STATUSES, CoverageEntry

# --------------------------------------------------------------------------- #
# Slice 1: partial status
# --------------------------------------------------------------------------- #


def refine_status(entry: CoverageEntry, roles_found: int) -> CoverageEntry:
    """Reclassify a truncated listing as ``partial`` (in place).

    The ATS collectors report a pagination / role cap hit or a mid-way failure as
    coverage ``error`` while still returning the roles they did read (a collector
    never returns ``ok`` for an incomplete window).  Such an entry is not a failed
    fetch: roles were read, the list is just incomplete.  ``partial`` says so, and
    because only ``ok`` closes roles (``store.reconcile_closed``) a partial listing
    can never close anything.  Statuses with their own meaning (``rate_limited``,
    ``blocked``, ``tenant_migrated`` ...) are left alone, and an ``error`` that
    returned no roles stays ``error``.
    """
    if entry.status == "error" and roles_found > 0:
        entry.status = "partial"
    return entry


# --------------------------------------------------------------------------- #
# Slice 1: the empty-board rule
# --------------------------------------------------------------------------- #

DEFAULT_EMPTY_RUNS = 3
_INFORMATIVE = ("ok", "empty", "partial")


def _target_entry(run: Mapping, company: str) -> Optional[Mapping]:
    for t in (run.get("coverage") or {}).get("targets", []):
        if t.get("company") == company:
            return t
    return None


def suspicious_empty(runs: Sequence[Mapping], *, min_runs: int = DEFAULT_EMPTY_RUNS) -> list[dict]:
    """Targets that returned ``empty`` for ``min_runs`` consecutive observations
    after having a non-zero count.

    ``runs`` is newest first (``store.latest_runs``).  Per target the runs are
    walked newest to oldest:

    * runs that did not visit the target (fast sweeps) and runs whose status says
      nothing about the board's contents (``error``, ``rate_limited`` ...) are
      skipped, they neither extend nor break the streak;
    * ``empty`` extends the streak;
    * the first ``ok`` / ``partial`` entry ends it; the streak counts only when
      that entry had roles (``count > 0``).  With no such entry in the window
      the ``previous_count`` the oldest empty entry recorded is the baseline.

    A board that never had roles is legitimately empty and never alarms.  The rule
    only raises an alarm: roles stay open until a human decides (``empty`` never
    closes roles in the pipeline).  Returns plain dicts (kind
    ``suspicious_empty``) sorted by company; the scheduler turns them into alarms.
    """
    if min_runs < 1:
        raise ValueError("min_runs must be >= 1")
    latest = runs[0] if runs else None
    if latest is None:
        return []
    out: list[dict] = []
    for t in (latest.get("coverage") or {}).get("targets", []):
        company = t.get("company")
        if t.get("status") != "empty" or not isinstance(company, str):
            continue
        streak = 0
        baseline: Optional[int] = None
        oldest_empty: Optional[Mapping] = None
        for run in runs:
            e = _target_entry(run, company)
            if e is None or e.get("status") not in _INFORMATIVE:
                continue
            if e["status"] == "empty":
                streak += 1
                oldest_empty = e
                continue
            baseline = int(e.get("count") or 0)
            break
        if baseline is None and oldest_empty is not None:
            prev = oldest_empty.get("previous_count")
            baseline = int(prev) if isinstance(prev, int) and not isinstance(prev, bool) else None
        if streak >= min_runs and baseline and baseline > 0:
            out.append({
                "kind": "suspicious_empty", "company": company, "ats": t.get("ats"),
                "empty_runs": streak, "last_nonzero_count": baseline,
            })
    return sorted(out, key=lambda f: f["company"])
