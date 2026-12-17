"""init: create candidate.local.json interactively (hidden prompts, mode 0600, nothing echoed back).

``python -m direct init [--out PATH] [--force]``

The questions, validation and file handling live in :mod:`direct.safe.init_profile`.
Exit codes: 0 written, 1 refused or invalid (nothing written), 130 interrupted.
"""

from __future__ import annotations


def register(subparsers):
    p = subparsers.add_parser("init", help="create candidate.local.json interactively (no values echoed, mode 0600)")
    p.add_argument("--out", metavar="PATH", help="destination (default: backend/direct/candidate.local.json)")
    p.add_argument("--force", action="store_true", help="replace an existing file")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.safe import init_profile

    return init_profile.run_init(getattr(args, "out", None), reader=init_profile.default_reader(), force=bool(args.force))
