"""Run the real stage chain in-process on a throw-away database.

The chain is ``dedupe -> knockouts_title -> knockouts_desc -> semantic`` with the
deterministic ``HashEmbedder`` (``rerank`` and ``detail_fetch`` need an LLM /
the network and are out of scope).  Roles reach the pipeline through a scripted
collector, so no request is ever made.  A stage module that does not exist yet
(stream 03 still being built) raises :class:`MissingStageError` naming it.
"""

from __future__ import annotations

import csv
import importlib
import json
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from direct import store
from direct.collectors.base import CollectResult, Collector
from direct.evalkit.golden import AppliedRow, Case, Golden
from direct.evalkit.synthetic import eval_candidate
from direct.models import CoverageEntry, NormalizedRole, Target

ATS = "evalhub"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)

#: stage name -> (module, class) in the order the chain runs them
CHAIN = (
    ("dedupe", "direct.stages.dedupe", "DedupeStage"),
    ("knockouts_title", "direct.stages.knockouts", "KnockoutsTitleStage"),
    ("knockouts_desc", "direct.stages.knockouts", "KnockoutsDescStage"),
    ("semantic", "direct.stages.semantic", "SemanticStage"),
)


class MissingStageError(RuntimeError):
    """A stage of the chain cannot be imported.  ``stage`` names it."""

    def __init__(self, stage: str, detail: str = "") -> None:
        self.stage = stage
        super().__init__(f"stage {stage!r} is not available" + (f" ({detail})" if detail else ""))


def build_chain(names: Optional[Sequence[str]] = None) -> list:
    """Fresh instances of the chain stages (``names`` restricts / orders them)."""
    wanted = list(names) if names is not None else [n for n, _, _ in CHAIN]
    spec = {n: (m, c) for n, m, c in CHAIN}
    out = []
    for name in wanted:
        module, cls = spec[name]
        try:
            out.append(getattr(importlib.import_module(module), cls)())
        except (ImportError, AttributeError) as exc:
            raise MissingStageError(name, type(exc).__name__) from None
    return out


def missing_stages() -> list[str]:
    """Names of chain stages that cannot be imported right now."""
    missing = []
    for name, module, cls in CHAIN:
        try:
            getattr(importlib.import_module(module), cls)
        except (ImportError, AttributeError):
            missing.append(name)
    return missing


class ScriptedCollector(Collector):
    """Serves the roles of one target from memory.  Deliberately NOT registered."""

    ats = ATS
    order = 0

    def __init__(self, roles: Iterable[NormalizedRole], status: str = "ok") -> None:
        self.by_company: dict[str, list] = {}
        for r in roles:
            self.by_company.setdefault(r.company, []).append(r)
        self.status = status

    def collect(self, target: Target, client, ctx) -> CollectResult:
        roles = [] if self.status != "ok" else list(self.by_company.get(target.company, ()))
        status = self.status if self.status != "ok" else ("ok" if roles else "empty")
        return CollectResult(roles, CoverageEntry(target.company, target.ats, status, count=len(roles)))


def role_from_case(case: Case, *, thin: bool = False) -> NormalizedRole:
    """A fresh :class:`NormalizedRole` for ``case`` (``thin`` mimics a list
    endpoint that omits the description and compensation)."""
    extra = {"comp_currency": case.comp_currency} if case.comp_currency and not thin else {}
    return NormalizedRole(
        url=case.url, company=case.company, title=case.title, location=case.location, ats=ATS,
        description="" if thin else case.description,
        comp_min=None if thin else case.comp_min, comp_max=None if thin else case.comp_max,
        external_id=None, extra=extra,
    )


def make_client(tmp: Path):
    from direct.http import PoliteClient
    from direct.testing import FakeClock, FakeTransport

    return PoliteClient(FakeTransport(), FakeClock(), cache_dir=tmp / "http-cache")


def at(days: float = 0.0) -> datetime:
    return T0 + timedelta(days=days)


