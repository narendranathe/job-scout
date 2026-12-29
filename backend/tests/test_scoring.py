"""Tests for skill strength, skill coverage and title fit."""
import copy
import math
import random
from datetime import date

import pytest

from search.models import Edge, Evidence, Node, ProfileGraph, TitleMatch
from search.scoring import coverage, idf, skill_strength, title_fit
from search.taxonomy import load_taxonomy

TODAY = date(2026, 6, 15)


@pytest.fixture(scope="module")
def taxonomy():
    return load_taxonomy()


def role(node_id, start="2020-01", end=None, current=True, label="Data Engineer", **kwargs):
    attrs = dict(kwargs.pop("attrs", {}))
    if current:
        attrs["current"] = True
    return Node(id=node_id, kind="role", label=label, canonical=label.lower(),
                start_ym=start, end_ym=end, attrs=attrs, **kwargs)


def project(node_id, start=None, end=None, label="Side project", **kwargs):
    return Node(id=node_id, kind="project", label=label, canonical=label.lower(),
                start_ym=start, end_ym=end, **kwargs)


def skill(name, source=None, status="auto"):
    attrs = {"source": source} if source else {}
    return Node(id="s-" + name, kind="skill", label=name.title(), canonical=name,
                attrs=attrs, status=status)


def used(src, name, weight=0.8):
    return Edge(src=src, dst="s-" + name, kind="used_skill", weight=weight)


def graph(nodes, edges=(), summary=None):
    return ProfileGraph(user_id="u1", nodes={n.id: n for n in nodes},
                        edges=list(edges), summary=dict(summary or {}))


def strength_of(g, name="python"):
    return skill_strength(g, today=TODAY)[name][0]


# --- skill strength ------------------------------------------------------------

def test_noisy_or_combines_two_bullets():
    g = graph([role("r1"), role("r2"), skill("python")],
              [used("r1", "python"), used("r2", "python")])
    c, evidence = skill_strength(g, today=TODAY)["python"]
    assert c == pytest.approx(0.96)
    assert evidence == [Evidence("r1", "Data Engineer", "role"),
                        Evidence("r2", "Data Engineer", "role")]


def test_one_role_with_two_bullets_is_cited_once():
    g = graph([role("r1"), skill("python")], [used("r1", "python"), used("r1", "python")])
    c, evidence = skill_strength(g, today=TODAY)["python"]
    assert c == pytest.approx(0.96)
    assert [e.node_id for e in evidence] == ["r1"]


def test_skills_section_only_floor_is_0_2():
    g = graph([skill("python", source="skills_section")])
    assert skill_strength(g, today=TODAY) == {
        "python": (0.2, [Evidence("s-python", "Python", "skills_section")])}


def test_skills_section_floor_survives_weak_edge():
    old = role("r1", start="2015-12", end="2016-06", current=False)
    g = graph([old, skill("python", source="skills_section")], [used("r1", "python", 0.5)])
    c, evidence = skill_strength(g, today=TODAY)["python"]
    assert c >= 0.2
    assert evidence == [Evidence("s-python", "Python", "skills_section")]


def test_evidence_above_the_floor_replaces_the_floor_entry():
    g = graph([role("r1"), skill("python", source="skills_section")], [used("r1", "python")])
    c, evidence = skill_strength(g, today=TODAY)["python"]
    assert c == pytest.approx(0.8)
    assert evidence == [Evidence("r1", "Data Engineer", "role")]


def test_confirmed_user_skill_floor_is_0_5():
    g = graph([skill("python", source="user", status="confirmed")])
    assert skill_strength(g, today=TODAY) == {
        "python": (0.5, [Evidence("s-python", "Python", "confirmed")])}
    unconfirmed = graph([skill("python", source="user")])
    assert skill_strength(unconfirmed, today=TODAY) == {"python": (0.0, [])}


