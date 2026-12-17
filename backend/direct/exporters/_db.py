"""Read-only database access shared by the exporters and the Flask routes."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Optional, Union

from direct.store import db_path_from_env


def resolve_db_path(path: Union[str, os.PathLike, None] = None) -> Path:
    return Path(path) if path is not None else db_path_from_env()


def open_readonly(path: Union[str, os.PathLike, None] = None) -> Optional[sqlite3.Connection]:
    """Open an existing DB read-only; ``None`` when the file does not exist.

    Unlike :func:`direct.store.open_db` this never creates the file or runs
    schema migrations, so a public GET can never mutate (or conjure) a DB.
    """
    target = resolve_db_path(path)
    if not target.is_file():
        return None
    uri = f"file:{target.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()
    return row is not None


def loads(text: Any, default: Any) -> Any:
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def clip(text: Any, limit: int) -> str:
    """Collapse whitespace and clip to ``limit`` characters (with an ellipsis)."""
    out = " ".join(str(text if text is not None else "").split())
    if limit <= 0:
        return ""
    return out if len(out) <= limit else out[: max(limit - 3, 0)] + "..."


def safe_url(value: Any) -> Optional[str]:
    """Only http(s) URLs may reach the dashboard (it renders them as links)."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text.lower().startswith(("http://", "https://")) else None
