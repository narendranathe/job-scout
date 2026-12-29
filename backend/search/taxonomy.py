"""Career-field taxonomy: which field a job title or a search query belongs to.

The vocabulary lives in ``config/taxonomy.toml``. This module loads it and offers
title normalisation, a seniority reading and field classification.
"""
from __future__ import annotations

import html
import os
import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "config", "taxonomy.toml")

_BRACKETS = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_NON_TITLE = re.compile(r"[^a-z0-9+#]+")

W_PHRASE = 1.0
W_TOKEN = 0.8
W_DEPARTMENT = 0.5
MAX_RESULTS = 3


@dataclass(frozen=True)
class Family:
    id: str
    label: str
    query_aliases: tuple[str, ...] = ()
    title_phrases: tuple[str, ...] = ()
    title_tokens: tuple[str, ...] = ()
    departments: tuple[str, ...] = ()
    related: tuple[str, ...] = ()
    typical_skills: tuple[str, ...] = ()


@dataclass(frozen=True)
class Taxonomy:
    version: int
    families: dict[str, Family]
    _index: tuple = field(init=False, repr=False, compare=False, default=())

    def __post_init__(self):
        index = []
        for fam in self.families.values():
            index.append((
                fam.id,
                tuple(p for p in (_pad(normalise_title(x)) for x in fam.title_phrases) if p.strip()),
                frozenset(t for t in (normalise_title(x) for x in fam.title_tokens) if t),
                tuple(_split_departments(fam.departments)),
                tuple(p for p in (_pad(normalise_title(x)) for x in fam.query_aliases) if p.strip()),
            ))
        object.__setattr__(self, "_index", tuple(index))


def _pad(normalised: str) -> str:
    return " %s " % normalised if normalised else ""


def _split_departments(departments):
    """Yield (padded phrase, is_single_word) for each department entry."""
    for entry in departments:
        norm = normalise_title(entry)
        if norm:
            yield _pad(norm), " " not in norm


def normalise_title(title: str) -> str:
    """Lowercase, unescape html, drop (...) and [...] segments, keep [a-z0-9+#] words."""
    text = html.unescape(title or "").lower()
    text = _BRACKETS.sub(" ", text)
    return _NON_TITLE.sub(" ", text).strip()


# --- loading -------------------------------------------------------------------

def _str_list(entry: dict, key: str, fid: str) -> tuple[str, ...]:
    value = entry.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("family %r: %s must be a list of strings" % (fid, key))
    return tuple(value)


def _parse(data: dict) -> Taxonomy:
    version = data.get("version")
    if not isinstance(version, int):
        raise ValueError("taxonomy: version must be an integer")
    families: dict[str, Family] = {}
    for entry in data.get("family", []):
        fid = entry.get("id")
        if not isinstance(fid, str) or not fid:
            raise ValueError("taxonomy: every family needs an id")
        if fid in families:
            raise ValueError("taxonomy: duplicate family id %r" % fid)
        families[fid] = Family(
            id=fid,
            label=str(entry.get("label", fid)),
            query_aliases=_str_list(entry, "query_aliases", fid),
            title_phrases=_str_list(entry, "title_phrases", fid),
            title_tokens=_str_list(entry, "title_tokens", fid),
            departments=_str_list(entry, "departments", fid),
            related=_str_list(entry, "related", fid),
            typical_skills=_str_list(entry, "typical_skills", fid),
        )
    for fam in families.values():
        for rel in fam.related:
            if rel not in families:
                raise ValueError("family %r: related id %r does not exist" % (fam.id, rel))
    return Taxonomy(version=version, families=families)


@lru_cache(maxsize=8)
def _load(path: str, stamp: tuple) -> Taxonomy:
    with open(path, "rb") as fh:
        return _parse(tomllib.load(fh))


def load_taxonomy(path: str | None = None) -> Taxonomy:
    """Load and validate the taxonomy file. The result is cached per path and file state."""
    path = os.path.abspath(path or DEFAULT_PATH)
    st = os.stat(path)
    return _load(path, (st.st_mtime_ns, st.st_size))


# --- seniority -----------------------------------------------------------------

_LEVEL_WORDS = {
    "intern": 0, "interns": 0, "internship": 0, "trainee": 0,
    "junior": 1, "jr": 1, "associate": 1, "entry": 1, "graduate": 1,
    "senior": 3, "sr": 3,
    "staff": 4, "lead": 4,
    "principal": 5, "distinguished": 5, "fellow": 5,
}
_TOP_MANAGER_WORDS = {"director", "vp", "svp", "evp"}
# Phrases that contain a ladder word without meaning it.
_NOT_A_LEVEL = (" technical staff ", " lead generation ", " lead gen ", " associate degree ")


def seniority(title: str) -> tuple[int | None, bool]:
    """Return (level, is_manager). Level is None for an empty title."""
    norm = normalise_title(title)
    if not norm:
        return None, False
    padded = _pad(norm)
    for phrase in _NOT_A_LEVEL:
        padded = padded.replace(phrase, " ")
    tokens = padded.split()
    levels = [_LEVEL_WORDS[t] for t in tokens if t in _LEVEL_WORDS]
    if "new" in tokens and "grad" in tokens:
        levels.append(1)
    top = bool(_TOP_MANAGER_WORDS & set(tokens)) or " head of " in padded or " vice president " in padded
    is_manager = top or "manager" in tokens
    if top:
        return 5, True
    if is_manager:
        return (max(levels) if levels else 3), True
    return (max(levels) if levels else 2), False


# --- classification ------------------------------------------------------------

def classify(title: str, department: str, taxonomy: Taxonomy) -> list[tuple[str, float]]:
    """Return up to three (family id, weight) pairs, best first.

    Weights: a title phrase in order 1.0, a title token 0.8, a department 0.5. A
    single-word department entry must equal the department; a longer entry may
    appear anywhere in it. The best weight per family is kept.
    """
    norm = normalise_title(title)
    tokens = set(norm.split())
    padded = _pad(norm)
    dept = _pad(normalise_title(department))
    best: dict[str, float] = {}
    for fid, phrases, token_set, depts, _aliases in taxonomy._index:
        weight = 0.0
        if norm:
            if any(p in padded for p in phrases):
                weight = W_PHRASE
            elif token_set and not token_set.isdisjoint(tokens):
                weight = W_TOKEN
        if weight < W_DEPARTMENT and dept.strip():
            for phrase, single in depts:
                if (phrase == dept) if single else (phrase in dept):
                    weight = W_DEPARTMENT
                    break
        if weight:
            best[fid] = weight
    ranked = sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked[:MAX_RESULTS]


def families_for_text(text: str, taxonomy: Taxonomy) -> list[str]:
    """Family ids whose query alias or title phrase appears in ``text``, in taxonomy order."""
    padded = _pad(normalise_title(text))
    if not padded:
        return []
    found = []
    for fid, phrases, _tokens, _depts, aliases in taxonomy._index:
        if any(a in padded for a in aliases) or any(p in padded for p in phrases):
            found.append(fid)
    return found
