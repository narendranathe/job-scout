"""``python -m direct <command>``.

Commands live in ``direct/commands/*.py``; each module exposes
``register(subparsers)`` which adds its parser(s) and sets
``parser.set_defaults(func=handler)`` where ``handler(args) -> int``.
Importing this module never touches the network or optional dependencies.
"""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Optional, Sequence

from direct import __version__
from direct._discovery import import_package_modules

log = logging.getLogger(__name__)

COMMAND_IMPORT_ERRORS: dict[str, str] = {}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m direct",
        description="JobScout Direct Sourcing: pull roles straight from employer ATS endpoints.",
    )
    parser.add_argument("--version", action="version", version=f"direct {__version__}")
    parser.add_argument("--db", metavar="PATH", help="SQLite DB path (default: $DIRECT_DB_PATH or backend/direct/direct.db)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    modules = import_package_modules("direct.commands", COMMAND_IMPORT_ERRORS)
    for mod in modules:
        register = getattr(mod, "register", None)
        if register is None:
            COMMAND_IMPORT_ERRORS[mod.__name__] = "AttributeError: module has no register(subparsers)"
            continue
        try:
            register(sub)
        except Exception as exc:  # noqa: BLE001 - one bad command must not hide the rest
            COMMAND_IMPORT_ERRORS[mod.__name__] = f"{type(exc).__name__}: {exc}"
    for name, sp in sub.choices.items():
        # accept the global options after the command too (`status --db x`).
        # --db and -v/--verbose are RESERVED; a command that declares them
        # itself keeps its own definition (and the CLI keeps working).
        for flags, kwargs in (
            (("--db",), {"metavar": "PATH"}),
            (("-v", "--verbose"), {"action": "store_true"}),
        ):
            clash = [f for f in flags if f in sp._option_string_actions]
            if clash:
                log.warning("direct cli: command %r defines reserved option %s; global option not added",
                            name, "/".join(clash))
                continue
            try:
                sp.add_argument(*flags, default=argparse.SUPPRESS, help=argparse.SUPPRESS, **kwargs)
            except argparse.ArgumentError as exc:  # pragma: no cover - defensive
                log.warning("direct cli: cannot add %s to command %r: %s", "/".join(flags), name, exc)
    if COMMAND_IMPORT_ERRORS:
        broken = "; ".join(f"{k} ({v})" for k, v in sorted(COMMAND_IMPORT_ERRORS.items()))
        parser.epilog = f"unavailable commands: {broken}"
    return parser


def open_db_from_args(args: argparse.Namespace):
    from direct import store

    return store.open_db(getattr(args, "db", None))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) is True else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 0
    return int(func(args) or 0)
