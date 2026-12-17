"""Dedupe stage (order 5): never show a role the user already handled twice.

For every role seen this sweep it looks for

* ``DUP_APPLIED``  an already-handled record: a row of the local
  ``applied_index`` (the apply ``registry.json`` / the Notion applications
  snapshot, see ``direct/dedupe/README.md``), or a stored role with status
  ``applied`` / a human ``skipped``.
* ``DUP_SOURCE``   a *different URL for the same posting* that was seen earlier
  and is still open (Workday vs an aggregator, ``?gh_src=`` variants, a
  company-hosted ``gh_jid`` page vs the Greenhouse board ...).

A match sets ``status = skipped`` (so digests, which only list ``new`` roles,
never show it) and records a reason that names the matching record.  Nothing is
deleted and the verdict is untouched: knockouts / semantic scoring still run, so
the role keeps an honest verdict and ``first_seen_at`` never changes.  A role
that was hidden by this stage earlier but no longer has a match (the registry
row was removed, the earlier copy closed) is restored to ``new``.

Matching (``direct.dedupe``): same canonical URL, same stable ATS id, or - for
cross-source copies - the same normalized company + the SAME core title token
set + compatible locations.  Different teams, levels or cities at one employer
never merge.  Roles are compared against ``applied_index`` and against every
other open stored role.

Reason shape (list entry of ``roles.reasons``)::

    {"stage": "dedupe", "rule": "DUP_APPLIED" | "DUP_SOURCE", "detail": "...",
     "match_kind": "url|id|fuzzy|fuzzy_no_location",
     "matched": {"source": "registry|notion|db", "ref": "...", "url": "...",
                 "company": "...", "title": "...", "status": "..."},
     "private": true}      # DUP_APPLIED only: application history, exporters must drop it

Counted as ``cut_counts["dedupe.DUP_APPLIED" | "dedupe.DUP_SOURCE" |
"dedupe.restored"]``.  A configured but unreadable registry / snapshot is shown
as ``degraded: dedupe: ...`` in run coverage.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Optional

from direct.dedupe import index as applied_index
from direct.dedupe.loaders import AppliedEntry, load_file
from direct.dedupe.match import KeyIndex, Keys, make_keys
from direct.models import PipelineRole
from direct.stages.base import Stage, StageContext, register_stage

log = logging.getLogger(__name__)

STAGE = "dedupe"
RULE_APPLIED = "DUP_APPLIED"
RULE_SOURCE = "DUP_SOURCE"

_HANDLED_DB_STATUSES = ("applied",)


@dataclass
class DbRecord:
    """A stored role as a match candidate."""

    url: str
    company: str
    title: str
    status: str
    first_seen_at: str
    closed_at: Optional[str]
    skipped_by_dedupe: bool

    @property
    def sort_key(self) -> tuple:
        return (self.first_seen_at or "", self.url)

    @property
    def handled(self) -> bool:
        """The user dealt with it: applied, or skipped by a person (not by this stage)."""
        return self.status in _HANDLED_DB_STATUSES or (self.status == "skipped" and not self.skipped_by_dedupe)

    @property
    def open(self) -> bool:
        return self.closed_at is None and self.status != "closed"


def _dedupe_reason(reasons: Any) -> Optional[dict]:
    if isinstance(reasons, str):
        try:
            reasons = json.loads(reasons)
        except ValueError:
            return None
    if not isinstance(reasons, list):
        return None
    for r in reasons:
        if isinstance(r, dict) and r.get("stage") == STAGE and r.get("rule") in (RULE_APPLIED, RULE_SOURCE):
            return r
    return None


def _matched(source: str, ref: str, url: str, company: str, title: str, status: str = "") -> dict:
    return {"source": source, "ref": ref, "url": url, "company": company, "title": title, "status": status}


@register_stage
class DedupeStage(Stage):
    name = STAGE
    order = 5

    # ------------------------------------------------------------------ apply
    def apply(self, ctx: StageContext, roles: list[PipelineRole]) -> list[PipelineRole]:
        if not roles:
            return roles
        applied_ix = self._applied_index(ctx)
        db_ix, records = self._db_index(ctx)
        for pr in roles:
            if (pr.prior or {}).get("status") == "applied":
                continue  # already an applied role of this system; nothing to hide
            keys = make_keys(pr.url, pr.company, pr.title, pr.location, pr.role.ats, pr.role.external_id)
            decision = self._decide(pr, keys, applied_ix, db_ix, records)
            if decision is not None:
                rule, hit_kind, matched, detail = decision
                self._mark(ctx, pr, rule, hit_kind, matched, detail)
            else:
                self._restore_if_ours(ctx, pr)
        return roles

    # ---------------------------------------------------------------- helpers
    def _applied_index(self, ctx: StageContext) -> KeyIndex:
        conn = ctx.conn
        self._refresh_from_config(ctx)
        ix = KeyIndex()
        for entry in applied_index.load_entries(conn):
            ix.add(make_keys(entry.url, entry.company, entry.title, entry.location, "", entry.external_id or None),
                   entry, bare_id=entry.external_id)
        return ix

    def _refresh_from_config(self, ctx: StageContext) -> None:
        """Re-import ``registry_path`` / ``notion_snapshot_path`` when the file
        changed since the last import (cheap stat check).  A configured file
        that cannot be read is a visible degradation, never an error."""
        cand = ctx.candidate
        for source, attr in (("registry", "registry_path"), ("notion", "notion_snapshot_path")):
            path = getattr(cand, attr, None)
            if not path:
                continue
            fp = applied_index.file_fingerprint(path)
            if fp is None:
                ctx.degrade(STAGE, f"{source} file configured but not readable")
                continue
            if fp == applied_index.stored_fingerprint(ctx.conn, source):
                continue
            result = load_file(path, source)
            if not result.ok or (result.rows and not result.entries):
                ctx.degrade(STAGE, f"{source} file could not be parsed ({result.error or 'no usable rows'})")
                continue
            applied_index.replace_source(ctx.conn, source, result.entries, ctx.now)
            applied_index.store_fingerprint(ctx.conn, source, fp, ctx.now)
            ctx.run_flags[f"dedupe_{source}_rows"] = len(result.entries)

    def _db_index(self, ctx: StageContext) -> tuple[KeyIndex, dict]:
        ix = KeyIndex()
        records: dict[str, DbRecord] = {}
        rows = ctx.conn.execute(
            "SELECT url, company, title, location, ats, external_id, status, first_seen_at, closed_at, reasons "
            "FROM roles"
        ).fetchall()
        for r in rows:
            rec = DbRecord(
                url=r["url"], company=r["company"], title=r["title"], status=r["status"],
                first_seen_at=r["first_seen_at"], closed_at=r["closed_at"],
                skipped_by_dedupe=r["status"] == "skipped" and _dedupe_reason(r["reasons"]) is not None,
            )
            records[rec.url] = rec
            ix.add(make_keys(r["url"], r["company"], r["title"], r["location"] or "", r["ats"] or "",
                             r["external_id"]), rec)
        return ix, records

    def _decide(self, pr: PipelineRole, keys: Keys, applied_ix: KeyIndex, db_ix: KeyIndex,
                records: dict) -> Optional[tuple]:
        # 1. a handled record in the registry / Notion snapshot
        hits = applied_ix.find(keys)
        if hits:
            hit = hits[0]
            e: AppliedEntry = hit.record
            detail = f"already handled: matches {e.source} {e.ref} by {hit.kind}"
            return (RULE_APPLIED, hit.kind, _matched(e.source, e.ref, e.url, e.company, e.title, e.status), detail)
        # 2. another stored role
        me = records.get(pr.url)
        db_hits = [h for h in db_ix.find(keys, exclude=me)]
        handled = [h for h in db_hits if h.record.handled]
        if handled:
            hit = handled[0]
            rec: DbRecord = hit.record
            detail = f"already handled: matches stored role ({rec.status}) by {hit.kind}"
            return (RULE_APPLIED, hit.kind, _matched("db", "role", rec.url, rec.company, rec.title, rec.status), detail)
        mine = me.first_seen_at if me is not None else (pr.prior or {}).get("first_seen_at") or ""
        earlier = [
            h for h in db_hits
            if h.record.open and not h.record.skipped_by_dedupe and h.record.sort_key < (mine, pr.url)
        ]
        if earlier:
            hit = min(earlier, key=lambda h: h.record.sort_key)
            rec = hit.record
            detail = f"same posting already seen at another URL ({hit.kind}); earliest copy is shown instead"
            return (RULE_SOURCE, hit.kind, _matched("db", "role", rec.url, rec.company, rec.title, rec.status), detail)
        return None

    def _mark(self, ctx: StageContext, pr: PipelineRole, rule: str, kind: str, matched: dict, detail: str) -> None:
        extra: dict[str, Any] = {"match_kind": kind, "matched": matched}
        if rule == RULE_APPLIED:
            extra["private"] = True
        pr.add_reason(STAGE, rule, detail, **extra)
        pr.status = "skipped"
        pr.flags["dedupe"] = rule
        ctx.cut(STAGE, rule)

    def _restore_if_ours(self, ctx: StageContext, pr: PipelineRole) -> None:
        """Undo an earlier hide that no longer has a reason (never a human skip)."""
        prior = pr.prior or {}
        if prior.get("status") == "skipped" and _dedupe_reason(prior.get("reasons")) is not None:
            pr.status = "new"
            ctx.cut(STAGE, "restored")
