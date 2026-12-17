"""Negation-aware phrase matching and "is this skill REQUIRED?" detection.

The phrase lists themselves (refusal phrases, clearance terms, citizenship
terms, hard-gap skills) always come from ``Candidate``; this module only holds
the generic English negation / qualifier vocabulary that decides whether a hit
is a real statement or a benign / negated one.

Phrase syntax: plain words; a ``*`` token matches up to three words
("sponsorship * not available").  Matching is case-insensitive and whole-word.

A hit is *benign* (ignored) when
* a negator precedes it inside the same clause ("we are NOT unable to ...",
  "NO ... required"), or
* a qualifier follows it ("... restrictions", "... is not required",
  "... is a plus").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, Optional, Sequence

from direct.scoring import text as T

_CLAUSE_BREAK = re.compile(r"[.;:!?\n,()\u2014]")
_PRE_NEGATOR = re.compile(
    r"(?:\bnot|\bnever|\bno longer|\bnor|\bwithout|\bn't|\bno)(?:\s+[\w'-]+){0,2}\s*$", re.I
)
_POST_BENIGN = re.compile(
    r"^\s*(?:restrictions?|limitations?|barriers?|constraints?|issues?|concerns?)\b"
    r"|^\s*(?:(?:is|are|will be|would be|be)\s+)?(?:not\s+(?:required|needed|necessary|mandatory)|"
    r"(?:preferred|a plus|a bonus|optional|desired|desirable|beneficial|nice to have))\b",
    re.I,
)


def _norm(text: str) -> str:
    return (text or "").replace("\u2019", "'").replace("\u2018", "'")


@lru_cache(maxsize=512)
def compile_phrase(phrase: str) -> Optional["re.Pattern[str]"]:
    tokens = [t for t in _norm(phrase).strip().split() if t]
    while tokens and tokens[-1] == "*":  # a trailing wildcard adds nothing
        tokens.pop()
    if not tokens:
        return None
    body = ""
    need_sep = False
    for tok in tokens:
        if tok == "*":
            body += (r"\s+" if need_sep else "") + r"(?:[\w'-]+\s+){0,3}"
            need_sep = False
        else:
            body += (r"\s+" if need_sep else "") + re.escape(tok)
            need_sep = True
    return re.compile(r"(?<![a-z0-9])" + body + r"(?![a-z0-9])", re.I)


@dataclass
class Hit:
    phrase: str
    start: int
    end: int
    snippet: str
    benign: bool
    why: str = ""


def _clause_before(text: str, start: int) -> str:
    window = text[max(0, start - 60):start]
    cut = 0
    for m in _CLAUSE_BREAK.finditer(window):
        cut = m.end()
    return window[cut:]


def _clause_after(text: str, end: int) -> str:
    window = text[end:end + 60]
    m = _CLAUSE_BREAK.search(window)
    return window[: m.start()] if m else window


def snippet_around(text: str, start: int, end: int, width: int = 90) -> str:
    """The sentence containing [start, end), clipped to ~2*width characters."""
    left = max(text.rfind(".", 0, start), text.rfind("\n", 0, start)) + 1
    right_candidates = [i for i in (text.find(".", end), text.find("\n", end)) if i != -1]
    right = min(right_candidates) + 1 if right_candidates else len(text)
    lo = max(left, start - width)
    hi = min(right, end + width)
    return re.sub(r"\s+", " ", text[lo:hi]).strip()


def find_hits(text: str, phrases: Iterable[str]) -> list[Hit]:
    """Every occurrence of every phrase in ``text`` with a benign/real verdict."""
    text = _norm(text)
    hits: list[Hit] = []
    for phrase in phrases:
        rx = compile_phrase(phrase)
        if rx is None:
            continue
        for m in rx.finditer(text):
            why = ""
            if _PRE_NEGATOR.search(_clause_before(text, m.start())):
                why = "negated"
            elif _POST_BENIGN.search(_clause_after(text, m.end())):
                why = "qualified"
            hits.append(Hit(phrase, m.start(), m.end(), snippet_around(text, m.start(), m.end()), bool(why), why))
    hits.sort(key=lambda h: (h.start, h.phrase))
    return hits


def first_real_hit(text: str, phrases: Iterable[str]) -> Optional[Hit]:
    for hit in find_hits(text, phrases):
        if not hit.benign:
            return hit
    return None


# --------------------------------------------------------------------------- #
# Required-skill detection
# --------------------------------------------------------------------------- #

_SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+")
_ALT_BEFORE = re.compile(r"(?:\bor|/|\band/or)\s*$", re.I)
_ALT_AFTER = re.compile(r"^\s*(?:\bor\b|/|\band/or\b)", re.I)
_NEG_BEFORE = re.compile(r"\bno\s+(?:[\w+#.-]+\s+){0,2}$", re.I)


@lru_cache(maxsize=512)
def _skill_regex(skill: str) -> Optional["re.Pattern[str]"]:
    s = skill.strip()
    if not s:
        return None
    # "c++", "c#", ".net": letters/digits/+/# are word characters for the boundary
    return re.compile(r"(?<![A-Za-z0-9+#])" + re.escape(s) + r"(?![A-Za-z0-9+#])", re.I)


@dataclass
class SkillMention:
    skill: str
    required: bool
    snippet: str
    reason: str  # why it was (not) counted: section / marker / preferred / alternative / negated / unlabeled


def skill_mentions(description_html: str, skills: Sequence[str]) -> list[SkillMention]:
    """One entry per (skill, sentence) mention with a required / optional verdict.

    Required means: inside a requirements-type section (and not marked
    preferred), or carrying an explicit requirement marker outside any
    section; never when the sentence says preferred / a plus, the skill is one
    side of an "or" alternative, or it is negated ("no X experience").
    """
    text = T.html_to_text(description_html)
    out: list[SkillMention] = []
    rxs = [(s, _skill_regex(s)) for s in skills]
    for sec in T.split_sections(text):
        for line in sec.lines:
            for sent in _SENT_SPLIT.split(line):
                for skill, rx in rxs:
                    if rx is None:
                        continue
                    for m in rx.finditer(sent):
                        out.append(_judge(skill, sent, m, sec.kind))
    return out


def _judge(skill: str, sent: str, m: "re.Match[str]", kind: str) -> SkillMention:
    snippet = re.sub(r"\s+", " ", sent).strip()
    if len(snippet) > 220:
        snippet = snippet[:217] + "..."
    before, after = sent[: m.start()], sent[m.end():]
    if _NEG_BEFORE.search(before):
        return SkillMention(skill, False, snippet, "negated")
    if T.PREFERRED_MARK.search(sent) or kind == T.KIND_PREFERRED:
        return SkillMention(skill, False, snippet, "preferred")
    if _ALT_BEFORE.search(before) or _ALT_AFTER.search(after):
        return SkillMention(skill, False, snippet, "alternative")
    if kind == T.KIND_REQUIRED:
        return SkillMention(skill, True, snippet, "requirements_section")
    if T.REQUIRED_MARK.search(sent) and kind != T.KIND_BOILER:
        return SkillMention(skill, True, snippet, "requirement_marker")
    return SkillMention(skill, False, snippet, "unlabeled")


def required_skills(description_html: str, skills: Sequence[str]) -> dict[str, SkillMention]:
    """Distinct skills with at least one REQUIRED mention -> first such mention."""
    found: dict[str, SkillMention] = {}
    for mention in skill_mentions(description_html, skills):
        if mention.required and mention.skill not in found:
            found[mention.skill] = mention
    return found