def test_recency_halves_after_36_months():
    ended_now = role("r1", start="2020-06", end="2026-06", current=False)
    ended_before = role("r1", start="2017-06", end="2023-06", current=False)
    fresh = strength_of(graph([ended_now, skill("python")], [used("r1", "python", 1.0)]))
    stale = strength_of(graph([ended_before, skill("python")], [used("r1", "python", 1.0)]))
    assert fresh == pytest.approx(1.0)
    assert stale == pytest.approx(0.5)


def test_current_role_has_no_decay():
    g = graph([role("r1", start="2010-01"), skill("python")], [used("r1", "python", 1.0)])
    assert strength_of(g) == pytest.approx(1.0)


def test_duration_ramp_six_months():
    g = graph([role("r1", start="2025-12"), skill("python")], [used("r1", "python", 1.0)])
    assert strength_of(g) == pytest.approx(math.sqrt(6 / 36))


def test_unknown_dates_use_half():
    cases = [
        role("r1", start=None),
        role("r1", start=None, end="2024-01", current=False),
        role("r1", start="2020-01", end=None, current=False),
        project("r1"),
    ]
    for source in cases:
        g = graph([source, skill("python")], [used("r1", "python", 1.0)])
        assert strength_of(g) == pytest.approx(0.5), source


def test_project_strength_formula():
    cases = [
        (project("p1", start="2020-01", end="2023-06"), 0.6 * 0.5),
        (project("p1", start="2024-12"), 0.6 * 0.5 ** (18 / 36)),
    ]
    for source, rho in cases:
        g = graph([source, skill("python")], [used("p1", "python", 0.8)])
        c, evidence = skill_strength(g, today=TODAY)["python"]
        assert c == pytest.approx(0.8 * rho)
        assert evidence == [Evidence("p1", "Side project", "project")]


def test_rejected_nodes_ignored():
    g = graph(
        [role("r1", status="rejected"), role("r2"), skill("python"),
         skill("sql", source="skills_section", status="rejected")],
        [used("r1", "python"), used("r2", "sql")],
    )
    assert skill_strength(g, today=TODAY) == {"python": (0.0, [])}


# --- idf and coverage ----------------------------------------------------------

def test_idf_formula():
    assert idf(0, 0) == 0.0
    assert idf(0, 100) == pytest.approx(math.log(101))
    assert idf(9, 100) == pytest.approx(math.log(11))


def full(*names):
    return {n: (1.0, [Evidence("r1", "Data Engineer", "role")]) for n in names}


def score(job_skills, strengths, weights=None):
    weights = weights or {s: 1.0 for s, _ in job_skills}
    return coverage(job_skills, strengths, weights)


def test_coverage_shrinkage_two_required_skills_below_0_9():
    job = [("python", "required"), ("sql", "required")]
    for step in range(451):
        value = 0.5 + step * 0.01
        cov = score(job, full("python", "sql"), {"python": value, "sql": value})[0]
        assert cov == pytest.approx((2 * value + 0.5) / (2 * value + 2))
        assert cov < 0.9
    assert score(job, full("python", "sql"), {"python": 5.0, "sql": 5.0})[0] == pytest.approx(0.875)


def test_coverage_zero_skills_returns_p0_with_note():
    assert coverage([], full("python"), {}) == (0.25, [], [], ["no skills detected in posting"])


def test_required_outweighs_preferred():
    have = full("python")
    required = score([("python", "required"), ("sql", "preferred")], have)[0]
    preferred = score([("python", "preferred"), ("sql", "required")], have)[0]
    other = score([("python", "other"), ("sql", "other")], have)[0]
    assert required == pytest.approx((1.0 + 0.5) / 3.5)
    assert preferred == pytest.approx((0.5 + 0.5) / 3.5)
    assert other == pytest.approx((0.75 + 0.5) / 3.5)
    assert required > preferred


def test_title_skill_weight_doubled():
    cov, matched, missing, notes = score([("python", "title"), ("sql", "title")], full("python"))
    assert cov == pytest.approx((2.0 + 0.5) / (4.0 + 2.0))
    assert [(m.skill, m.weight, m.kind) for m in missing] == [("sql", 2.0, "required")]
    assert notes == []


