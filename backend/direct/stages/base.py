"""Stage ABC, StageContext, registry and discovery.

Reserved orders (lower runs first)::

    5   dedupe            10  knockouts_title    15  detail_fetch
    20  knockouts_desc    30  semantic            40  rerank

Contract
--------
* ``apply(ctx, roles)`` receives EVERY role seen this sweep as
  :class:`direct.models.PipelineRole` and must return the same set of roles
  (order irrelevant).  Stages never delete rows: to exclude a role set
  ``verdict = "KNOCKOUT"`` with a reason; a pipeline guard rejects a stage
  that returns a different set and records an error.
* A stage may set ``verdict`` / ``score`` / ``status`` / ``reasons`` /
  ``embedding`` / ``flags`` on roles and add ``cut_counts`` via ``ctx.cut``.
  Keys are ``"<stage>.<rule>"``.
* Every role starts a run ``UNSCORED``.  Roles a stage should skip (already
  ``pr.knocked_out``) are skipped by convention.  A role left ``UNSCORED`` at
  the end keeps the verdict stored by earlier runs.
* A stage whose model/runtime is missing calls ``ctx.degrade(name, reason)``
  and returns the roles unchanged (visible in coverage ``flags.degraded``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional, Type

from direct._discovery import import_package_modules, instantiate_all
from direct.models import PipelineRole

STAGE_ORDERS = {
    "dedupe": 5,
    "knockouts_title": 10,
    "detail_fetch": 15,
    "knockouts_desc": 20,
    "semantic": 30,
    "rerank": 40,
}


@dataclass
class StageContext:
    conn: Any
    candidate: Any
    client: Any
    now: datetime
    run_flags: dict = field(default_factory=dict)
    cut_counts: Counter = field(default_factory=Counter)
    targets: list = field(default_factory=list)
    mode: str = "full"
    degraded: list = field(default_factory=list)
    #: optional ``progress(stage, done, total)`` callback of the sweep (None for library callers)
    progress: Optional[Callable[..., None]] = None

    def tick(self, stage: str, done: int, total: int) -> None:
        """Report ``done`` of ``total`` units of ``stage`` (counts only); a no-op without a callback."""
        if self.progress is not None:
            self.progress(stage, done, total)

    def cut(self, stage: str, rule: str, n: int = 1) -> None:
        """Count ``n`` roles affected by ``<stage>.<rule>``."""
        self.cut_counts[f"{stage}.{rule}"] += n

    def degrade(self, component: str, reason: str) -> None:
        """Record that ``component`` ran degraded (model/runtime missing ...)."""
        entry = f"{component}: {reason}"
        if entry not in self.degraded:
            self.degraded.append(entry)


class Stage(ABC):
    name: str = ""
    order: int = 100

    def should_run(self, ctx: StageContext) -> bool:
        return True

    @abstractmethod
    def apply(self, ctx: StageContext, roles: list[PipelineRole]) -> list[PipelineRole]: ...


_REGISTRY: dict[str, Type[Stage]] = {}
IMPORT_ERRORS: dict[str, str] = {}


def register_stage(cls: Type[Stage]) -> Type[Stage]:
    """Class decorator.  The class must define ``name`` and ``order``."""
    if not cls.name:
        raise TypeError(f"{cls.__qualname__}: stages must define a non-empty 'name'")
    _REGISTRY[cls.name] = cls
    return cls


def registered_stages() -> dict[str, Type[Stage]]:
    return dict(_REGISTRY)


def clear_registry() -> None:
    _REGISTRY.clear()


def discovery_errors() -> dict[str, str]:
    return dict(IMPORT_ERRORS)


def discover_stages(package: str = "direct.stages") -> list[Stage]:
    """Import every module in ``package``; return stage instances sorted by
    ``(order, name)``.  Import errors are recorded, never raised."""
    import_package_modules(package, IMPORT_ERRORS)
    prefix = package + "."
    stages = instantiate_all([cls for cls in _REGISTRY.values() if cls.__module__.startswith(prefix)], IMPORT_ERRORS)
    return sorted(stages, key=lambda s: (s.order, s.name))
