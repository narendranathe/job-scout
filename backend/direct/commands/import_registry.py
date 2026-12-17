"""import-registry: build / refresh the local ``applied_index`` table.

``python -m direct import-registry --registry <registry.json> --notion <snapshot>``

Reads the apply registry and / or the Notion applications snapshot (tolerant of
many shapes, see ``direct/dedupe/README.md``) and replaces the rows of each given
source in ``applied_index``.  Without options the paths come from
``registry_path`` / ``notion_snapshot_path`` in the candidate config.  Only
counts are printed: no path, URL, company or title ever reaches stdout / logs.

Exit codes: 0 imported (rows that could not be used are only counted), 2 nothing
to import or a file that is missing / unparseable (that source is left as it was).
"""

from __future__ import annotations

import json


def register(subparsers):
    p = subparsers.add_parser(
        "import-registry",
        help="import the apply registry.json and/or a Notion applications snapshot into applied_index",
    )
    p.add_argument("--registry", metavar="PATH", help="apply registry.json (default: registry_path from the candidate config)")
    p.add_argument("--notion", metavar="PATH",
                   help="Notion applications snapshot, JSON or CSV (default: notion_snapshot_path from the candidate config)")
    p.add_argument("--dry-run", action="store_true", help="parse and report, write nothing")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run)


def _config_paths() -> dict:
    from direct.config import ConfigError, load_candidate

    try:
        cand = load_candidate()
    except ConfigError:
        return {}
    return {"registry": cand.registry_path, "notion": cand.notion_snapshot_path}


def run(args) -> int:
    from direct import store
    from direct.dedupe import index as applied_index
    from direct.dedupe.loaders import load_file

    requested = {"registry": getattr(args, "registry", None), "notion": getattr(args, "notion", None)}
    from_config = False
    if not any(requested.values()):
        requested = {k: v for k, v in _config_paths().items() if v}
        from_config = True
    if not requested:
        print("nothing to import: pass --registry and/or --notion, or set registry_path / "
              "notion_snapshot_path in the candidate config")
        return 2

    conn = None if args.dry_run else _open(args)
    report: dict = {"sources": {}, "dry_run": bool(args.dry_run), "from_config": from_config}
    code = 0
    for source, path in requested.items():
        if not path:
            continue
        result = load_file(path, source)
        info = {"rows": result.rows, "entries": len(result.entries), "skipped": result.skipped,
                "shape": result.shape, "written": 0}
        if not result.ok:
            info["error"] = result.error
            code = 2
        elif result.rows and not result.entries:
            info["error"] = "no usable rows (need a url, an id or company + title per row)"
            code = 2
        elif conn is not None:
            info["written"] = applied_index.replace_source(conn, source, result.entries, store.now_iso())
            if from_config:  # the sweep re-imports a configured file only when its fingerprint changes
                applied_index.store_fingerprint(conn, source, applied_index.file_fingerprint(path))
        report["sources"][source] = info
    if conn is not None:
        report["index"] = applied_index.count_entries(conn)
        conn.close()
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return code
    for source, info in report["sources"].items():
        if "error" in info:
            print(f"{source:<9}: FAILED - {info['error']} (index left unchanged)")
            continue
        verb = "would import" if args.dry_run else "imported"
        print(f"{source:<9}: {verb} {info['entries']} entries from {info['rows']} rows "
              f"(shape={info['shape'] or 'empty'}, skipped={info['skipped']})")
    if "index" in report:
        print("index    : " + (", ".join(f"{k}={v}" for k, v in sorted(report["index"].items())) or "empty"))
    return code


def _open(args):
    from direct.cli import open_db_from_args

    return open_db_from_args(args)