def test_repeated_skill_counts_once_with_its_strongest_kind():
    once = score([("python", "title")], full("python"))
    twice = score([("python", "preferred"), ("python", "title")], full("python"))
    assert once == twice


def test_missing_top_five_sorted_by_weight():
    names = ["a", "b", "c", "d", "e", "f", "g"]
    weights = {n: float(i + 1) for i, n in enumerate(names)}
    kinds = ["required", "required", "other", "required", "title", "preferred", "required"]
    missing = score(list(zip(names, kinds)), {}, weights)[2]
    assert [(m.skill, m.weight, m.kind) for m in missing] == [
        ("e", 10.0, "required"),
        ("g", 7.0, "required"),
        ("d", 4.0, "required"),
        ("f", 3.0, "preferred"),
        ("c", 2.25, "required"),
    ]


def test_matched_skills_cite_evidence_or_skills_section():
    g = graph([role("r1"), skill("python"), skill("sql", source="skills_section"),
               skill("airflow", source="user", status="confirmed")],
              [used("r1", "python")])
    job = [("sql", "required"), ("airflow", "required"), ("python", "required")]
    matched = score(job, skill_strength(g, today=TODAY))[1]
    assert [m.skill for m in matched] == ["python", "airflow", "sql"]
    assert [[e.kind for e in m.evidence] for m in matched] == [
        ["role"], ["confirmed"], ["skills_section"]]


def test_skills_section_only_skill_is_matched_not_missing():
    g = graph([skill("python", source="skills_section")])
    _, matched, missing, _ = score([("python", "required")], skill_strength(g, today=TODAY))
    assert [(m.skill, m.strength) for m in matched] == [("python", 0.2)]
    assert matched[0].evidence == [Evidence("s-python", "Python", "skills_section")]
    assert missing == []


SKILLS = ["python", "sql", "airflow", "spark", "dbt", "kafka"]


def _random_ym(rng):
    if rng.random() < 0.2:
        return None
    return "%04d-%02d" % (rng.randint(2010, 2027), rng.randint(1, 12))


def _random_case(rng):
    sources = []
    for i in range(rng.randint(1, 4)):
        status = "rejected" if rng.random() < 0.15 else "auto"
        if rng.random() < 0.6:
            sources.append(role("r%d" % i, start=_random_ym(rng), end=_random_ym(rng),
                                current=rng.random() < 0.3, status=status))
        else:
            sources.append(project("p%d" % i, start=_random_ym(rng), end=_random_ym(rng),
                                   status=status))
    skills = [
        skill(name, source=rng.choice([None, "skills_section", "user"]),
              status=rng.choice(["auto", "confirmed", "rejected"]))
        for name in SKILLS if rng.random() < 0.6
    ]
    edges = [used(rng.choice(sources).id, s.canonical, rng.choice([0.5, 0.8, 1.0]))
             for s in skills for _ in range(rng.randint(0, 2))]
    job = [(name, rng.choice(["required", "preferred", "other", "title"]))
           for name in rng.sample(SKILLS, rng.randint(1, len(SKILLS)))]
    weights = {name: rng.uniform(0.5, 5.0) for name in SKILLS}
    return graph(sources + skills, edges), job, weights


def test_adding_skill_never_lowers_coverage():
    rng = random.Random(144)
    for _ in range(500):
        g, job, weights = _random_case(rng)
        before = coverage(job, skill_strength(g, today=TODAY), weights)[0]

        name = rng.choice(job)[0]
        with_edge = copy.deepcopy(g)
        source = rng.choice([n for n in g.nodes.values() if n.kind != "skill"])
        with_edge.nodes.setdefault("s-" + name, skill(name))
        with_edge.edges.append(used(source.id, name, rng.choice([0.5, 0.8, 1.0])))
        assert coverage(job, skill_strength(with_edge, today=TODAY), weights)[0] >= before

        confirmed = copy.deepcopy(g)
        added = skill(name, source="user", status="confirmed")
        added.id = "confirmed-" + name
        confirmed.nodes[added.id] = added
        strengths = skill_strength(confirmed, today=TODAY)
        cov, matched, _, _ = coverage(job, strengths, weights)
        assert cov >= before
        assert all(m.evidence for m in matched)


