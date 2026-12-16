"""Title analysis: lane matching, level inference and word-boundary term hits.

All candidate-specific lists (lane titles, reject/junior/manager terms,
seniority band) are inputs; the only constants here are generic English
vocabulary for seniority words.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable, Optional, Sequence

from direct.config import LEVELS

_NON_WORD = re.compile(r"[^a-z0-9+#]+")


def norm_title(title: str) -> str:
    """Lowercase, punctuation to spaces, ``engineering``/``engineers`` -> ``engineer``."""
    words = _NON_WORD.sub(" ", (title or "").lower()).split()
    out = []
    for w in words:
        if w in ("engineering", "engineers"):
            w = "engineer"
        out.append(w)
    return " ".join(out)


@lru_cache(maxsize=1024)
def _term_regex(term: str) -> Optional["re.Pattern[str]"]:
    words = _NON_WORD.sub(" ", term.lower()).split()
    if not words:
        return None
    body = r"[\s\-/]+".join(re.escape(w) for w in words)
    # optional plural on the last word: "intern" also matches "interns"
    return re.compile(r"(?<![a-z0-9])" + body + r"s?(?![a-z0-9])", re.I)


def term_hit(text: str, terms: Iterable[str]) -> Optional[str]:
    """The text that matched the first term of ``terms`` found in ``text`` as
    whole words (else None).  Returns the matched *text* (what the posting says),
    never the configured term, so callers can quote it as evidence."""
    low = (text or "").lower()
    for term in terms:
        rx = _term_regex(term)
        if rx is not None:
            m = rx.search(low)
            if m:
                return m.group(0)
    return None


@lru_cache(maxsize=256)
def _lane_regex(lane: str) -> Optional["re.Pattern[str]"]:
    words = norm_title(lane).split()
    if not words:
        return None
    return re.compile(r"(?<![a-z0-9])" + r"\s+".join(re.escape(w) for w in words) + r"(?![a-z0-9])")


def lane_match(title: str, lane_titles: Sequence[str]) -> Optional[str]:
    """The lane title contained in ``title`` (word-boundary, normalised), or None."""
    nt = norm_title(title)
    for lane in lane_titles:
        rx = _lane_regex(lane)
        if rx is not None and rx.search(nt):
            return lane
    return None


# Generic seniority words -> level (config.LEVELS vocabulary).
_LEVEL_WORDS = (
    ("intern", re.compile(r"(?<![a-z0-9])intern(?:ship)?s?(?![a-z0-9])")),
    ("junior", re.compile(r"(?<![a-z0-9])(?:junior|jr|entry level|associate|new grad(?:uate)?)(?![a-z0-9])")),
    ("mid", re.compile(r"(?<![a-z0-9])(?:mid level|midlevel|intermediate)(?![a-z0-9])")),
    ("senior", re.compile(r"(?<![a-z0-9])(?:senior|sr)(?![a-z0-9])")),
    ("staff", re.compile(r"(?<![a-z0-9])staff(?![a-z0-9])")),
    ("principal", re.compile(r"(?<![a-z0-9])principal(?![a-z0-9])")),
    ("distinguished", re.compile(r"(?<![a-z0-9])(?:distinguished|fellow)(?![a-z0-9])")),
)
_ROMAN = (
    ("junior", re.compile(r"[a-z] i$")),
    ("mid", re.compile(r"[a-z] ii$")),
    ("senior", re.compile(r"[a-z] iii$")),
)


def inferred_levels(title: str) -> set[str]:
    """Levels the title itself announces (empty when it announces none)."""
    nt = norm_title(title)
    found = {lvl for lvl, rx in _LEVEL_WORDS if rx.search(nt)}
    for lvl, rx in _ROMAN:
        if rx.search(nt):
            found.add(lvl)
    return found


def level_verdict(levels: set[str], lo: str, hi: str) -> Optional[str]:
    """``"below"`` / ``"above"`` when no announced level falls in [lo, hi]; else None.

    A title that spans levels ("Senior/Staff") is in band when any of them is.
    """
    if not levels:
        return None
    lo_i, hi_i = LEVELS.index(lo), LEVELS.index(hi)
    idx = [LEVELS.index(lv) for lv in levels if lv in LEVELS]
    if not idx or any(lo_i <= i <= hi_i for i in idx):
        return None
    return "below" if max(idx) < lo_i else "above"