def sweep(conn, roles: Sequence[NormalizedRole], when: datetime, candidate, client, stages: Sequence,
          *, status: str = "ok", run_flags: Optional[Mapping] = None, companies: Optional[Iterable[str]] = None):
    """One ``run_sweep`` over ``roles`` (one target per company).  ``companies``
    adds targets for companies that currently have no roles (so an absence is
    observed and counted)."""
    from direct.pipeline import run_sweep

    names = sorted({r.company for r in roles} | set(companies or ()))
    targets = [Target(name, ATS, tier=1) for name in names]
    collector = ScriptedCollector(roles, status)
    return run_sweep(conn, targets, {ATS: [collector]}, stages, client, candidate, when, "full",
                     run_flags=dict(run_flags or {}))


# --------------------------------------------------------------------------- #
# Synthetic registry / Notion files written through the real loaders
# --------------------------------------------------------------------------- #


def write_applied_files(rows: Sequence[AppliedRow], directory: Path) -> dict:
    """Write the synthetic applied entries as ``registry.json`` (shape
    ``{"applications": [...]}`` with ``apply_url`` / ``employer`` / ``role`` field
    names) and ``notion.csv`` (a Notion-style export).  Returns the paths."""
    paths: dict[str, Path] = {}
    reg = [r for r in rows if r.source == "registry"]
    nt = [r for r in rows if r.source == "notion"]
    if reg:
        paths["registry"] = directory / "registry.json"
        paths["registry"].write_text(json.dumps({"applications": [
            {"apply_url": r.url, "employer": r.company, "role": r.title, "location": r.location,
             "status": "applied", "internal_note": "ignored"} for r in reg]}), "utf-8")
    if nt:
        paths["notion"] = directory / "notion.csv"
        with open(paths["notion"], "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Name", "Role", "URL", "Status", "Applied"])
            for r in nt:
                w.writerow([r.company, r.title, r.url, "Applied", "2026-11-30"])
    return paths


def import_applied(conn, paths: Mapping[str, Path], now: Any = None) -> dict:
    """Import the files with the same code ``import-registry`` uses."""
    from direct.dedupe import index as applied_index
    from direct.dedupe.loaders import load_file

    counts = {}
    for source, path in paths.items():
        result = load_file(path, source)
        counts[source] = applied_index.replace_source(conn, source, result.entries, now or at(0))
    return counts


@dataclass
class Simulation:
    """Outcome of the standard three-sweep simulation over a golden set."""

    conn: Any
    cases: list
    first: dict = field(default_factory=dict)  # case id -> row after sweep A
    second: dict = field(default_factory=dict)  # case id -> row after sweep B (wave 0 + wave 1)
    third: dict = field(default_factory=dict)  # case id -> row after the "thin list" sweep C
    final: dict = field(default_factory=dict)
    sweeps: list = field(default_factory=list)
    imported: dict = field(default_factory=dict)
    first_seen_error: str = ""


def _rows(conn, cases: Sequence[Case]) -> dict:
    return {c.id: store.get_role(conn, c.url) for c in cases}


def run_simulation(golden: Golden, tmp: Path, *, candidate=None, stages: Optional[Sequence] = None,
                   run_flags: Optional[Mapping] = None) -> Simulation:
    """Sweep A (wave 0, day 0) -> sweep B (waves 0+1, day 1) -> sweep C (all roles
    again as thin list-endpoint rows, day 2).  The applied entries are imported
    before sweep A."""
    candidate = candidate or eval_candidate()
    stages = list(stages) if stages is not None else build_chain()
    conn = store.open_db(tmp / "eval.db")
    client = make_client(tmp)
    sim = Simulation(conn=conn, cases=list(golden.cases))
    sim.imported = import_applied(conn, write_applied_files(golden.applied, tmp), at(0))
    wave0 = [c for c in golden.cases if c.wave == 0]
    sim.sweeps.append(sweep(conn, [role_from_case(c) for c in wave0], at(0), candidate, client, stages,
                            run_flags=run_flags))
    sim.first = _rows(conn, wave0)
    sim.first.update({c.id: None for c in golden.cases if c.wave == 1})
    sim.sweeps.append(sweep(conn, [role_from_case(c) for c in golden.cases], at(1), candidate, client, stages,
                            run_flags=run_flags))
    sim.second = _rows(conn, golden.cases)
    sim.sweeps.append(sweep(conn, [role_from_case(c, thin=True) for c in golden.cases], at(2), candidate, client,
                            stages, run_flags=run_flags))
    sim.third = _rows(conn, golden.cases)
    sim.final = sim.second
    return sim


def new_workdir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix="direct-eval-")
