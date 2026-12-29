"""Explainable fit scoring: skill strength, skill coverage and title fit.

The functions read a profile graph and a posting and return a number together
with what explains it. They use no database, network or randomness. The only
outside input is the current date, used when ``today`` is not passed.
"""
from __future__ import annotations

import math
import re
from datetime import date

from search.models import Evidence, MatchedSkill, MissingSkill, ProfileGraph, TitleMatch
from search.taxonomy import Taxonomy, classify, normalise_title, seniority

SKILLS_SECTION_FLOOR = 0.2
CONFIRMED_FLOOR = 0.5
MATCH_THRESHOLD = SKILLS_SECTION_FLOOR
MAX_MISSING = 5

UNKNOWN_RHO = 0.5
PROJECT_RHO = 0.6
HALF_LIFE_MONTHS = 36
FULL_DURATION_MONTHS = 36

KIND_BASE = {'required': 1.0, 'preferred': 0.5, 'other': 0.75, 'title': 2.0}

SAME_FAMILY_SIM = 0.8
MAX_TOKEN_SIM = 0.6

NO_SKILLS_NOTE = 'no skills detected in posting'
UNKNOWN_LEVEL_NOTE = 'level unknown'

_YM = re.compile(r'(\d{4})-(\d{2})')


# --- skill strength -------------------------------------------------------------

def _month_index(ym: str | None) -> int | None:
    """Months since year 0 for a 'YYYY-MM' string, or None when it is not one."""
    match = _YM.fullmatch(ym or '')
    if not match or not 1 <= int(match[2]) <= 12:
        return None
    return int(match[1]) * 12 + int(match[2]) - 1


def _decay(months: int) -> float:
    return 0.5 ** (max(0, months) / HALF_LIFE_MONTHS)


def _role_rho(node, now: int) -> float:
    start = _month_index(node.start_ym)
    current = node.end_ym is None and bool(node.attrs.get('current'))
    end = now if current else _month_index(node.end_ym)
    if start is None or end is None:
        return UNKNOWN_RHO
    # A role inside one calendar month still counts as one month.
    months = max(1, min(end, now) - start)
    ramp = min(1.0, months / FULL_DURATION_MONTHS) ** 0.5
    return ramp * _decay(now - end)


def _project_rho(node, now: int) -> float:
    when = _month_index(node.end_ym)
    if when is None:
        when = _month_index(node.start_ym)
    if when is None:
        return UNKNOWN_RHO
    return PROJECT_RHO * _decay(now - when)


_RHO = {'role': _role_rho, 'project': _project_rho}


def _floor(node) -> tuple[float, str | None]:
    source = node.attrs.get('source')
    if source == 'user' and node.status == 'confirmed':
        return CONFIRMED_FLOOR, 'confirmed'
    if source == 'skills_section':
        return SKILLS_SECTION_FLOOR, 'skills_section'
    return 0.0, None


def skill_strength(graph: ProfileGraph, today: date | None = None
                   ) -> dict[str, tuple[float, list[Evidence]]]:
    """Strength in [0, 1] and the evidence for every skill in the profile.

    Each ``used_skill`` edge from a role or project is one piece of evidence,
    combined by noisy-OR. A floor from the skill node applies afterwards; when
    the floor is the larger value, the skill node itself is the only evidence.
    """
    today = today or date.today()
    now = today.year * 12 + today.month - 1
    live = {nid: n for nid, n in graph.nodes.items() if n.status != 'rejected'}

    # skill canonical -> source node id -> chance that none of its edges shows the skill
    unshown: dict[str, dict[str, float]] = {}
    for edge in graph.edges:
        src, dst = live.get(edge.src), live.get(edge.dst)
        if edge.kind != 'used_skill' or src is None or dst is None:
            continue
        if src.kind not in _RHO or dst.kind != 'skill':
            continue
        by_source = unshown.setdefault(dst.canonical, {})
        by_source[src.id] = by_source.get(src.id, 1.0) * (1.0 - edge.weight * _RHO[src.kind](src, now))

    floors: dict[str, tuple[float, str | None, str, str]] = {}
    for nid in sorted(live):
        node = live[nid]
        if node.kind != 'skill':
            continue
        value, kind = _floor(node)
        if node.canonical not in floors or value > floors[node.canonical][0]:
            floors[node.canonical] = (value, kind, node.id, node.label)

    out: dict[str, tuple[float, list[Evidence]]] = {}
    for canonical, (floor, floor_kind, nid, label) in floors.items():
        by_source = unshown.get(canonical, {})
        noisy_or = 1.0 - math.prod(by_source.values())
        if floor > noisy_or:
            out[canonical] = (floor, [Evidence(nid, label, floor_kind)])
            continue
        ranked = sorted(by_source, key=lambda s: (by_source[s], s))
        out[canonical] = (noisy_or, [Evidence(s, live[s].label, live[s].kind) for s in ranked])
    return out


