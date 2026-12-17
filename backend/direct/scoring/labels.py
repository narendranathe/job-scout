"""Owner labels for calibration (PRD #158): a local, append-only JSONL file plus
the resumable terminal loop behind ``python -m direct label``.

PRIVACY (R5): the labels are the owner's own judgement about roles, so the file is
gitignored (``backend/direct/labels.local.jsonl``, override with
``$DIRECT_LABELS_PATH``), created with mode 0600 and never logged.  Records are
``{"url", "label", "at"}``; the last record per url wins and ``unset`` removes a
label, so the file is append-only and a crash can only lose the last line.

The loop reads from any text stream (a terminal or piped stdin in tests), shows the
title, company, location, first-seen age and reason codes of each role (not the
description unless asked, and not the score or verdict, so the judgement is blind),
and offers the roles in a stable pseudo-random order (a hash of the url) so the
sample is not biased toward the top-scored roles.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence, TextIO

from direct import store
from direct.scoring import provenance

KEEP, MAYBE, SKIP, UNSET = "keep", "maybe", "skip", "unset"
LABELS = (KEEP, MAYBE, SKIP)
ENV_VAR = "DIRECT_LABELS_PATH"
DEFAULT_NAME = "labels.local.jsonl"
DESCRIPTION_CHARS = 1500
_ALIASES = {"k": KEEP, "keep": KEEP, "m": MAYBE, "maybe": MAYBE, "s": SKIP, "skip": SKIP}
HELP = "keep / maybe / skip  (k m s)   d = show description   u = undo last   q = quit"


def default_path() -> Path:
    env = os.environ.get(ENV_VAR)
    return Path(env) if env else Path(__file__).resolve().parents[1] / DEFAULT_NAME


def _stamp(now: Any) -> str:
    dt = now if isinstance(now, datetime) else datetime.fromtimestamp(float(now), tz=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_labels(path: Any) -> dict:
    """``url -> {"url", "label", "at"}`` (last record wins, ``unset`` removes; bad lines skipped)."""
    out: dict[str, dict] = {}
    try:
        text = Path(path).read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return out
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("url"), str):
            continue
        label = rec.get("label")
        if label == UNSET:
            out.pop(rec["url"], None)
        elif label in LABELS:
            out[rec["url"]] = {"url": rec["url"], "label": label, "at": rec.get("at")}
    return out


def append_label(path: Any, url: str, label: str, now: Any) -> None:
    if label not in LABELS + (UNSET,):
        raise ValueError(f"label must be one of {', '.join(LABELS)}")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(target), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"url": url, "label": label, "at": _stamp(now)}, sort_keys=True) + "\n")


def counts(labelled: dict) -> dict:
    out = {k: 0 for k in LABELS}
    for rec in labelled.values():
        out[rec["label"]] += 1
    return out


def _order_key(row: dict) -> str:
    return hashlib.sha1(row["url"].encode("utf-8")).hexdigest()


def select_roles(conn, path: Any, *, verdicts: Optional[Sequence[str]] = None, company: Optional[str] = None,
                 unlabelled: bool = True, limit: Optional[int] = None) -> list[dict]:
    """Open roles to label, in a stable pseudo-random order; labelled ones are skipped by default."""
    rows = store.list_roles(conn, verdict=list(verdicts) if verdicts else None, company=company,
                            limit=1_000_000, include_closed=False)
    if unlabelled:
        done = load_labels(path)
        rows = [r for r in rows if r["url"] not in done]
    rows.sort(key=_order_key)
    return rows[:limit] if limit else rows


def _age(first_seen: Optional[str], now: datetime) -> str:
    try:
        first = datetime.fromisoformat(str(first_seen).replace("Z", "+00:00"))
    except ValueError:
        return "age unknown"
    hours = (now - first).total_seconds() / 3600.0
    if hours < 1:
        return "<1h old"
    return f"{int(hours // 24)}d old" if hours >= 24 else f"{int(hours)}h old"


def _codes(reasons: Any, limit: int = 6) -> list[str]:
    codes: list[str] = []
    for r in reasons if isinstance(reasons, list) else []:
        if isinstance(r, dict) and r.get("stage") and r.get("rule"):
            code = f"{r['stage']}.{r['rule']}"
            if code not in codes:
                codes.append(code)
    return codes[:limit]


def _show(row: dict, position: int, total: int, now: datetime, out: TextIO) -> None:
    out.write(f"\n[{position}/{total}] {row['title']}\n")
    out.write(f"    {row['company']} | {row.get('location') or 'location n/a'} | {_age(row.get('first_seen_at'), now)}\n")
    codes = _codes(row.get("reasons"))
    out.write(f"    reasons: {', '.join(codes) if codes else '-'}\n")


def _plain(text: Optional[str]) -> str:
    return " ".join(provenance._TAGS.sub(" ", text or "").split())


@dataclass
class SessionResult:
    labelled: int
    remaining: int
    totals: dict


def label_session(conn, path: Any, inp: TextIO, out: TextIO, *, verdicts: Optional[Sequence[str]] = None,
                  company: Optional[str] = None, unlabelled: bool = True, limit: Optional[int] = None,
                  now: Any = None) -> SessionResult:
    """Run the loop until the roles, the input or a ``q`` run out.  Never raises on bad input."""
    now_dt = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    queue = select_roles(conn, path, verdicts=verdicts, company=company, unlabelled=unlabelled, limit=limit)
    total = len(queue)
    if not queue:
        out.write("nothing to label (no open roles match, or all are labelled)\n")
        return SessionResult(0, 0, counts(load_labels(path)))
    labelled = 0
    history: list[tuple] = []  # (row, previous label or None) labelled this session, for undo
    before = load_labels(path)
    i = 0
    while True:
        if i >= len(queue):
            # end of the selection: one last chance to undo before finishing
            out.write("end of selection (u = undo last, anything else finishes)\n")
            out.flush()
            if history and inp.readline().strip().lower() in ("u", "undo"):
                prev, was = history.pop()
                _undo(path, prev, was, before, now_dt)
                labelled -= 1
                i = queue.index(prev)
                out.write("undone\n")
                continue
            return _finish(path, labelled, 0, out)
        row = queue[i]
        _show(row, i + 1, total, now_dt, out)
        while True:
            out.write("label? ")
            out.flush()
            line = inp.readline()
            if line == "":  # EOF
                return _finish(path, labelled, len(queue) - i, out)
            answer = line.strip().lower()
            if answer in ("q", "quit"):
                return _finish(path, labelled, len(queue) - i, out)
            if answer in ("d", "desc", "description"):
                text = _plain(row.get("description")) or "(no description stored)"
                out.write(text[:DESCRIPTION_CHARS] + ("..." if len(text) > DESCRIPTION_CHARS else "") + "\n")
                continue
            if answer in ("u", "undo"):
                if history:
                    prev, was = history.pop()
                    _undo(path, prev, was, before, now_dt)
                    labelled -= 1
                    i = queue.index(prev)
                    row = queue[i]
                    out.write("undone\n")
                    _show(row, i + 1, total, now_dt, out)
                else:
                    out.write("nothing to undo in this session\n")
                continue
            label = _ALIASES.get(answer)
            if label is None:
                out.write(f"{HELP}\n")
                continue
            append_label(path, row["url"], label, now_dt)
            history.append((row, (before.get(row["url"]) or {}).get("label")))
            before[row["url"]] = {"label": label}
            labelled += 1
            break
        i += 1


def _undo(path: Any, row: dict, was: Optional[str], before: dict, now: datetime) -> None:
    """Put the stored label back to ``was`` (or remove it) and keep the session's view in step,
    so a later undo of a relabelling restores the right value."""
    append_label(path, row["url"], was or UNSET, now)
    if was:
        before[row["url"]] = {"label": was}
    else:
        before.pop(row["url"], None)


def _finish(path: Any, labelled: int, remaining: int, out: TextIO) -> SessionResult:
    totals = counts(load_labels(path))
    out.write(f"\nlabelled {labelled} this session, {remaining} left in this selection\n")
    out.write("labels: " + ", ".join(f"{k} {v}" for k, v in totals.items()) + f" ({sum(totals.values())} total)\n")
    return SessionResult(labelled, remaining, totals)
