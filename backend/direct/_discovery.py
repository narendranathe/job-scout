"""Tolerant module discovery shared by collectors / stages / commands.

Importing every module of a package and recording (not raising) failures keeps
one stream's broken file from taking down a sweep: the failure is surfaced in
run coverage ``errors`` instead.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from types import ModuleType
from typing import Union

log = logging.getLogger(__name__)


def instantiate_all(classes, errors: dict) -> list:
    """Instantiate each class; failures are recorded as
    ``errors["module.Class"] = "ExcType: message"`` and the class is skipped."""
    out = []
    for cls in classes:
        key = f"{cls.__module__}.{cls.__qualname__}"
        try:
            out.append(cls())
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - abstract class, raising __init__ ...
            errors[key] = f"{type(exc).__name__}: {exc}"
            log.warning("direct discovery: cannot instantiate %s: %s", key, exc)
        else:
            errors.pop(key, None)
    return out


def import_package_modules(package: Union[str, ModuleType], errors: dict) -> list[ModuleType]:
    """Import every non-underscore, non-``base`` submodule of ``package``.

    Failures are stored in ``errors[module_name] = "ExcType: message"``;
    successes clear a stale entry.  A package that cannot itself be imported is
    recorded under its own name.
    """
    name = package if isinstance(package, str) else package.__name__
    try:
        pkg = importlib.import_module(name) if isinstance(package, str) else package
    except (Exception, SystemExit) as exc:
        errors[name] = f"{type(exc).__name__}: {exc}"
        log.warning("direct discovery: cannot import package %s: %s", name, exc)
        return []
    errors.pop(name, None)
    modules: list[ModuleType] = []
    path = getattr(pkg, "__path__", None)
    if path is None:
        return modules
    for info in sorted(pkgutil.iter_modules(path), key=lambda i: i.name):
        if info.name.startswith("_") or info.name == "base":
            continue
        full = f"{name}.{info.name}"
        try:
            modules.append(importlib.import_module(full))
            errors.pop(full, None)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - tolerance is the point (a module may sys.exit())
            errors[full] = f"{type(exc).__name__}: {exc}"
            log.warning("direct discovery: skipping %s: %s", full, exc)
    return modules
