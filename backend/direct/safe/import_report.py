"""The ``import-registry --dry-run`` report (PRD #159, slice 6).

Before the first digest the owner wants to know whether the apply registry /
Notion export was understood: how many rows were usable, which rows were not,
how many entries can only be matched by company + title (they re-surface when a
posting words the title differently), and how many match a role already stored.

The report is built from the loader result without writing anything.  Counts and
row references are always safe to print.  ``examples`` (company | title of
title-only entries, truncated) are the only registry content shown; they appear
in the dry run only, on stdout, and never in a real import or a log line.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

EXAMPLE_CHARS = 40
MAX_UNUSABLE_REFS = 10
DEFAULT_EXAMPLES = 3
_REF_RE = re.compile(r"^(?P<prefix>[A-Za-z_]+)[ \[](?P<n>\d+)\]?$")


@dataclass
class SourceReport:
    source: str
    shape: str = ""
    rows: int = 0
    entries: int = 0
    skipped: int = 0
    unusable_refs: list = field(default_factory=list)
    with_url: int = 0
    id_only: int = 0
    title_only: int = 0
    handled: int = 0
    passive: int = 0
    examples: list = field(default_factory=list)  # [{"ref", "company", "title"}], truncated
    would_replace: int = 0
    matches_stored_roles: Optional[int] = None
    roles_considered: int = 0
    error: str = ""
    warnings: list = field(default_factory=list)

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["written"] = 0
        return d


def _clip(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= EXAMPLE_CHARS else text[:EXAMPLE_CHARS]


def _unusable_refs(rows: int, entries: Sequence) -> list:
    """Row references of the skipped rows, when every entry shares one reference pattern."""
    prefixes, seen = set(), set()
    for e in entries:
        m = _REF_RE.match(e.ref or "")
        if not m:
            return []
        prefixes.add(m.group("prefix"))
        seen.add(int(m.group("n")))
    if len(prefixes) > 1:
        return []
    prefix = next(iter(prefixes), "row")
    return [f"{prefix} {n}" for n in range(1, rows + 1) if n not in seen][:MAX_UNUSABLE_REFS]


def _stored_role_keys(conn: Optional[sqlite3.Connection]):
    if conn is None:
        return None
    from direct.dedupe.match import KeyIndex, make_keys

    try:
        rows = conn.execute("SELECT url, company, title, location, ats, external_id FROM roles").fetchall()
    except sqlite3.Error:
        return None
    index = KeyIndex()
    for r in rows:
        index.add(make_keys(r["url"] or "", r["company"] or "", r["title"] or "", r["location"] or "", r["ats"] or "", r["external_id"]), r["url"])
    return index, len(rows)


def build_report(source: str, result, *, conn: Optional[sqlite3.Connection] = None, examples: int = DEFAULT_EXAMPLES) -> SourceReport:
    """``result`` is a :class:`direct.dedupe.loaders.LoadResult`; ``conn`` (read-only, optional) is the database."""
    rep = SourceReport(source=source, shape=result.shape, rows=result.rows, entries=len(result.entries), skipped=result.skipped)
    if conn is not None:
        try:
            row = conn.execute("SELECT COUNT(*) AS n FROM applied_index WHERE source = ?", (source,)).fetchone()
            rep.would_replace = int(row["n"])
        except sqlite3.Error:  # no applied_index table yet
            rep.would_replace = 0
    if result.error:
        rep.error = result.error
        return rep
    if result.rows and not result.entries:
        rep.error = "no usable rows (need a url, an id or company + title per row)"
        return rep
    rep.unusable_refs = _unusable_refs(result.rows, result.entries) if result.skipped else []
    shown = max(0, int(examples))
    for e in result.entries:
        rep.handled += 1 if e.handled else 0
        rep.passive += 0 if e.handled else 1
        if e.url:
            rep.with_url += 1
        elif e.external_id:
            rep.id_only += 1
        else:
            rep.title_only += 1
            if len(rep.examples) < shown:
                rep.examples.append({"ref": e.ref, "company": _clip(e.company), "title": _clip(e.title)})
    stored = _stored_role_keys(conn)
    if stored is not None and result.entries:
        from direct.dedupe.match import make_keys

        index, n_roles = stored
        matched = 0
        for e in result.entries:
            keys = make_keys(e.url, e.company, e.title, e.location, "", e.external_id or None)
            if index.find(keys):
                matched += 1
        rep.matches_stored_roles, rep.roles_considered = matched, n_roles
    if rep.entries and rep.title_only * 2 > rep.entries:
        rep.warnings.append("most rows have no url or id and are matched by company + title only: a posting that words the "
                            "title differently will re-surface")
    if rep.rows and rep.skipped * 2 > rep.rows:
        rep.warnings.append("more than half of the rows were unusable: check the file format against direct/dedupe/README.md")
    return rep


def render_text(rep: SourceReport, *, dry_run: bool = True) -> list:
    """Extra report lines (after the one-line ``would import`` summary)."""
    lines: list = []
    if rep.error:
        return lines
    if rep.skipped:
        refs = f" ({', '.join(rep.unusable_refs)})" if rep.unusable_refs else ""
        lines.append(f"  unusable rows: {rep.skipped}{refs}")
    else:
        lines.append("  unusable rows: 0")
    lines.append(f"  entries: {rep.with_url} with a url, {rep.id_only} id only, title-only: {rep.title_only}; "
                 f"{rep.handled} hide a posting, {rep.passive} only bookmarked")
    if rep.would_replace:
        lines.append(f"  would replace {rep.would_replace} rows already indexed for this source")
    if rep.matches_stored_roles is not None:
        lines.append(f"  {rep.matches_stored_roles} of {rep.entries} entries match a stored role ({rep.roles_considered} roles in the database)")
    if rep.examples:
        lines.append("  title-only examples (company | title):")
        lines.extend(f"    {e['ref']}: {e['company']} | {e['title']}" for e in rep.examples)
    lines.extend(f"  note: {w}" for w in rep.warnings)
    return lines
