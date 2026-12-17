"""Invariants of the funnel, checked end to end over real sweeps.

Every check returns an :class:`InvariantResult`.  They run the same stage chain
as the golden metrics on throw-away databases and never touch the network.

* ``first_seen_at_immutable``   set once, identical after later sweeps; the DB
  trigger also rejects a direct UPDATE
* ``verdicts_stable``           wave-0 verdict / score / status identical after the
  second sweep (a later arrival never changes an earlier verdict)
* ``thin_sweep_stable``         a re-collect that omits descriptions and
  compensation (a list endpoint) keeps every verdict and status
* ``no_role_deleted``           every case is still stored after three sweeps
* ``lane_titles_never_silent``  a lane-title role always has a verdict; a knockout
  always carries a KO_ reason
* ``dedupe_hides_never_deletes`` duplicates keep their verdict, are skipped, not removed
* ``closed_roles``              absent roles close only after consecutive ok
  absences, a failed collector closes nothing, a closed role stays closed, never
  counts as the "earlier copy", and a hidden duplicate resurfaces when its
  original closes
* ``content_hash``              identical content -> identical hash, noise
  normalized, any real change -> new hash
* ``embedding_cache``           an unchanged role is not re-embedded, a changed
  description is
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from direct import store
from direct.evalkit import simulate as S
from direct.evalkit.metrics import observed_rules
from direct.evalkit.synthetic import eval_candidate
from direct.models import NormalizedRole, compute_content_hash, iso_utc


@dataclass
class InvariantResult:
    name: str
    passed: bool
    detail: str = ""
    known: tuple = ()  # case ids excluded because of a documented defect elsewhere

    def to_dict(self) -> dict:
        return {"name": self.name, "passed": self.passed, "detail": self.detail, "known_issues": list(self.known)}


def _result(name: str, problems: Sequence[str], ok_detail: str, known: Sequence[str] = ()) -> InvariantResult:
    if problems:
        return InvariantResult(name, False, "; ".join(problems[:6]) + (f" (+{len(problems) - 6} more)" if len(problems) > 6 else ""),
                               tuple(known))
    return InvariantResult(name, True, ok_detail, tuple(known))


# --------------------------------------------------------------------------- #
# Checks over the golden simulation
# --------------------------------------------------------------------------- #


def first_seen_immutable(sim: S.Simulation) -> InvariantResult:
    want = {0: iso_utc(S.at(0)), 1: iso_utc(S.at(1))}
    problems = []
    for case in sim.cases:
        for label, rows in (("second", sim.second), ("third", sim.third)):
            row = rows.get(case.id)
            if row is None:
                problems.append(f"{case.id} missing after the {label} sweep")
            elif row["first_seen_at"] != want[case.wave]:
                problems.append(f"{case.id} first_seen_at changed after the {label} sweep")
    probe = sim.cases[0].url if sim.cases else None
    if probe:
        try:
            sim.conn.execute("UPDATE roles SET first_seen_at = ? WHERE url = ?", ("2000-01-01T00:00:00Z", probe))
            problems.append("a direct UPDATE of first_seen_at was accepted")
        except sqlite3.Error:
            pass
    return _result("first_seen_at_immutable", problems, f"{len(sim.cases)} roles, 3 sweeps, trigger enforced")


def _key(row) -> tuple:
    return (row["verdict"], None if row["score"] is None else round(row["score"], 4), row["status"])


def verdicts_stable(sim: S.Simulation) -> InvariantResult:
    problems = []
    checked = 0
    for case in sim.cases:
        before = sim.first.get(case.id)
        if before is None:
            continue
        checked += 1
        if _key(before) != _key(sim.second[case.id]):
            problems.append(f"{case.id} {_key(before)} -> {_key(sim.second[case.id])}")
    return _result("verdicts_stable", problems, f"{checked} wave-0 roles unchanged by the second sweep")


def thin_sweep_stable(sim: S.Simulation) -> InvariantResult:
    problems, known, checked = [], [], 0
    for case in sim.cases:
        a, b = sim.second[case.id], sim.third[case.id]
        if _key(a)[0::2] == _key(b)[0::2]:
            checked += 1
            continue
        if case.known_issue:
            known.append(case.id)
            continue
        problems.append(f"{case.id} {_key(a)[0::2]} -> {_key(b)[0::2]}")
    detail = f"{checked} roles keep verdict and status when the list endpoint omits description and compensation"
    return _result("thin_sweep_stable", problems, detail, known)


def no_role_deleted(sim: S.Simulation) -> InvariantResult:
    total = sim.conn.execute("SELECT COUNT(*) AS n FROM roles").fetchone()["n"]
    problems = []
    if total != len(sim.cases):
        problems.append(f"{total} stored roles for {len(sim.cases)} cases")
    problems += [f"{c.id} not stored" for c in sim.cases if sim.second.get(c.id) is None]
    return _result("no_role_deleted", problems, f"{total} roles stored for {len(sim.cases)} cases")


def lane_titles_never_silent(sim: S.Simulation, candidate) -> InvariantResult:
    try:
        from direct.scoring import titles
    except ImportError:
        return InvariantResult("lane_titles_never_silent", False, "stage 'knockouts_title' helpers (direct.scoring) are not available")
    problems, lane = [], 0
    for case in sim.cases:
        if not titles.lane_match(case.title, candidate.lane_titles):
            continue
        lane += 1
        row = sim.second[case.id]
        if row["verdict"] == "UNSCORED":
            problems.append(f"{case.id} left UNSCORED")
        elif row["verdict"] == "KNOCKOUT" and not any(r["rule"].startswith("KO_") for r in row["reasons"]):
            problems.append(f"{case.id} knocked out without a KO_ reason")
    return _result("lane_titles_never_silent", problems, f"{lane} lane-title roles: all scored, every knockout explained")


def dedupe_hides_never_deletes(sim: S.Simulation) -> InvariantResult:
    problems, n = [], 0
    for case in sim.cases:
        row = sim.second[case.id]
        rules = observed_rules(row)
        if not rules & {"DUP_SOURCE", "DUP_APPLIED"}:
            continue
        n += 1
        if row["status"] != "skipped":
            problems.append(f"{case.id} flagged duplicate but status={row['status']}")
        if row["verdict"] == "UNSCORED":
            problems.append(f"{case.id} lost its verdict")
        if not row["first_seen_at"]:
            problems.append(f"{case.id} lost first_seen_at")
        match = next((r.get("matched") for r in row["reasons"] if r["rule"].startswith("DUP_")), None)
        if not match or not match.get("source"):
            problems.append(f"{case.id} duplicate reason does not name the matching record")
    for case in sim.cases:  # canonical copies must stay visible
        if case.dedupe == "none" and sim.second[case.id]["status"] == "skipped":
            problems.append(f"{case.id} hidden although it is not a duplicate")
    return _result("dedupe_hides_never_deletes", problems, f"{n} duplicates hidden (status skipped), none deleted, matches named")


# --------------------------------------------------------------------------- #
# Self-contained scenarios
# --------------------------------------------------------------------------- #

_BASE = "https://jobs.example.test/closure-co"


def _closure_role(slug: str, title: str, location: str = "Remote") -> NormalizedRole:
    return NormalizedRole(
        url=f"{_BASE}/{slug}", company="Closure Co", title=title, location=location, ats=S.ATS,
        description="Build batch and streaming data pipelines and keep data quality checks running.",
    )


def closed_roles(tmp: Path, candidate=None, stages: Optional[Sequence] = None) -> InvariantResult:
    candidate = candidate or eval_candidate()
    stages = list(stages) if stages is not None else S.build_chain()
    conn = store.open_db(tmp / "closure.db")
    client = S.make_client(tmp)
    x = _closure_role("x", "Senior Data Engineer")
    y = _closure_role("y", "Senior Analytics Engineer", "Austin, TX")
    z = _closure_role("z", "Sr. Analytics Engineer", "Austin, Texas, United States")  # same posting as y, new URL
    problems: list[str] = []

    def run(day: int, roles, status="ok"):
        return S.sweep(conn, roles, S.at(day), candidate, client, stages, status=status, companies=["Closure Co"])

    def row(role):
        return store.get_role(conn, role.url)

    run(0, [x, y])
    run(1, [x])
    if row(y)["closed_at"] is not None:
        problems.append("closed after one absence")
    run(2, [x])
    closed_at = row(y)["closed_at"]
    if closed_at is None or row(y)["status"] != "closed":
        problems.append("not closed after two consecutive ok absences")
    run(3, [x])
    if row(y)["closed_at"] != closed_at:
        problems.append("closed role changed while still absent")
    before_x = row(x)["missing_runs"]
    run(4, [], status="blocked")
    if row(x)["closed_at"] is not None or row(x)["missing_runs"] != before_x:
        problems.append("a blocked collector run changed role state")
    run(5, [x, z])
    if row(y)["closed_at"] is None:
        problems.append("a same-posting copy at another URL reopened the closed original")
    if row(z)["status"] == "skipped":
        problems.append("a new role was hidden as a duplicate of a CLOSED role")
    run(6, [x, y, z])
    if row(y)["closed_at"] is not None:
        problems.append("a role that reappeared stayed closed")
    zr = row(z)
    if zr["status"] != "skipped" or "DUP_SOURCE" not in observed_rules(zr):
        problems.append("the later copy was not hidden once the original was open again")
    run(7, [x, z])
    run(8, [x, z])
    if row(y)["closed_at"] is None:
        problems.append("original did not close after two further absences")
    if row(z)["status"] != "new":
        problems.append("the hidden copy did not resurface when its original closed")
    for role, name in ((x, "x"), (y, "y"), (z, "z")):
        expected = {"x": S.at(0), "y": S.at(0), "z": S.at(5)}[name]
        if row(role)["first_seen_at"] != iso_utc(expected):
            problems.append(f"first_seen_at of {name} changed")
    conn.close()
    return _result("closed_roles", problems, "9 sweeps: close after 2 ok absences, blocked run inert, copies and reopen handled")


def content_hash() -> InvariantResult:
    problems = []
    a = NormalizedRole(url="https://a.example.test/1", company="A", title="Senior Data Engineer", location="Austin, TX",
                       description="Build <b>pipelines</b> &amp; keep tests green.")
    b = NormalizedRole(url="https://b.example.test/2", company="B", title="Senior Data Engineer", location="Austin, TX",
                       description="Build <b>pipelines</b> &amp; keep tests green.")
    if a.content_hash != b.content_hash:
        problems.append("identical content hashed differently")
    noisy = [
        ("Senior  Data\tEngineer\n", "Austin,   TX", "Build pipelines &amp; keep tests green."),
        ("SENIOR DATA ENGINEER", "austin, tx", "build pipelines & keep tests green."),
        ("Senior Data Engineer", "Austin, TX", "<p>Build&nbsp;pipelines &amp;amp; keep tests green.</p>"),
        ("Senior Data Engineer", "Austin, TX", "Build pipelines &#38; keep\n\n tests   green."),
    ]
    for title, loc, desc in noisy:
        if compute_content_hash(title, loc, desc) != a.content_hash:
            problems.append("whitespace / entity / markup noise changed the hash")
            break
    for label, args in (
        ("description", ("Senior Data Engineer", "Austin, TX", "Build pipelines & keep tests green. New line.")),
        ("title", ("Staff Data Engineer", "Austin, TX", a.description)),
        ("location", ("Senior Data Engineer", "Seattle, WA", a.description)),
    ):
        if compute_content_hash(*args) == a.content_hash:
            problems.append(f"a changed {label} did not change the hash")
    return _result("content_hash", problems, "identical -> identical, noise normalized, real changes detected")


def _counting_embedder():
    """A HashEmbedder that records every text it embeds (``.seen``)."""
    from direct.scoring.embedder import HashEmbedder

    class Counting(HashEmbedder):
        def __init__(self):
            super().__init__()
            self.seen: list[str] = []

        def embed(self, texts):
            self.seen.extend(texts)
            return super().embed(texts)

    return Counting()


def embedding_cache(tmp: Path, candidate=None) -> InvariantResult:
    candidate = candidate or eval_candidate()
    try:
        stages = S.build_chain(["knockouts_title", "knockouts_desc", "semantic"])
    except S.MissingStageError as exc:
        return InvariantResult("embedding_cache", False, str(exc))
    conn = store.open_db(tmp / "cache.db")
    client = S.make_client(tmp)
    emb = _counting_embedder()
    flags = {"embedder": emb}
    problems: list[str] = []

    def role(desc: str) -> NormalizedRole:
        return NormalizedRole(url="https://jobs.example.test/cache-co/1", company="Cache Co", title="Senior Data Engineer",
                              location="Remote", ats=S.ATS, description=desc)

    def blob() -> Optional[bytes]:
        return store.get_role(conn, "https://jobs.example.test/cache-co/1", include_embedding=True)["embedding"]

    def mentions(word: str) -> bool:
        return any(word in t.lower() for t in emb.seen)

    S.sweep(conn, [role("Build data pipelines with zorblaxium orchestration and data quality checks.")], S.at(0),
            candidate, client, stages, run_flags=flags)
    first_blob, first_hash = blob(), store.get_role(conn, "https://jobs.example.test/cache-co/1")["content_hash"]
    if first_blob is None or not mentions("zorblaxium"):
        problems.append("the first sweep did not embed the role")
    emb.seen.clear()
    S.sweep(conn, [role("Build data pipelines with zorblaxium orchestration and data quality checks.")], S.at(1),
            candidate, client, stages, run_flags=flags)
    if mentions("zorblaxium"):
        problems.append("an unchanged role was embedded again")
    if blob() != first_blob:
        problems.append("an unchanged role's embedding changed")
    emb.seen.clear()
    S.sweep(conn, [role("Build data pipelines with quuxified orchestration and data quality checks.")], S.at(2),
            candidate, client, stages, run_flags=flags)
    if not mentions("quuxified"):
        problems.append("a changed description was not re-embedded (stale cache)")
    if blob() == first_blob:
        problems.append("the stored embedding did not change with the description")
    if store.get_role(conn, "https://jobs.example.test/cache-co/1")["content_hash"] == first_hash:
        problems.append("the stored content_hash did not change with the description")
    conn.close()
    return _result("embedding_cache", problems, "unchanged role reuses its embedding; a changed description re-embeds")


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def run_all(sim: S.Simulation, tmp: Path, candidate=None, stages: Optional[Sequence] = None) -> list[InvariantResult]:
    candidate = candidate or eval_candidate()
    checks: list[Callable[[], InvariantResult]] = [
        lambda: first_seen_immutable(sim),
        lambda: verdicts_stable(sim),
        lambda: thin_sweep_stable(sim),
        lambda: no_role_deleted(sim),
        lambda: lane_titles_never_silent(sim, candidate),
        lambda: dedupe_hides_never_deletes(sim),
        lambda: closed_roles(tmp, candidate, stages),
        content_hash,
        lambda: embedding_cache(tmp, candidate),
    ]
    out = []
    for check in checks:
        try:
            out.append(check())
        except S.MissingStageError:
            raise
        except Exception as exc:  # noqa: BLE001 - an invariant that crashes is a failed invariant
            out.append(InvariantResult(getattr(check, "__name__", "invariant"), False, f"crashed: {type(exc).__name__}"))
    return out
