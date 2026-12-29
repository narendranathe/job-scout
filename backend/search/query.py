"""Turn user search text into a safe FTS5 MATCH expression.

``build_match_query`` is the only place where user text becomes FTS syntax. Every
word is wrapped in double quotes, so operators, column filters and punctuation in
the input are read as plain words.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from search.taxonomy import Taxonomy, families_for_text

_WORD = re.compile(r"[\w+#]+")

STOPWORDS = frozenset({"a", "an", "and", "or", "not", "the", "of", "in", "for", "to", "near", "with"})


@dataclass
class QueryPlan:
    text: str
    tokens: list[str] = field(default_factory=list)
    families: list[str] = field(default_factory=list)
    expanded_terms: list[str] = field(default_factory=list)
    title_phrases: list[str] = field(default_factory=list)


def _tokens(text: str) -> list[str]:
    return [w for w in _WORD.findall((text or "").lower()) if w not in STOPWORDS]


def _quote(term: str) -> str:
    return '"%s"' % term.replace('"', '""')


def _dedupe(items):
    return list(dict.fromkeys(items))


def expand(text: str, taxonomy: Taxonomy) -> QueryPlan:
    """Read the query: its words, the career fields it points at and their title terms.

    ``expanded_terms`` lists the title phrases and title words the fields add.
    """
    families = families_for_text(text, taxonomy)
    phrases = _dedupe(p for fid in families for p in taxonomy.families[fid].title_phrases)
    words = _dedupe(t for fid in families for t in taxonomy.families[fid].title_tokens)
    return QueryPlan(
        text=text,
        tokens=_tokens(text),
        families=families,
        expanded_terms=_dedupe(phrases + words),
        title_phrases=phrases,
    )


def build_match_query(text: str, plan: QueryPlan, title_only: bool = False) -> str:
    """Build the MATCH string for the jobs FTS table.

    Shape: ``{title} : (U) OR {title} : (F1 OR F2 ...) OR (U)`` where U is the quoted
    user words joined by AND and F are the quoted title phrases of the plan's
    families. With ``title_only`` the trailing ``OR (U)`` is left out. Returns an
    empty string when there is nothing to search for.
    """
    tokens = plan.tokens if plan.tokens else _tokens(text)
    user = " AND ".join(_quote(t) for t in tokens)
    phrases = " OR ".join(_quote(p) for p in plan.title_phrases)
    parts = []
    if user:
        parts.append("{title} : (%s)" % user)
    if phrases:
        parts.append("{title} : (%s)" % phrases)
    if user and not title_only:
        parts.append("(%s)" % user)
    return " OR ".join(parts)