# --- coverage -------------------------------------------------------------------

def idf(df: int, n: int) -> float:
    """Rarity of a skill found in ``df`` of ``n`` postings."""
    return math.log(1 + n / (1 + df))


def coverage(job_skills: list[tuple[str, str]], strengths: dict, idf_by_skill: dict[str, float],
             alpha: float = 2.0, p0: float = 0.25
             ) -> tuple[float, list[MatchedSkill], list[MissingSkill], list[str]]:
    """Weighted share of a posting's skills that the profile shows.

    The share is shrunk towards ``p0`` with pseudo weight ``alpha``, so a posting
    with very few detected skills cannot score near 1. Returns the coverage, the
    matched skills, up to five missing skills and notes. A skill with no entry in
    ``idf_by_skill`` gets an idf of 1.
    """
    wanted: dict[str, str] = {}
    for skill, kind in job_skills:
        if skill not in wanted or KIND_BASE[kind] > KIND_BASE[wanted[skill]]:
            wanted[skill] = kind
    if not wanted:
        return p0, [], [], [NO_SKILLS_NOTE]

    total = covered = 0.0
    matched: list[tuple[float, MatchedSkill]] = []
    missing: list[MissingSkill] = []
    for skill, kind in wanted.items():
        weight = idf_by_skill.get(skill, 1.0) * KIND_BASE[kind]
        strength, evidence = strengths.get(skill, (0.0, []))
        total += weight
        covered += weight * strength
        if strength >= MATCH_THRESHOLD:
            matched.append((weight * strength, MatchedSkill(skill, strength, list(evidence))))
        else:
            missing.append(MissingSkill(
                skill, weight, 'preferred' if kind == 'preferred' else 'required'))

    matched.sort(key=lambda pair: (-pair[0], pair[1].skill))
    missing.sort(key=lambda m: (-m.weight, m.skill))
    value = (covered + alpha * p0) / (total + alpha)
    return value, [m for _, m in matched], missing[:MAX_MISSING], []


# --- title fit ------------------------------------------------------------------

def _similarity(title: str, families: set[str], other: str, other_families: set[str]) -> float:
    if title and title == other:
        return 1.0
    if families & other_families:
        return SAME_FAMILY_SIM
    a, b = set(title.split()), set(other.split())
    if not a or not b:
        return 0.0
    return min(MAX_TOKEN_SIM, len(a & b) / len(a | b))


def title_fit(job: dict, graph: ProfileGraph | None, target_families: list[str], taxonomy: Taxonomy
              ) -> tuple[float, TitleMatch, list[str]]:
    """How close a posting's title is to a role held or to the typed target.

    ``level_delta`` is the posting's level minus the candidate's level. The typed
    target has no title, so ``nearest_role`` is None when it wins.
    """
    job_title = job['title']
    job_level = job.get('seniority')
    if job_level is None:
        job_level = seniority(job_title)[0]
    job_families = job.get('families')
    if job_families is None:
        job_families = [f for f, _ in classify(job_title, job.get('department', ''), taxonomy)]
    job_families = set(job_families)
    title = normalise_title(job_title)

    # (role label or None, similarity, level)
    candidates: list[tuple[str | None, float, int | None]] = []
    for nid in sorted(graph.nodes) if graph else ():
        node = graph.nodes[nid]
        if node.kind != 'role' or node.status == 'rejected':
            continue
        families = {f for f, _ in classify(node.label, '', taxonomy)}
        level = node.attrs.get('level_override')
        if level is None:
            level = seniority(node.label)[0]
        sim = _similarity(title, job_families, normalise_title(node.label), families)
        candidates.append((node.label, sim, level))
    if target_families:
        sim = _similarity(title, job_families, '', set(target_families))
        candidates.append((None, sim, graph.summary.get('level') if graph else None))

    best = 0.0
    match = TitleMatch(job_title)
    notes: list[str] = []
    for label, sim, level in candidates:
        delta = None if job_level is None or level is None else job_level - level
        level_fit = 1.0 if delta is None else max(0.25, 1 - 0.25 * abs(delta))
        # Ties keep the earlier candidate, so a held role wins over the typed target.
        if sim * level_fit > best:
            best = sim * level_fit
            match = TitleMatch(job_title, label, delta)
            notes = [UNKNOWN_LEVEL_NOTE] if delta is None else []
    return best, match, notes
