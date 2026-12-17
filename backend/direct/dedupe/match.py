"""In-memory key index used by the dedupe stage.

``Keys`` is everything the matcher knows about one posting; :class:`KeyIndex`
answers "which indexed records look like this posting, and why".  Hit kinds,
strongest first: ``url`` (same canonical URL), ``id`` (same stable ATS id),
``fuzzy`` / ``fuzzy_no_location`` (company + core title tokens + location).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Generic, Optional, TypeVar

from direct.dedupe.urlkeys import (
    FuzzyKey,
    canonicalize_url,
    fuzzy_match,
    fuzzy_parts,
    id_namespace,
    norm_company,
    role_id_keys,
)

T = TypeVar("T")

KIND_PRIORITY = {"url": 0, "id": 1, "fuzzy": 2, "fuzzy_no_location": 3}


@dataclass(frozen=True)
class Keys:
    canon: str = ""
    ids: tuple = ()
    fuzzy: Optional[FuzzyKey] = None
    company: str = ""  # normalized
    bare: tuple = ()  # loose id spellings ("r100001", "100001") for rows that only carry a job id


def _bare_variants(value: str) -> tuple:
    """``"R-100001"`` -> ``("r100001", "100001")``; ``"9000001"`` -> ``("9000001",)``."""
    flat = re.sub(r"[^a-z0-9]", "", str(value or "").lower())
    out = [flat] if flat else []
    digits = re.sub(r"^[a-z]+", "", flat)
    if digits and digits != flat and digits.isdigit():
        out.append(digits)
    return tuple(out)


def make_keys(url: str = "", company: str = "", title: str = "", location: str = "", ats: str = "",
              external_id: Optional[str] = None) -> Keys:
    fuzzy = fuzzy_parts(company, title, location) if company and title else None
    if fuzzy is not None and not fuzzy.usable:
        fuzzy = None
    ids = tuple(role_id_keys(url, company, ats, external_id))
    bare = [v for key in ids for v in _bare_variants(key.rsplit(":", 1)[-1])]
    if external_id not in (None, ""):
        bare += list(_bare_variants(str(external_id)))
    return Keys(canonicalize_url(url), ids, fuzzy, norm_company(company), tuple(dict.fromkeys(bare)))


def _bare_ok(entry: Keys, role: Keys, value: str) -> bool:
    """Loose id match guard: same employer when both are known; a row without an
    employer only matches a long numeric id (platform-wide unique, e.g. Greenhouse)."""
    if entry.company and role.company:
        return entry.company == role.company
    return value.isdigit() and len(value) >= 7 and bool(entry.bare) and entry.bare[0] == value


def _distinct_reqs(a: Keys, b: Keys) -> bool:
    """Both carry an id from the same ATS namespace but no id in common: two
    different requisitions that merely read alike (multi-headcount postings)."""
    if set(a.ids) & set(b.ids):
        return False
    return bool({id_namespace(k) for k in a.ids} & {id_namespace(k) for k in b.ids})


@dataclass
class Hit(Generic[T]):
    kind: str
    record: T


@dataclass
class KeyIndex(Generic[T]):
    by_canon: dict = field(default_factory=dict)
    by_id: dict = field(default_factory=dict)
    by_fuzzy: dict = field(default_factory=dict)  # (company, title tokens) -> [(keys, record)]
    by_bare: dict = field(default_factory=dict)  # loose id -> [(keys, record)]; only records added with bare_id
    size: int = 0

    def add(self, keys: Keys, record: T, *, bare_id: str = "") -> None:
        """Index ``record``.  ``bare_id`` (a registry / Notion row's own job id)
        is additionally indexed in its loose spellings."""
        self.size += 1
        for variant in _bare_variants(bare_id):
            self.by_bare.setdefault(variant, []).append((keys, record))
        if keys.canon:
            self.by_canon.setdefault(keys.canon, []).append((keys, record))
        for key in keys.ids:
            self.by_id.setdefault(key, []).append((keys, record))
        if keys.fuzzy is not None:
            self.by_fuzzy.setdefault((keys.fuzzy.company, keys.fuzzy.title), []).append((keys, record))

    def find(self, keys: Keys, *, exclude: Any = None) -> list[Hit]:
        """Every distinct record matching ``keys`` (strongest kind per record);
        ``exclude`` is a record to ignore (the posting itself)."""
        found: dict[int, Hit] = {}

        def offer(kind: str, record: Any) -> None:
            if record is exclude:
                return
            cur = found.get(id(record))
            if cur is None or KIND_PRIORITY[kind] < KIND_PRIORITY[cur.kind]:
                found[id(record)] = Hit(kind, record)

        if keys.canon:
            for _, rec in self.by_canon.get(keys.canon, ()):
                offer("url", rec)
        for key in keys.ids:
            for _, rec in self.by_id.get(key, ()):
                offer("id", rec)
        for variant in keys.bare:
            for other_keys, rec in self.by_bare.get(variant, ()):
                if _bare_ok(other_keys, keys, variant):
                    offer("id", rec)
        if keys.fuzzy is not None:
            for other_keys, rec in self.by_fuzzy.get((keys.fuzzy.company, keys.fuzzy.title), ()):
                if _distinct_reqs(keys, other_keys):
                    continue
                kind = fuzzy_match(keys.fuzzy, other_keys.fuzzy)
                if kind:
                    offer(kind, rec)
        return sorted(found.values(), key=lambda h: KIND_PRIORITY[h.kind])
