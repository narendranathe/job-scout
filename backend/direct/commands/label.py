"""label: record keep / maybe / skip for stored roles (input for ``calibrate``).

``python -m direct label`` walks the stored open roles that have no label yet, shows
title, company, location, first-seen age and reason codes, and appends your answer
to a gitignored local file (``backend/direct/labels.local.jsonl`` or
``$DIRECT_LABELS_PATH``).  Input comes from stdin, so it also works piped.  Resume
any time: labelled roles are skipped.  Keys: k/m/s, d (show the description),
u (undo), q (quit).
"""

from __future__ import annotations

import sys


def register(subparsers):
    p = subparsers.add_parser("label", help="label stored roles keep / maybe / skip (local file, for calibrate)")
    p.add_argument("--verdict", action="append", metavar="V", help="only roles with this verdict (repeatable)")
    p.add_argument("--company", metavar="NAME", help="only this company (exact name)")
    p.add_argument("--all", action="store_true", help="include roles that already have a label (relabel)")
    p.add_argument("--limit", type=int, metavar="N", help="stop after N roles")
    p.add_argument("--labels", metavar="PATH", help="labels file (default: $DIRECT_LABELS_PATH or backend/direct/labels.local.jsonl)")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.cli import open_db_from_args
    from direct.scoring import labels

    path = args.labels or labels.default_path()
    conn = open_db_from_args(args)
    try:
        labels.label_session(conn, path, sys.stdin, sys.stdout,
                             verdicts=[v.upper() for v in args.verdict] if args.verdict else None,
                             company=args.company, unlabelled=not args.all, limit=args.limit)
    finally:
        conn.close()
    return 0
