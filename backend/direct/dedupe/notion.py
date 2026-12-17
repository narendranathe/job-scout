"""Loader for an exported snapshot of the Notion applications database.

Accepts a CSV export (Notion: database menu -> Export -> CSV), a JSON file of
flat rows, or the raw Notion API query result (``{"results": [{"properties":
...}]}``).  See :mod:`direct.dedupe.loaders` for field aliases and tolerance, and
``direct/dedupe/README.md`` for how to produce the snapshot.  The path comes
from ``notion_snapshot_path`` in the candidate config or ``--notion``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from direct.dedupe.loaders import LoadResult, load_file, parse_text

SOURCE = "notion"


def load_notion_snapshot(path: Union[str, Path]) -> LoadResult:
    """Read a Notion applications snapshot (JSON, JSON lines or CSV).  Never raises."""
    return load_file(path, SOURCE)


def parse_notion_snapshot(text: str, *, hint: str = "") -> LoadResult:
    """Same as :func:`load_notion_snapshot` for an in-memory document
    (``hint=".csv"`` forces CSV parsing)."""
    return parse_text(text, SOURCE, hint=hint)