# --- title fit -----------------------------------------------------------------

def test_title_fit_same_title_level_delta_one(taxonomy):
    g = graph([role("r1")])
    value, match, notes = title_fit({"title": "Data Engineer", "seniority": 3}, g, [], taxonomy)
    assert value == pytest.approx(0.75)
    assert match == TitleMatch("Data Engineer", "Data Engineer", 1)
    assert notes == []


def test_title_fit_same_family_is_0_8(taxonomy):
    g = graph([role("r1")])
    job = {"title": "ETL Developer", "seniority": 2, "families": ["data_engineering"]}
    value, match, _ = title_fit(job, g, [], taxonomy)
    assert value == pytest.approx(0.8)
    assert match == TitleMatch("ETL Developer", "Data Engineer", 0)


def test_title_fit_jaccard_capped_at_0_6(taxonomy):
    g = graph([role("r1", label="Underwater Basket Weaving Instructor")])
    near = {"title": "Underwater Basket Weaving Teacher Instructor", "seniority": 2,
            "families": []}
    far = {"title": "Basket Buyer", "seniority": 2, "families": []}
    assert title_fit(near, g, [], taxonomy)[0] == pytest.approx(0.6)
    assert title_fit(far, g, [], taxonomy)[0] == pytest.approx(1 / 5)


def test_title_fit_level_fit_floor_and_override(taxonomy):
    g = graph([role("r1", attrs={"level_override": 0})])
    value, match, _ = title_fit({"title": "Data Engineer", "seniority": 5}, g, [], taxonomy)
    assert value == pytest.approx(0.25)
    assert match.level_delta == 5


def test_title_fit_ignores_rejected_roles(taxonomy):
    g = graph([role("r1", status="rejected")])
    value, match, notes = title_fit({"title": "Data Engineer"}, g, [], taxonomy)
    assert (value, match, notes) == (0.0, TitleMatch("Data Engineer"), [])


def test_title_fit_unknown_level_note(taxonomy):
    job = {"title": "Data Engineer", "families": ["data_engineering"]}
    value, match, notes = title_fit(job, graph([]), ["data_engineering"], taxonomy)
    assert value == pytest.approx(0.8)
    assert match == TitleMatch("Data Engineer")
    assert notes == ["level unknown"]


def test_title_fit_without_graph_uses_target_families(taxonomy):
    job = {"title": "Senior Data Engineer", "department": "Engineering"}
    value, match, notes = title_fit(job, None, ["data_engineering"], taxonomy)
    assert value == pytest.approx(0.8)
    assert match == TitleMatch("Senior Data Engineer")
    assert notes == ["level unknown"]
    assert title_fit(job, None, [], taxonomy)[0] == 0.0


def test_title_fit_typed_target_uses_summary_level(taxonomy):
    g = graph([], summary={"level": 2})
    job = {"title": "Senior Data Engineer"}
    value, match, notes = title_fit(job, g, ["data_engineering"], taxonomy)
    assert value == pytest.approx(0.6)
    assert match.level_delta == 1
    assert notes == []


# --- purity --------------------------------------------------------------------

def test_functions_are_deterministic(taxonomy):
    rng = random.Random(7)
    for _ in range(50):
        g, job, weights = _random_case(rng)
        original = copy.deepcopy(g)
        job_copy, weights_copy = list(job), dict(weights)
        posting = {"title": "Senior Data Engineer"}

        strengths = skill_strength(g, today=TODAY)
        assert strengths == skill_strength(g, today=TODAY)
        assert coverage(job, strengths, weights) == coverage(job, strengths, weights)
        assert (title_fit(posting, g, ["data_engineering"], taxonomy)
                == title_fit(posting, g, ["data_engineering"], taxonomy))

        assert g == original
        assert job == job_copy
        assert weights == weights_copy
        assert posting == {"title": "Senior Data Engineer"}
