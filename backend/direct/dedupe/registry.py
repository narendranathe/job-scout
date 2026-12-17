"""Loader for the apply ``registry.json`` (the list of jobs already applied to).

The file's exact shape is unknown, so everything is tolerated; see
:mod:`direct.dedupe.loaders` for the accepted shapes and field aliases.  Rows
that cannot be used are skipped and counted, never fatal.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from direct.dedupe.loaders import LoadResult, load_file, parse_text

SOURCE = "registry"


def load_registry(path: Union[str, Path]) -> LoadResult:
    """Read ``registry.json`` (list / dict-keyed / ``{"applications": [...]}`` /
    ``{"entries": [...]}`` / JSON lines / CSV).  Never raises."""
    return load_file(path, SOURCE)


def parse_registry(text: str) -> LoadResult:
    """Same as :func:`load_registry` for an in-memory document."""
    return parse_text(text, SOURCE)
