"""The new-PASS digest (4x/day) and the daily heartbeat.

``build_digest`` is read-only: it selects roles with ``verdict = PASS`` (and, in a
shorter section, ``MAYBE``) whose ``status`` is still ``new`` and renders them.
``run_digest`` delivers it and ONLY THEN flips those roles from ``new`` to
``digested``, in one transaction (``AND status = 'new'`` so a role that an agent
claimed in the meantime is left alone).  Consequences:

* idempotent: running it twice sends nothing the second time;
* at-least-once: if delivery fails the roles stay ``new`` and go out next time;
  with several channels a digest counts as delivered when ONE channel received
  every message (the failure of the others is recorded in ``scheduler_deliveries``);
* never empty: no new roles means no message, except ONE heartbeat line per UTC
  day (also counted as sent when a full digest went out that day);
* freshness is ``first_seen_at`` (the moment WE first saw the role), never the
  aggregator ``posted_at``;
* placeholder profile: when the latest sweep ran with ``candidate_is_example`` (CI has no
  gitignored candidate.local.json) no role is listed or marked; only the heartbeat (with
  the withheld counts) is sent, unless ``DIRECT_ALLOW_EXAMPLE_DIGEST=1`` is set;
* cold start: when the DB holds a single run every role is "new" only because
  the history is empty (first ever run, or state was lost), so freshness is
  meaningless.  By default the roles are baselined (marked digested) with a
  one-line notice instead of flooding the channel; ``send_initial=True`` sends them.

Caps: at most ``pass_cap`` PASS roles are listed per digest (best score first);
the rest stay ``new`` for the next digest.  ``maybe_cap`` MAYBE roles are listed;
the overflow is counted in the text and marked digested (MAYBE is best effort).
"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Mapping, Optional, Sequence, TextIO

from direct import store
from direct.scheduler import delivery, state
from direct.scoring import provenance
from direct.scheduler.delivery import Fmt, Sender

DEFAULT_PASS_CAP = 40
DEFAULT_MAYBE_CAP = 10
TOP_REASONS = 3


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #


@dataclass
class Digest:
    """Structured digest; ``render(flavor)`` gives the channel text, ``payload()`` the JSON form."""

    now: str
    since: Optional[str]
    pass_roles: list[dict] = field(default_factory=list)      # listed (capped)
    maybe_roles: list[dict] = field(default_factory=list)     # listed (capped)
    pass_waiting: int = 0                                     # PASS beyond the cap, stay 'new'
    maybe_unlisted: int = 0                                   # MAYBE beyond the cap, marked digested
    awaiting_approval: list[dict] = field(default_factory=list)
    health: dict = field(default_factory=dict)
    cold_start: bool = False
    heartbeat: bool = False
    mark_urls: list[str] = field(default_factory=list)        # flipped to 'digested' after delivery
    cold_start_counts: dict = field(default_factory=dict)
    withheld: dict = field(default_factory=dict)              # roles NOT listed because the profile is a placeholder

    @property
    def kind(self) -> str:
        if self.cold_start:
            return "cold_start"
        if self.pass_roles or self.maybe_roles:
            return "digest"
        return "heartbeat" if self.heartbeat else "empty"

    @property
    def is_empty(self) -> bool:
        return self.kind == "empty"

    def payload(self) -> dict:
        return {
            "kind": self.kind,
            "generated_at": self.now,
            "since": self.since,
            "pass": self.pass_roles,
            "maybe": self.maybe_roles,
            "pass_waiting": self.pass_waiting,
            "maybe_unlisted": self.maybe_unlisted,
            "awaiting_approval": self.awaiting_approval,
            "health": self.health,
            "cold_start": self.cold_start,
            "cold_start_counts": self.cold_start_counts,
            "withheld": self.withheld,
        }

    def render(self, flavor: str = "discord") -> str:
        return render_digest(self, delivery.formatter(flavor))


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def fmt_age(hours: Optional[float]) -> str:
    if hours is None:
        return "age unknown"
    if hours < 1:
        return "<1h old"
    return f"{int(hours)}h old"


def _k(n: int) -> str:
    return f"{n // 1000}k" if n >= 1000 and n % 1000 == 0 else (f"{n / 1000:.1f}k" if n >= 1000 else str(n))


def fmt_comp(lo: Optional[int], hi: Optional[int]) -> str:
    """Compensation only when the employer disclosed it (plain numbers; currency is not stored)."""
    if lo and hi and lo != hi:
        return f"comp {_k(int(lo))}-{_k(int(hi))}"
    one = lo or hi
    return f"comp {_k(int(one))}" if one else ""


def reason_codes(reasons: Any, limit: int = TOP_REASONS) -> list[str]:
    """``stage.rule`` codes only (the free-text ``detail`` is never echoed into a digest)."""
    codes: list[str] = []
    if isinstance(reasons, list):
        for r in reasons:
            if isinstance(r, dict) and r.get("stage") and r.get("rule"):
                code = f"{r['stage']}.{r['rule']}"
                if code not in codes:
                    codes.append(code)
    return codes[:limit]


def rerank_fit(reasons: Any) -> Optional[float]:
    """The ``fit`` of a ``rerank.RERANK_FIT`` reason (0-100), or None when the role was not reranked.

    Used only to order the digest; the value itself (a private reason) is never printed.
    """
    if isinstance(reasons, list):
        for r in reasons:
            if isinstance(r, dict) and r.get("stage") == "rerank" and r.get("rule") == "RERANK_FIT":
                try:
                    return float(r["fit"])
                except (KeyError, TypeError, ValueError):
                    return None
    return None


def _order_key(row: dict) -> tuple:
    """Reranked roles first (by fit, then score), then the rest by score; the url breaks ties."""
    fit = rerank_fit(row.get("reasons"))
    score = row.get("score") if row.get("score") is not None else -1.0
    return (0 if fit is not None else 1, -(fit if fit is not None else 0.0), -score, row["url"])


def _entry(row: dict, now_dt: datetime) -> dict:
    first = state.parse_ts(row.get("first_seen_at"))
    age = round(state.hours_between(now_dt, first), 1) if first else None
    return {
        "url": row["url"],
        "company": row.get("company") or "",
        "title": row.get("title") or "",
        "location": row.get("location") or "",
        "ats": row.get("ats") or "",
        "score": row.get("score"),
        "fit": rerank_fit(row.get("reasons")),  # ordering only; never rendered (private reason)
        "first_seen_at": row.get("first_seen_at"),
        "age_hours": age,
        "comp_min": row.get("comp_min"),
        "comp_max": row.get("comp_max"),
        "reasons": reason_codes(row.get("reasons")),
        "title_only": provenance.scored_with(row.get("reasons"), row.get("description") or "")["title_only"],
        "claimed_by": row.get("claimed_by"),
    }


def coverage_health(conn: sqlite3.Connection, now: Any) -> dict:
    """One-glance health of the latest sweep (for the heartbeat and the digest footer)."""
    now_dt = state.to_dt(now)
    runs = store.latest_runs(conn, 1)
    health: dict = {"has_run": bool(runs), "open_alarms": 0}
    if state.table_exists(conn, "scheduler_alarms"):
        health["open_alarms"] = conn.execute(
            "SELECT COUNT(*) FROM scheduler_alarms WHERE resolved_at IS NULL").fetchone()[0]
    first = conn.execute("SELECT MIN(started_at) FROM runs").fetchone()[0]
    health["history_since"] = first
    if not runs:
        return health
    run = runs[0]
    cov = run["coverage"] or {}
    summary = cov.get("summary", {})
    counts = summary.get("status_counts", {}) or {}
    started = state.parse_ts(run.get("started_at"))
    health.update(
        run_id=run["id"],
        last_run_at=run.get("started_at"),
        last_run_age_hours=round(state.hours_between(now_dt, started), 1) if started else None,
        targets=summary.get("targets", len(cov.get("targets", []))),
        ok=counts.get("ok", 0) + counts.get("empty", 0),
        failing={k: v for k, v in sorted(counts.items()) if k not in ("ok", "empty", "restricted", "unsupported")},
        degraded=list((cov.get("flags", {}) or {}).get("degraded", [])),
        candidate_is_example=bool((cov.get("flags", {}) or {}).get("candidate_is_example")),
    )
    return health


def health_line(health: dict, fmt: Fmt) -> str:
    if not health.get("has_run"):
        return fmt.t("coverage: no sweep recorded yet")
    bits = [f"coverage: {health['ok']}/{health['targets']} targets ok"]
    if health.get("failing"):
        bits.append(", ".join(f"{v} {k}" for k, v in health["failing"].items()))
    age = health.get("last_run_age_hours")
    if age is not None:
        bits.append(f"last sweep {age:g}h ago")
    if health.get("open_alarms"):
        bits.append(f"{health['open_alarms']} open alarm(s)")
    if health.get("degraded"):
        bits.append("degraded: " + "; ".join(d.split(":")[0] for d in health["degraded"]))
    if health.get("candidate_is_example"):
        bits.append("placeholder candidate profile")
    if health.get("history_since"):
        bits.append(f"history since {health['history_since'][:10]}")
    return fmt.t(" | ".join(bits))


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #


def _resolve_since(conn: sqlite3.Connection, since_last_digest: Any) -> Optional[str]:
    """``True`` -> the stored watermark; a timestamp -> itself; falsy -> None.  Informational only:
    which roles are included is decided by ``status = 'new'``, never by time."""
    if since_last_digest is True:
        return store.get_kv(conn, state.KV_LAST_DIGEST)
    if since_last_digest:
        return state.iso(state.to_dt(since_last_digest))
    return None


ENV_ALLOW_EXAMPLE_DIGEST = "DIRECT_ALLOW_EXAMPLE_DIGEST"


def placeholder_profile(conn: sqlite3.Connection) -> bool:
    """Did the latest sweep score against the tracked placeholder candidate profile?"""
    runs = store.latest_runs(conn, 1)
    return bool(runs and ((runs[0]["coverage"] or {}).get("flags", {}) or {}).get("candidate_is_example"))


def example_digest_allowed(env: Mapping[str, str]) -> bool:
    """Explicit override (``DIRECT_ALLOW_EXAMPLE_DIGEST=1``) to send role digests from a placeholder profile."""
    return (env.get(ENV_ALLOW_EXAMPLE_DIGEST) or "").strip().lower() in ("1", "true", "yes")


def heartbeat_due(conn: sqlite3.Connection, now: Any) -> bool:
    return store.get_kv(conn, state.KV_LAST_HEARTBEAT_DATE) != state.iso(state.to_dt(now))[:10]


def build_digest(
    conn: sqlite3.Connection,
    since_last_digest: Any = True,
    now: Any = None,
    *,
    pass_cap: int = DEFAULT_PASS_CAP,
    maybe_cap: int = DEFAULT_MAYBE_CAP,
    cold_start: bool = False,
    include_heartbeat: bool = True,
    suppress_roles: bool = False,
) -> Digest:
    """Read-only: what would be sent now.  See the module docstring for the rules.

    ``suppress_roles`` (placeholder candidate profile): no role is listed and none is marked;
    only the heartbeat (carrying the withheld counts) can come out.
    """
    now_dt = state.to_dt(now if now is not None else time.time())
    now_iso = state.iso(now_dt)
    digest = Digest(now=now_iso, since=_resolve_since(conn, since_last_digest))
    new_pass = store.list_roles(conn, verdict="PASS", status="new", limit=100000, include_closed=False)
    new_maybe = store.list_roles(conn, verdict="MAYBE", status="new", limit=100000, include_closed=False)

    if suppress_roles:
        digest.withheld = {"pass": len(new_pass), "maybe": len(new_maybe)}
        digest.health = coverage_health(conn, now_iso)
        if include_heartbeat and heartbeat_due(conn, now_iso):
            digest.heartbeat = True
        return digest

    if cold_start and (new_pass or new_maybe):
        digest.cold_start = True
        digest.cold_start_counts = {"pass": len(new_pass), "maybe": len(new_maybe)}
        digest.mark_urls = [r["url"] for r in new_pass + new_maybe]
        digest.health = coverage_health(conn, now_iso)
        return digest

    new_pass.sort(key=_order_key)
    new_maybe.sort(key=_order_key)
    shown_pass, rest_pass = new_pass[:pass_cap], new_pass[pass_cap:]
    shown_maybe, rest_maybe = new_maybe[:maybe_cap], new_maybe[maybe_cap:]
    digest.pass_roles = [_entry(r, now_dt) for r in shown_pass]
    digest.maybe_roles = [_entry(r, now_dt) for r in shown_maybe]
    digest.pass_waiting = len(rest_pass)
    digest.maybe_unlisted = len(rest_maybe)
    digest.mark_urls = [r["url"] for r in shown_pass + new_maybe]
    digest.health = coverage_health(conn, now_iso)
    if digest.pass_roles or digest.maybe_roles:
        waiting = store.list_roles(conn, status="awaiting_approval", limit=20, include_closed=False)
        digest.awaiting_approval = [{"company": r["company"], "title": r["title"], "url": r["url"],
                                     "claimed_by": r.get("claimed_by")} for r in waiting]
    elif include_heartbeat and heartbeat_due(conn, now_iso):
        digest.heartbeat = True
    return digest


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #


def _group_by_company(entries: Sequence[dict]) -> list[tuple[str, list[dict]]]:
    groups: dict[str, list[dict]] = {}
    for e in entries:
        groups.setdefault(e["company"], []).append(e)
    def best(items):
        # reranked roles lead (by fit, then score); then plain score
        return min(
            (0 if i.get("fit") is not None else 1, -(i.get("fit") or 0.0),
             -(i["score"] if i["score"] is not None else -1.0))
            for i in items
        )

    return sorted(groups.items(), key=lambda kv: (best(kv[1]), kv[0].casefold()))


def _pass_block(e: dict, f: Fmt) -> str:
    facts = [e["location"] or "location n/a", fmt_age(e["age_hours"])]
    comp = fmt_comp(e["comp_min"], e["comp_max"])
    if comp:
        facts.append(comp)
    if e["score"] is not None:
        facts.append(f"score {e['score']:.2f}")
    if e.get("title_only"):
        facts.append(provenance.MARKER)
    lines = [f"- {f.t(e['title'])} ({f.t(' | '.join(facts))})"]
    why = []
    if e["reasons"]:
        why.append("why: " + ", ".join(e["reasons"]))
    if e["claimed_by"]:
        why.append(f"claimed by {e['claimed_by']}")
    if why:
        lines.append("  " + f.t("; ".join(why)))
    lines.append("  " + f.url(e["url"]))
    return "\n".join(lines)


def render_digest(d: Digest, f: Fmt) -> str:
    if d.is_empty:
        return ""
    stamp = d.now.replace("T", " ").replace("Z", " UTC")
    if d.kind == "heartbeat":
        if d.withheld:
            note = (f"Role digest WITHHELD: the sweep used the placeholder candidate profile, so scores are not meaningful "
                    f"({d.withheld.get('pass', 0)} PASS / {d.withheld.get('maybe', 0)} MAYBE roles not listed; "
                    f"provide candidate.local.json). ")
        else:
            note = "No new PASS roles. "
        return f"{f.b('JobScout Direct heartbeat')} {f.t(stamp)}\n" + f.t(note) + health_line(d.health, f)
    if d.kind == "cold_start":
        c = d.cold_start_counts
        return (
            f"{f.b('JobScout Direct: first sweep on an empty history')} {f.t(stamp)}\n"
            + f.t(f"{c.get('pass', 0)} PASS and {c.get('maybe', 0)} MAYBE roles were baselined without a digest: "
                  "first_seen_at starts now, so their freshness is unknown (this also happens after lost state). "
                  "They are in the database; new roles from the next sweep will be announced. ")
            + health_line(d.health, f)
        )
    head = f"{f.b('JobScout Direct digest')} {f.t(stamp)}"
    summary = f"{len(d.pass_roles)} new PASS"
    if d.pass_waiting:
        summary += f" (+{d.pass_waiting} more queued for the next digest)"
    summary += f" | {len(d.maybe_roles) + d.maybe_unlisted} MAYBE"
    if d.since:
        summary += f" | since {d.since.replace('T', ' ').replace('Z', ' UTC')}"
    blocks = [head + "\n" + f.t(summary)]
    for company, items in _group_by_company(d.pass_roles):
        blocks.append(f"{f.b(company)} ({len(items)})\n" + "\n".join(_pass_block(e, f) for e in items))
    if d.maybe_roles or d.maybe_unlisted:
        lines = [f.b(f"MAYBE ({len(d.maybe_roles) + d.maybe_unlisted})")]
        for e in d.maybe_roles:
            age = fmt_age(e["age_hours"]) + (f", {provenance.MARKER}" if e.get("title_only") else "")
            lines.append(f"- {f.t(e['company'])}: {f.t(e['title'])} ({f.t(age)}) {f.url(e['url'])}")
        if d.maybe_unlisted:
            lines.append(f.t(f"+{d.maybe_unlisted} more MAYBE roles not listed"))
        blocks.append("\n".join(lines))
    if d.awaiting_approval:
        lines = [f.b(f"Awaiting your approval ({len(d.awaiting_approval)})")]
        for a in d.awaiting_approval:
            who = f" [claimed by {a['claimed_by']}]" if a.get("claimed_by") else ""
            lines.append(f"- {f.t(a['company'])}: {f.t(a['title'])}{f.t(who)}")
        blocks.append("\n".join(lines))
    blocks.append(health_line(d.health, f))
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------- #
# Deliver + mark
# --------------------------------------------------------------------------- #


def mark_digested(conn: sqlite3.Connection, urls: Sequence[str], now: Any, *, heartbeat: bool = True) -> int:
    """Atomically flip ``new`` -> ``digested`` and advance the watermark/heartbeat date."""
    now_iso = state.iso(state.to_dt(now))
    marked = 0
    with store.transaction(conn):
        for url in urls:
            cur = conn.execute("UPDATE roles SET status = 'digested' WHERE url = ? AND status = 'new'", (url,))
            marked += cur.rowcount
        store.set_kv(conn, state.KV_LAST_DIGEST, now_iso, now_iso)
        if heartbeat:
            store.set_kv(conn, state.KV_LAST_HEARTBEAT_DATE, now_iso[:10], now_iso)
    return marked


@dataclass
class DigestOutcome:
    kind: str
    sent: bool
    marked: int
    delivery: Optional[delivery.DeliveryResult]
    digest: Digest


def run_digest(
    conn: sqlite3.Connection,
    now: Any = None,
    senders: Optional[Sequence[Sender]] = None,
    *,
    dry_run: bool = False,
    send_initial: bool = False,
    pass_cap: int = DEFAULT_PASS_CAP,
    maybe_cap: int = DEFAULT_MAYBE_CAP,
    retries: int = 3,
    backoff: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    out: Optional[TextIO] = None,
    env: Optional[Mapping[str, str]] = None,
) -> DigestOutcome:
    """Build, deliver and (only after a successful delivery) mark.  Never raises on delivery problems.

    A dry run reads the database and prints; it creates no tables and writes nothing.
    """
    out = out or sys.stdout
    now_dt = state.to_dt(now if now is not None else time.time())
    if not dry_run:
        state.ensure_tables(conn)
    run_count = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    suppress = placeholder_profile(conn) and not example_digest_allowed(os.environ if env is None else env)
    digest = build_digest(conn, True, now_dt, pass_cap=pass_cap, maybe_cap=maybe_cap,
                          cold_start=(run_count == 1 and not send_initial), suppress_roles=suppress)
    if digest.is_empty:
        return DigestOutcome("empty", False, 0, None, digest)
    texts = {fl: digest.render(fl) for fl in delivery.FORMATTERS}
    result = delivery.deliver(texts, senders, kind=digest.kind, conn=None if dry_run else conn, now=now_dt,
                              retries=retries, backoff=backoff, sleep=sleep, dry_run=dry_run, out=out)
    if dry_run:
        return DigestOutcome(digest.kind, False, 0, result, digest)
    marked = 0
    if result.ok:
        marked = mark_digested(conn, digest.mark_urls, now_dt)
    return DigestOutcome(digest.kind, result.ok, marked, result, digest)
