"""Loading and validating ``golden.jsonl``.

One JSON object per line.  ``kind`` is ``"role"`` (default) or ``"applied"``;
blank lines and lines starting with ``#`` are ignored.

role::

    {"id": "lane-01", "group": "lane_titles", "company": "Example 01",   # company optional (unique per id)
     "title": "...", "location": "...", "description": "...",
     "comp_min": null, "comp_max": null, "comp_currency": null,
     "url": null,            # optional; default https://jobs.example.test/<company>/<id>
     "wave": 0,              # 0 = present from the first sweep, 1 = first appears in the second sweep
     "must_keep": false,     # true: a knockout of this role is a FALSE knockout (target rate 0)
     "known_issue": "",      # optional: id of a documented defect that the thin-sweep invariant must not count
     "expect": {"verdict": "PASS|MAYBE|LOW|KNOCKOUT",
                "reasons": ["KO_..."],          # every KO_ rule that must fire
                "dedupe": "DUP_SOURCE|DUP_APPLIED|none"}}   # omit for "not a dedupe case"

applied (a synthetic entry of the apply registry or the Notion snapshot)::

    {"kind": "applied", "id": "app-01", "source": "registry|notion",
     "url": "...", "company": "...", "title": "...", "location": "..."}

Everything is synthetic (R5): fake companies, ``jobs.example.test`` URLs and
invented postings.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from direct.models import VERDICTS

DEDUPE_VALUES = ("DUP_SOURCE", "DUP_APPLIED", "none")


class GoldenError(ValueError):
    """The golden file is malformed (message names the line and the problem)."""


@dataclass
class Case:
    id: str
    group: str
    company: str
    title: str
    location: str = ""
    description: str = ""
    comp_min: Optional[int] = None
    comp_max: Optional[int] = None
    comp_currency: Optional[str] = None
    url: str = ""
    wave: int = 0
    must_keep: bool = False
    verdict: str = "LOW"
    reasons: frozenset = frozenset()
    dedupe: Optional[str] = None  # None: not a dedupe case; "none": must NOT be marked
    notes: str = ""
    known_issue: str = ""  # documented defect elsewhere; excluded from the thin-sweep invariant, listed in the report

    @property
    def is_dedupe_case(self) -> bool:
        return self.dedupe is not None

    @property
    def expected_rules(self) -> frozenset:
        extra = {self.dedupe} if self.dedupe in ("DUP_SOURCE", "DUP_APPLIED") else set()
        return frozenset(self.reasons) | extra


@dataclass
class AppliedRow:
    id: str
    source: str
    url: str = ""
    company: str = ""
    title: str = ""
    location: str = ""


@dataclass
class Golden:
    cases: list = field(default_factory=list)
    applied: list = field(default_factory=list)

    def groups(self) -> dict:
        out: dict[str, int] = {}
        for c in self.cases:
            out[c.group] = out.get(c.group, 0) + 1
        return out


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")


def parse_golden(text: str, origin: str = "golden") -> Golden:
    golden = Golden()
    seen: set[str] = set()
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        where = f"{origin} line {lineno}"
        try:
            d = json.loads(line)
        except ValueError as exc:
            raise GoldenError(f"{where}: not valid JSON ({exc})") from None
        if not isinstance(d, dict):
            raise GoldenError(f"{where}: expected an object")
        cid = d.get("id")
        if not isinstance(cid, str) or not cid:
            raise GoldenError(f"{where}: missing string 'id'")
        if cid in seen:
            raise GoldenError(f"{where}: duplicate id {cid!r}")
        seen.add(cid)
        kind = d.get("kind", "role")
        if kind == "applied":
            if d.get("source") not in ("registry", "notion"):
                raise GoldenError(f"{where}: applied 'source' must be registry or notion")
            golden.applied.append(AppliedRow(cid, d["source"], d.get("url", ""), d.get("company", ""),
                                             d.get("title", ""), d.get("location", "")))
            continue
        if kind != "role":
            raise GoldenError(f"{where}: unknown kind {kind!r}")
        for key in ("title", "group"):
            if not isinstance(d.get(key), str) or not d[key]:
                raise GoldenError(f"{where}: missing string {key!r}")
        exp = d.get("expect")
        if not isinstance(exp, dict) or exp.get("verdict") not in VERDICTS - {"UNSCORED"}:
            raise GoldenError(f"{where}: 'expect.verdict' must be one of PASS, MAYBE, LOW, KNOCKOUT")
        reasons = exp.get("reasons", [])
        if not isinstance(reasons, list) or not all(isinstance(r, str) and r.startswith("KO_") for r in reasons):
            raise GoldenError(f"{where}: 'expect.reasons' must be a list of KO_ rule codes")
        if exp["verdict"] == "KNOCKOUT" and not reasons:
            raise GoldenError(f"{where}: a KNOCKOUT case must list its expected reason(s)")
        if exp["verdict"] != "KNOCKOUT" and reasons:
            raise GoldenError(f"{where}: only KNOCKOUT cases list KO_ reasons")
        dedupe = exp.get("dedupe")
        if dedupe is not None and dedupe not in DEDUPE_VALUES:
            raise GoldenError(f"{where}: 'expect.dedupe' must be one of {', '.join(DEDUPE_VALUES)}")
        wave = d.get("wave", 0)
        if wave not in (0, 1):
            raise GoldenError(f"{where}: 'wave' must be 0 or 1")
        company = d.get("company") or f"Example {cid}"
        golden.cases.append(Case(
            id=cid, group=d["group"], company=company, title=d["title"], location=d.get("location", ""),
            description=d.get("description", ""), comp_min=d.get("comp_min"), comp_max=d.get("comp_max"),
            comp_currency=d.get("comp_currency"),
            url=d.get("url") or f"https://jobs.example.test/{_slug(company)}/{cid}",
            wave=wave, must_keep=bool(d.get("must_keep", False)), verdict=exp["verdict"],
            reasons=frozenset(reasons), dedupe=dedupe, notes=d.get("notes", ""),
            known_issue=d.get("known_issue", ""),
        ))
    urls = [c.url for c in golden.cases]
    if len(set(urls)) != len(urls):
        raise GoldenError(f"{origin}: two cases share a url")
    return golden


def load_golden(path: Union[str, Path, None] = None) -> Golden:
    from direct.evalkit import GOLDEN_PATH

    p = Path(path) if path else GOLDEN_PATH
    try:
        text = p.read_text("utf-8")
    except OSError as exc:
        raise GoldenError(f"cannot read golden set ({type(exc).__name__})") from None
    return parse_golden(text, p.name)
