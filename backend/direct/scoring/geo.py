"""Generic location vocabulary: which country does a location string name?

World knowledge only (country names / common codes / broad regions); every
allow-list and reject-list comes from ``Candidate.locations``.  Detection is
deliberately conservative: a string that names no known country is "unknown"
and never causes a knockout.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

#: canonical name -> aliases that appear in location strings
_COUNTRIES: dict[str, tuple] = {
    "united states": ("united states of america", "united states", "u.s.a.", "u.s.", "usa", "us"),
    "united kingdom": ("united kingdom", "great britain", "northern ireland", "england", "scotland", "wales", "u.k.", "uk"),
    "canada": ("canada",),
    "india": ("india",),
    "germany": ("germany",),
    "france": ("france",),
    "ireland": ("ireland", "republic of ireland"),
    "netherlands": ("netherlands", "the netherlands"),
    "spain": ("spain",),
    "italy": ("italy",),
    "portugal": ("portugal",),
    "poland": ("poland",),
    "sweden": ("sweden",),
    "norway": ("norway",),
    "denmark": ("denmark",),
    "finland": ("finland",),
    "switzerland": ("switzerland",),
    "austria": ("austria",),
    "belgium": ("belgium",),
    "luxembourg": ("luxembourg",),
    "romania": ("romania",),
    "czech republic": ("czech republic", "czechia"),
    "hungary": ("hungary",),
    "greece": ("greece",),
    "bulgaria": ("bulgaria",),
    "serbia": ("serbia",),
    "croatia": ("croatia",),
    "lithuania": ("lithuania",),
    "latvia": ("latvia",),
    "estonia": ("estonia",),
    "ukraine": ("ukraine",),
    "turkey": ("turkey", "turkiye"),
    "israel": ("israel",),
    "united arab emirates": ("united arab emirates", "uae"),
    "saudi arabia": ("saudi arabia",),
    "egypt": ("egypt",),
    "south africa": ("south africa",),
    "nigeria": ("nigeria",),
    "kenya": ("kenya",),
    "pakistan": ("pakistan",),
    "bangladesh": ("bangladesh",),
    "singapore": ("singapore",),
    "japan": ("japan",),
    "china": ("china",),
    "hong kong": ("hong kong",),
    "taiwan": ("taiwan",),
    "south korea": ("south korea", "korea"),
    "thailand": ("thailand",),
    "vietnam": ("vietnam",),
    "malaysia": ("malaysia",),
    "indonesia": ("indonesia",),
    "philippines": ("philippines",),
    "australia": ("australia",),
    "new zealand": ("new zealand",),
    "brazil": ("brazil",),
    "mexico": ("mexico",),
    "argentina": ("argentina",),
    "chile": ("chile",),
    "colombia": ("colombia",),
    "peru": ("peru",),
    "costa rica": ("costa rica",),
    # broad regions behave like "a country that is not yours"
    "europe": ("europe", "emea"),
    "asia pacific": ("apac", "asia pacific", "asia-pacific"),
    "latin america": ("latam", "latin america"),
    "middle east": ("middle east",),
    "africa": ("africa",),
}

_ALIAS_TO_CANON: dict[str, str] = {}
for _canon, _aliases in _COUNTRIES.items():
    _ALIAS_TO_CANON[_canon] = _canon
    for _a in _aliases:
        _ALIAS_TO_CANON[_a] = _canon

# "new mexico" is a US state, not a country
_MASKS = re.compile(r"\bnew mexico\b|\bnorth america\b|\bjersey city\b|\bnew jersey\b", re.I)


def _alias_regex(alias: str) -> str:
    return r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])"


_DETECT = re.compile(
    "|".join(_alias_regex(a) for a in sorted(_ALIAS_TO_CANON, key=len, reverse=True)),
    re.I,
)


def canonical(name: str) -> str:
    """Canonical country key for ``name`` (unknown names stay as lowercase text)."""
    key = re.sub(r"\s+", " ", name.strip().lower())
    return _ALIAS_TO_CANON.get(key, key)


def countries_in(text: str) -> set[str]:
    """Canonical countries (and broad regions) named in ``text``."""
    masked = _MASKS.sub(" ", text or "")
    return {_ALIAS_TO_CANON[m.group(0).lower()] for m in _DETECT.finditer(masked)}


def allowed_keys(allow: Iterable[str]) -> set[str]:
    return {canonical(a) for a in allow if a and a.strip()}


def segment_location(location: str) -> list[str]:
    """Split a multi-location string ("A; B | C") into segments."""
    parts = [p.strip() for p in re.split(r"[;|]|\s/\s|\sor\s", location or "") if p.strip()]
    return parts or [location or ""]


def text_mentions(text: str, term: str) -> bool:
    """Whole-word, case-insensitive mention of ``term`` in ``text``."""
    if not term or not term.strip():
        return False
    return re.search(_alias_regex(term.strip().lower()), (text or "").lower()) is not None


def is_remote(location: str, remote_flag: Optional[bool] = None) -> bool:
    if remote_flag:
        return True
    return re.search(r"\b(?:remote|work from home|wfh|anywhere|distributed)\b", location or "", re.I) is not None
