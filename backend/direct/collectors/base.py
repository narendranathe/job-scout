"""Collector ABC, registry and discovery.

Several collectors for ONE ats name (ordered fallbacks)
-------------------------------------------------------
``@register_collector("workday", order=0)`` and
``@register_collector("workday", order=10)`` may coexist.  The pipeline tries
them in ascending ``order`` (ties by class name) and stops at the first one
whose coverage status is NOT in :data:`FALLBACK_STATUSES` (``unsupported``,
``error``, ``timeout``).  It never falls through after ``blocked``,
``rate_limited``, ``robots_disallowed``, ``restricted``, ``not_found`` or
``tenant_migrated``: a second collector must not be used to get around a
refusal (R2), and the other statuses are alarms for a human, not retries.
Every collector tried leaves a note in ``CoverageEntry.detail``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional, Type

from direct._discovery import import_package_modules, instantiate_all
from direct.models import CoverageEntry, NormalizedRole, Target

#: Coverage statuses after which the next collector for the same ats is tried.
FALLBACK_STATUSES = frozenset({"unsupported", "error", "timeout"})


@dataclass
class CollectContext:
    """Per-call context handed to ``Collector.collect``."""

    now: datetime
    mode: str = "full"  # "full" | "fast"
    previous_count: Optional[int] = None  # roles seen for this target in the last run
    flags: dict = field(default_factory=dict)
    #: The run's :class:`direct.config.Candidate` (``None`` when a caller builds a
    #: context by hand).  Read-only for collectors; use it for lane titles etc.
    candidate: Any = None


@dataclass
class CollectResult:
    roles: list[NormalizedRole]
    coverage: CoverageEntry


class Collector(ABC):
    """Fetch and normalize one target.

    ``collect`` must: use only ``client`` for I/O (never ``requests`` directly),
    always return a ``CollectResult`` (never raise for expected failures -
    translate ``HttpResult`` flags to a coverage status), and leave counting
    (``requests``, ``duration_ms``, ``previous_count``) to the pipeline.
    """

    ats: str = ""  # set by @register_collector
    order: int = 0

    @abstractmethod
    def collect(self, target: Target, client, ctx: CollectContext) -> CollectResult: ...


_REGISTRY: dict[str, list[Type[Collector]]] = {}
IMPORT_ERRORS: dict[str, str] = {}


def register_collector(ats: str, order: int = 0):
    """Class decorator registering a collector for ``ats``."""

    def deco(cls: Type[Collector]) -> Type[Collector]:
        cls.ats = ats
        cls.order = order
        bucket = _REGISTRY.setdefault(ats, [])
        bucket[:] = [c for c in bucket if (c.__module__, c.__qualname__) != (cls.__module__, cls.__qualname__)]
        bucket.append(cls)
        bucket.sort(key=lambda c: (c.order, c.__name__))
        return cls

    return deco


def registered_collectors() -> dict[str, list[Type[Collector]]]:
    return {k: list(v) for k, v in _REGISTRY.items()}


def clear_registry(ats: Optional[str] = None) -> None:
    """Test helper: forget registrations (all, or one ats)."""
    if ats is None:
        _REGISTRY.clear()
    else:
        _REGISTRY.pop(ats, None)


def discovery_errors() -> dict[str, str]:
    return dict(IMPORT_ERRORS)


def discover_collectors(package: str = "direct.collectors") -> dict[str, list[Collector]]:
    """Import every module in ``package`` and return ``{ats: [instances]}``.

    Import AND instantiation errors (abstract class, raising ``__init__``,
    ``sys.exit()`` at import) never propagate: see :func:`discovery_errors`.  Only
    collectors defined inside ``package`` are returned.
    """
    import_package_modules(package, IMPORT_ERRORS)
    prefix = package + "."
    out: dict[str, list[Collector]] = {}
    for ats, classes in _REGISTRY.items():
        inst = instantiate_all([c for c in classes if c.__module__.startswith(prefix)], IMPORT_ERRORS)
        if inst:
            out[ats] = inst
    return out


def make_coverage(target: Target, status: str, **kw) -> CoverageEntry:
    """Convenience: ``CoverageEntry`` pre-filled with the target's identity."""
    return CoverageEntry(company=target.company, ats=target.ats, status=status, **kw)
