"""Skill extraction by dictionary lookup.

``config/skills.toml`` lists skills with their spellings. Loading turns every
spelling into a key of one dict. Extraction tokenises the text once and looks up
1- to 3-word windows in that dict, so the work does not grow with the number of
skills and no skill is ever matched as a substring of a longer word.
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "config", "skills.toml")

MAX_NGRAM = 3
KINDS = ("other", "preferred", "required")  # weakest first

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9+#./-]*")
_BULLET = re.compile(r"^\s*(?:[-*\u2022\u00b7>]+|\d+[.)])\s+")
_STRIP = "./-"
_SPLIT = re.compile(r"[/-]")
_PAREN = re.compile(r"\([^()]*\)")


@dataclass(frozen=True)
class Skill:
    id: str
    label: str
    aliases: tuple[str, ...]
    case_sensitive: bool
    require_context: tuple[str, ...]


@dataclass(frozen=True)
class SkillIndex:
    skills: dict[str, Skill]
    # normalised phrase -> (skill id, is_bare_name)
    lookup: dict[str, tuple[str, bool]]
    # skill id -> normalised context phrases
    context: dict[str, tuple[str, ...]]
    # words that appear in any key, used to decide when to split a/b or a-b
    words: frozenset[str]


def _clean(token: str) -> str:
    return token.rstrip(_STRIP)


def tokenize(text: str) -> list[str]:
    """Lowercase words of ``[a-z0-9][a-z0-9+#./-]*`` with trailing '.', '/' and '-' removed."""
    return [t for t in (_clean(m) for m in _TOKEN.findall((text or "").lower())) if t]


def _key(phrase: str) -> str:
    return " ".join(tokenize(phrase))


def _build(data: dict) -> SkillIndex:
    skills: dict[str, Skill] = {}
    lookup: dict[str, tuple[str, bool]] = {}
    context: dict[str, tuple[str, ...]] = {}
    for entry in data.get("skill", []):
        sid = entry.get("id")
        if not isinstance(sid, str) or not sid:
            raise ValueError("skills: every skill needs an id")
        if sid in skills:
            raise ValueError("skills: duplicate id %r" % sid)
        aliases = tuple(entry.get("aliases", []))
        ctx = tuple(entry.get("require_context", []))
        skill = Skill(
            id=sid,
            label=str(entry.get("label", sid)),
            aliases=aliases,
            case_sensitive=bool(entry.get("case_sensitive", False)),
            require_context=ctx,
        )
        skills[sid] = skill
        bare = {_key(sid), _key(skill.label)}
        names = [sid, skill.label, *aliases]
        for name in names:
            key = _key(name)
            if not key:
                raise ValueError("skills: %r has an empty name %r" % (sid, name))
            if len(key.split()) > MAX_NGRAM:
                raise ValueError("skills: %r is longer than %d words" % (name, MAX_NGRAM))
            is_bare = key in bare
            have = lookup.get(key)
            if have is not None and have[0] != sid:
                raise ValueError("skills: %r is used by %r and %r" % (key, have[0], sid))
            lookup[key] = (sid, is_bare or (have is not None and have[1]))
        if ctx:
            context[sid] = tuple(k for k in (_key(c) for c in ctx) if k)
    # every word of every key: a token such as "a/b" or "month-end" stays whole when it is
    # part of a longer name ("a/b testing") and is split only when it is not
    words = frozenset(w for k in lookup for w in k.split())
    return SkillIndex(skills=skills, lookup=lookup, context=context, words=words)


@lru_cache(maxsize=8)
def _load(path: str, stamp: tuple) -> SkillIndex:
    with open(path, "rb") as fh:
        return _build(tomllib.load(fh))


def load_skills(path: str | None = None) -> SkillIndex:
    """Load the skill dictionary. The result is cached per path and file state."""
    path = os.path.abspath(path or DEFAULT_PATH)
    st = os.stat(path)
    return _load(path, (st.st_mtime_ns, st.st_size))


# --- section headers -----------------------------------------------------------

_HEADER_WORDS = frozenset(
    "minimum basic required preferred additional desired key core technical the what you will you'll need have must "
    "nice to haves bonus points plus pluses requirements requirement qualifications skills experience and a".split()
)
_PREFERRED = frozenset({"preferred", "bonus", "plus", "pluses", "nice", "haves", "desired"})
_REQUIRED = frozenset({"requirements", "requirement", "required", "qualifications", "need", "must", "have", "minimum", "basic"})
_OTHER_HEADERS = frozenset({
    "responsibilities", "what you'll do", "what you will do", "about the role", "about us", "about the team", "the role",
    "the team", "who we are", "benefits", "perks", "compensation", "overview", "job description", "summary",
})


def _kind_of_header(text: str) -> str | None:
    """Return 'required' or 'preferred' when ``text`` is only header words, else None."""
    words = text.replace("&", " and ").replace("-", " ").split()
    if not words or len(words) > 8:
        return None
    words = [w.strip(",.;") for w in words]
    if not all(w in _HEADER_WORDS for w in words):
        return None
    if _PREFERRED.intersection(words):
        return "preferred"
    if _REQUIRED.intersection(words):
        return "required"
    return None


def _read_header(line: str):
    """Return (new_kind or None, text left on the line, sticks).

    ``sticks`` tells whether the kind carries on to the following lines.
    """
    stripped = line.strip()
    if not stripped or _BULLET.match(stripped):
        return None, line, False
    marked = stripped.startswith("#") or (stripped.startswith("**") and stripped.rstrip().endswith(("**", ":", "**:")))
    core = _PAREN.sub(" ", stripped.replace("\u2019", "'").strip("#*_ \t").lower())
    head, colon, tail = core.partition(":")
    head = head.strip("*_ \t")
    tail = tail.strip("*_ \t")
    kind = _kind_of_header(head)
    if kind and (colon or not tail):
        if tail:
            return kind, tail, False
        return kind, "", True
    if len(head.split()) <= 8 and ((colon and not tail) or marked or head in _OTHER_HEADERS):
        return "other", tail, True
    return None, line, False


# --- extraction ----------------------------------------------------------------

def _line_words(line: str, index: SkillIndex):
    """Return [(original, lowercase)] words of a line. 'a/b' and 'a-b' split when not a known key."""
    words = []
    for match in _TOKEN.finditer(line):
        orig = _clean(match.group())
        if not orig:
            continue
        low = orig.lower()
        if low not in index.words and ("/" in low or "-" in low):
            parts = [(o, o.lower()) for o in (_clean(p.lstrip(_STRIP)) for p in _SPLIT.split(orig)) if o]
            if parts:
                words.extend(parts)
                continue
        words.append((orig, low))
    return words


def _grams(lows: list[str]) -> set[str]:
    out = set()
    for i in range(len(lows)):
        for n in range(1, MAX_NGRAM + 1):
            if i + n <= len(lows):
                out.add(" ".join(lows[i:i + n]))
    return out


def _match_line(words, index: SkillIndex):
    """Return the skill ids found in one line, in order."""
    lows = [w[1] for w in words]
    hits = []  # (skill id, needs_context)
    i = 0
    while i < len(words):
        for n in range(min(MAX_NGRAM, len(words) - i), 0, -1):
            entry = index.lookup.get(" ".join(lows[i:i + n]))
            if entry is None:
                continue
            sid, bare = entry
            skill = index.skills[sid]
            if bare and skill.case_sensitive and " ".join(w[0] for w in words[i:i + n]) != skill.label:
                continue
            hits.append((sid, bare and sid in index.context))
            i += n - 1
            break
        i += 1
    if not hits:
        return []
    firm = [sid for sid, needs in hits if not needs]
    grams = None
    found = []
    for sid, needs in hits:
        if needs:
            if grams is None:
                grams = _grams(lows)
            if not (firm or any(c in grams for c in index.context[sid])):
                continue
        found.append(sid)
    return found


def extract_skills(text: str, sections: bool = True, index: SkillIndex | None = None) -> list[tuple[str, str]]:
    """Find skills in ``text``. Returns (skill id, kind) in order of first appearance.

    kind is 'required', 'preferred' or 'other'. With ``sections`` the kind follows the
    last section header seen (requirements, nice to have, ...). A skill is listed
    once, with its strongest kind. A name that is also a common word (Go, R, Spark)
    counts only when a context word or another known skill is on the same line.
    """
    if index is None:
        index = load_skills()
    rank = {k: i for i, k in enumerate(KINDS)}
    best: dict[str, str] = {}
    current = "other"
    for line in (text or "").splitlines():
        kind = current
        body = line
        if sections:
            header, body, sticks = _read_header(line)
            if header is not None:
                if sticks:
                    current = header
                kind = header
        if not body.strip():
            continue
        for sid in _match_line(_line_words(body, index), index):
            if sid not in best or rank[kind] > rank[best[sid]]:
                best[sid] = kind
    return list(best.items())
