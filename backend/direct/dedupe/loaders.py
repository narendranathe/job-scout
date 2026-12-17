"""Tolerant loading of "jobs I already handled" lists (shared by registry + Notion).

The real files are produced elsewhere and their exact shape is not known, so the
parser accepts every reasonable one and never raises on a bad *row*:

* JSON list of objects;  JSON-lines;  CSV (header row)
* JSON object keyed by url or id (``{"https://...": {...}}``, ``{"id": "applied"}``)
* JSON object wrapping a list under ``applications`` / ``entries`` / ``jobs`` /
  ``items`` / ``records`` / ``rows`` / ``roles`` / ``results`` / ``data`` / ``pages``
* Notion API rows (``{"properties": {"Company": {"type": "title", ...}}}``)

Field names are matched case-insensitively with ``-``/space/``_`` treated alike:
``url|apply_url|job_url|link``, ``company|employer``, ``title|role|position``,
``id|job_id|req_id``, ``status|state|stage``, ``date|applied_at``,
``location|city|office``.  Unknown fields are ignored and NEVER copied
anywhere: an :class:`AppliedEntry` carries only the minimal fields below.

A row that is not an object, or yields neither a url, an id nor a company +
title pair, is skipped and counted (``LoadResult.skipped``).  An unreadable /
unparseable file yields ``LoadResult.error`` (a message without file content or
path), never an exception.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union

MAX_BYTES = 25 * 1024 * 1024

#: statuses that mean "I only bookmarked it": such rows are indexed but do not
#: hide a posting (``handled`` False)
PASSIVE_STATUSES = frozenset(
    {"saved", "wishlist", "wish list", "todo", "to do", "to apply", "to-apply", "interested", "bookmarked",
     "bookmark", "backlog", "considering", "idea", "watching", "queued"}
)

_FIELD_ALIASES = {
    "url": ("url", "apply_url", "application_url", "job_url", "job_link", "link", "href", "posting_url",
            "posting", "careers_url", "job_posting", "jd_url"),
    "company": ("company", "employer", "company_name", "organization", "organisation", "org"),
    "title": ("title", "role", "position", "job_title", "job", "role_title", "position_title"),
    "id": ("id", "job_id", "req_id", "requisition_id", "requisition", "external_id", "jid", "gh_jid", "job_number"),
    "status": ("status", "state", "stage", "application_status", "outcome"),
    "date": ("date", "applied_at", "applied_on", "date_applied", "applied", "applied_date", "created_at",
             "created", "updated_at"),
    "location": ("location", "city", "office", "locations", "job_location"),
}
_ALIAS_TO_FIELD = {alias: fld for fld, aliases in _FIELD_ALIASES.items() for alias in aliases}

_CONTAINER_KEYS = ("applications", "entries", "jobs", "items", "records", "rows", "roles", "results", "data",
                   "pages", "applied", "history", "registry")
_META_KEYS = frozenset({"version", "schema", "schema_version", "meta", "metadata", "updated_at", "generated_at",
                        "count", "total", "next_cursor", "has_more", "object", "type", "exported_at", "comment",
                        "_comment", "description", "name"})


@dataclass
class AppliedEntry:
    """One handled job.  Minimal on purpose: no raw row is ever kept."""

    source: str  # "registry" | "notion"
    ref: str  # pointer into the source ("row 12", or the dict key) - never content
    url: str = ""
    company: str = ""
    title: str = ""
    location: str = ""
    external_id: str = ""
    status: str = ""
    date: str = ""

    @property
    def handled(self) -> bool:
        return self.status.strip().lower() not in PASSIVE_STATUSES


@dataclass
class LoadResult:
    entries: list = field(default_factory=list)
    rows: int = 0  # rows looked at
    skipped: int = 0  # rows that yielded nothing usable
    shape: str = ""  # which of the accepted shapes matched
    error: str = ""  # whole-file problem (message only)

    @property
    def ok(self) -> bool:
        return not self.error

    def summary(self) -> str:
        if self.error:
            return f"error: {self.error}"
        return f"{len(self.entries)} entries (shape={self.shape or 'empty'}, rows={self.rows}, skipped={self.skipped})"


# --------------------------------------------------------------------------- #
# Row -> entry
# --------------------------------------------------------------------------- #


def _norm_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")


def _text(value: Any, depth: int = 0) -> str:
    """Best-effort string for a scalar / Notion rich value; "" for anything else."""
    if value is None or isinstance(value, bool) or depth > 4:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(int(value)) if float(value).is_integer() else str(value)
    if isinstance(value, list):
        return ", ".join(t for t in (_text(v, depth + 1) for v in value) if t)
    if isinstance(value, Mapping):
        for key in ("plain_text", "name", "start", "url", "email", "content", "text", "title", "rich_text", "value"):
            if key in value:
                out = _text(value[key], depth + 1)
                if out:
                    return out
    return ""


def _flatten_notion(row: Mapping) -> Optional[dict]:
    """Notion API page -> flat ``{property name: text}`` (None when not one)."""
    props = row.get("properties")
    if not isinstance(props, Mapping):
        return None
    flat: dict[str, Any] = {}
    for name, prop in props.items():
        if isinstance(prop, Mapping) and "type" in prop:
            flat[name] = _text(prop.get(prop["type"]))
        else:
            flat[name] = _text(prop)
    return flat  # note: the page-level "url" of a Notion page is NOT the job url and is ignored


def _looks_like_url(text: str) -> bool:
    return bool(re.match(r"^(?:https?://|www\.)", text.strip(), re.I))


def entry_from_row(row: Any, source: str, ref: str, key_hint: Optional[str] = None) -> Optional[AppliedEntry]:
    """Map one row to an :class:`AppliedEntry`; None when nothing usable."""
    if isinstance(row, str) and key_hint is not None:
        row = {"status": row}  # {"<url or id>": "applied"}
    if not isinstance(row, Mapping):
        return None
    flat = _flatten_notion(row) or row
    values: dict[str, str] = {}
    for raw_key, raw_val in flat.items():
        fld = _ALIAS_TO_FIELD.get(_norm_key(raw_key))
        if fld and fld not in values:
            text = _text(raw_val)
            if text:
                values[fld] = text
    # Notion's default title column is called "Name": it is the company OR the role
    named = ""
    for raw_key, raw_val in flat.items():
        if _norm_key(raw_key) == "name":
            named = _text(raw_val)
            break
    if named:
        if "title" not in values and "company" not in values:
            values["title"] = named
        elif "company" not in values and "title" in values:
            values["company"] = named
        elif "title" not in values and "company" in values and named != values["company"]:
            values["title"] = named
    if key_hint:
        if _looks_like_url(key_hint):
            values.setdefault("url", key_hint)
        else:
            values.setdefault("id", key_hint)
    url = values.get("url", "")
    if url and not _looks_like_url(url) and "." not in url:
        url = ""  # "n/a", "applied via referral" ...
    entry = AppliedEntry(
        source=source,
        ref=ref,
        url=url,
        company=values.get("company", ""),
        title=values.get("title", ""),
        location=values.get("location", ""),
        external_id=values.get("id", ""),
        status=values.get("status", ""),
        date=values.get("date", ""),
    )
    if entry.url or entry.external_id or (entry.company and entry.title):
        return entry
    return None


# --------------------------------------------------------------------------- #
# Whole-document shapes
# --------------------------------------------------------------------------- #


def _row_like(d: Mapping) -> bool:
    return any(_ALIAS_TO_FIELD.get(_norm_key(k)) in ("url", "company", "title") for k in d)


def _iter_rows(doc: Any, label: str) -> tuple[str, list]:
    """``(shape, [(ref, key_hint, row)])`` for a parsed JSON document."""
    if isinstance(doc, list):
        return "list", [(f"row {i + 1}", None, r) for i, r in enumerate(doc)]
    if not isinstance(doc, Mapping):
        return "unknown", [("row 1", None, doc)]
    if _row_like(doc) or isinstance(doc.get("properties"), Mapping):
        return "single", [("row 1", None, doc)]
    rows: list = []
    shapes: list[str] = []
    for key in _CONTAINER_KEYS:
        if key in doc and isinstance(doc[key], list):
            shapes.append(key)
            rows.extend((f"{key}[{i + 1}]", None, r) for i, r in enumerate(doc[key]))
    if shapes:
        return "+".join(shapes) if len(shapes) > 1 else shapes[0], rows
    for key in _CONTAINER_KEYS:
        inner = doc.get(key)
        if isinstance(inner, Mapping) and inner:
            shape, rows = _iter_rows(inner, label)
            return f"{key}>{shape}", rows
    # keyed by url or id
    for key, value in doc.items():
        if _norm_key(key) in _META_KEYS and not isinstance(value, Mapping):
            continue
        rows.append((f"key {len(rows) + 1}", str(key), value))
    return "keyed", rows


def _parse_json_text(text: str) -> tuple[Optional[Any], str]:
    """``(document, jsonl_marker)``: whole-file JSON, else JSON lines."""
    try:
        return json.loads(text), ""
    except (ValueError, RecursionError):
        pass
    docs, bad = [], 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            docs.append(json.loads(line))
        except (ValueError, RecursionError):
            bad += 1
    if docs:
        # keep unparseable lines countable as skipped rows
        return docs + [None] * bad, "jsonl"
    return None, ""


def _read_csv(text: str, source: str) -> LoadResult:
    result = LoadResult(shape="csv")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    try:
        for i, row in enumerate(reader):
            result.rows += 1
            entry = entry_from_row({k: v for k, v in row.items() if k is not None}, source, f"row {i + 1}")
            if entry is None:
                result.skipped += 1
            else:
                result.entries.append(entry)
    except csv.Error as exc:
        result.error = f"CSV could not be parsed ({type(exc).__name__})"
    return result


def parse_text(text: str, source: str, *, hint: str = "") -> LoadResult:
    """Parse the content of a snapshot (``hint`` = file suffix such as ``.csv``)."""
    body = text.lstrip("\ufeff").lstrip()
    if not body:
        return LoadResult(shape="empty")
    if hint.lower() == ".csv" or (not body.startswith(("[", "{")) and "," in body.split("\n", 1)[0]):
        return _read_csv(text, source)
    doc, marker = _parse_json_text(body)
    if doc is None:
        return LoadResult(error="not valid JSON, JSON lines or CSV")
    if marker == "jsonl":
        shape, rows = "jsonl", [(f"line {i + 1}", None, r) for i, r in enumerate(doc)]
    else:
        try:
            shape, rows = _iter_rows(doc, source)
        except RecursionError:
            return LoadResult(error="not valid JSON, JSON lines or CSV")
    result = LoadResult(shape=shape)
    for ref, key_hint, row in rows:
        result.rows += 1
        try:
            entry = entry_from_row(row, source, ref, key_hint)
        except Exception:  # noqa: BLE001 - one weird row must never abort the import
            entry = None
        if entry is None:
            result.skipped += 1
        else:
            result.entries.append(entry)
    return result


def load_file(path: Union[str, Path], source: str) -> LoadResult:
    """Read + parse ``path``.  Never raises; problems land in ``LoadResult.error``."""
    p = Path(path).expanduser()
    try:
        if p.stat().st_size > MAX_BYTES:
            return LoadResult(error="file is larger than the 25 MB import limit")
        text = p.read_text("utf-8")
    except FileNotFoundError:
        return LoadResult(error="file not found")
    except UnicodeDecodeError:
        return LoadResult(error="file is not UTF-8 text")
    except MemoryError:
        return LoadResult(error="file is too large to read")
    except OSError as exc:
        return LoadResult(error=f"file could not be read ({type(exc).__name__})")
    try:
        return parse_text(text, source, hint=p.suffix)
    except (RecursionError, MemoryError):
        return LoadResult(error="file could not be parsed (too deeply nested or too large)")


def iter_entries(results: Iterable[LoadResult]) -> list:
    out: list = []
    for r in results:
        out.extend(r.entries)
    return out
