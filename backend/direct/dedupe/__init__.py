"""Dedupe helpers: canonical URL / id keys, the apply-registry and Notion
loaders, the ``applied_index`` table and the in-memory matcher.

The stage that uses them is ``direct.stages.dedupe`` (order 5).  Nothing here
touches the network; importing the package is cheap.
"""

from direct.dedupe.loaders import AppliedEntry, LoadResult
from direct.dedupe.notion import load_notion_snapshot
from direct.dedupe.registry import load_registry
from direct.dedupe.urlkeys import canonicalize_url, extract_ids, fuzzy_match, fuzzy_parts

__all__ = [
    "AppliedEntry",
    "LoadResult",
    "canonicalize_url",
    "extract_ids",
    "fuzzy_match",
    "fuzzy_parts",
    "load_notion_snapshot",
    "load_registry",
]
