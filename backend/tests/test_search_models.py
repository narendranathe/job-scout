"""Tests for the shared search and profile data contracts."""
import hashlib
import json
import random
from pathlib import Path

import pytest

from search.models import (
    COMPONENT_KEYS,
    EDGE_KINDS,
    NODE_KINDS,
    Edge,
    Node,
    ProfileGraph,
    SearchRequest,
    SearchResponse,
    Weights,
    composite,
    node_id,
)

FIXTURE = Path(__file__).parent / "fixtures" / "search_response.json"

JOB_SUMMARY_KEYS = {
    "id", "external_id", "title", "company", "location", "department", "url",
    "ats", "is_remote", "salary_min", "salary_max", "first_seen_at",
    "last_seen_at", "ats_published_at", "closed_at", "families", "seniority",
    "snippet", "duplicates",
}


@pytest.fixture
def fixture_data():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_search_response_round_trip_matches_fixture(fixture_data):
    response = SearchResponse.from_dict(fixture_data)
    assert response.to_dict() == fixture_data
    # Survives a real JSON encode and decode as well.
    assert json.loads(json.dumps(response.to_dict())) == fixture_data


def test_result_component_keys_are_exact(fixture_data):
    response = SearchResponse.from_dict(fixture_data)
    for result in response.to_dict()["results"]:
        assert set(result["components"]) == set(COMPONENT_KEYS)


def test_job_summary_keys_are_exact(fixture_data):
    response = SearchResponse.from_dict(fixture_data)
    for result in response.to_dict()["results"]:
        assert set(result["job"]) == JOB_SUMMARY_KEYS


def test_weight_presets_sum_to_one():
    for preset in (Weights.query_and_profile(), Weights.query_only(), Weights.profile_only()):
        total = sum(getattr(preset, k) for k in COMPONENT_KEYS)
        assert total == pytest.approx(1.0, abs=1e-9)
    qp = Weights.query_and_profile()
    assert (qp.lex, qp.skill_cov, qp.title_fit, qp.sem, qp.domain, qp.freshness, qp.company) == (
        0.30, 0.30, 0.15, 0.10, 0.05, 0.05, 0.05)
    qo = Weights.query_only()
    assert (qo.lex, qo.skill_cov, qo.title_fit, qo.sem, qo.domain, qo.freshness, qo.company) == (
        0.55, 0.0, 0.25, 0.0, 0.10, 0.05, 0.05)
    po = Weights.profile_only()
    assert (po.lex, po.skill_cov, po.title_fit, po.sem, po.domain, po.freshness, po.company) == (
        0.0, 0.45, 0.25, 0.0, 0.15, 0.10, 0.05)


def test_applied_weights_renormalise_when_sem_null():
    comps = dict.fromkeys(COMPONENT_KEYS, 0.5)
    comps["sem"] = None
    applied = Weights.query_and_profile().applied(comps)
    assert "sem" not in applied
    assert sum(applied.values()) == pytest.approx(1.0, abs=1e-9)
    table = Weights.query_and_profile()
    for key, value in applied.items():
        assert value == pytest.approx(getattr(table, key) / 0.90, abs=1e-12)


def test_applied_weights_ignore_null_components():
    comps = dict.fromkeys(COMPONENT_KEYS, 0.5)
    comps["title_fit"] = None
    applied = Weights.query_only().applied(comps)
    # skill_cov and sem have zero weight in this preset, title_fit is null.
    assert set(applied) == {"lex", "domain", "freshness", "company"}
    assert applied["lex"] == pytest.approx(0.55 / 0.75, abs=1e-12)
    assert applied["domain"] == pytest.approx(0.10 / 0.75, abs=1e-12)
    assert sum(applied.values()) == pytest.approx(1.0, abs=1e-9)


def test_composite_equals_weighted_sum():
    rng = random.Random(1234)
    presets = (Weights.query_and_profile(), Weights.query_only(), Weights.profile_only())
    for _ in range(200):
        weights = rng.choice(presets)
        comps = {k: (None if rng.random() < 0.3 else rng.random()) for k in COMPONENT_KEYS}
        applied = weights.applied(comps)
        expected = sum(applied[k] * comps[k] for k in applied)
        assert composite(comps, weights) == pytest.approx(expected, abs=1e-12)
        if applied:
            assert sum(applied.values()) == pytest.approx(1.0, abs=1e-9)
        else:
            assert composite(comps, weights) == 0.0


def test_fixture_results_satisfy_composite_invariant(fixture_data):
    weights = Weights(**fixture_data["weights"])
    assert len(fixture_data["results"]) == 2
    for result in fixture_data["results"]:
        assert result["score"] == pytest.approx(
            composite(result["components"], weights), abs=1e-6)
    assert [r["reserved_slot"] for r in fixture_data["results"]] == [False, True]


def test_request_from_query_args_parses_types():
    req = SearchRequest.from_query_args({
        "q": "data engineer",
        "location": "Austin",
        "remote": "true",
        "posted_within_days": "14",
        "seniority_min": "1",
        "seniority_max": "4",
        "company": "Acme",
        "exclude_company": ["Beta", "Gamma"],
        "include_closed": "1",
        "profile": "0",
        "limit": "50",
        "offset": "10",
    })
    assert req == SearchRequest(
        text="data engineer", location="Austin", remote=True, posted_within_days=14,
        seniority_min=1, seniority_max=4, companies=["Acme"],
        exclude_companies=["Beta", "Gamma"], include_closed=True, use_profile=False,
        limit=50, offset=10)
    empty = SearchRequest.from_query_args({})
    assert empty == SearchRequest()
    assert SearchRequest.from_query_args({"remote": "false"}).remote is False
    assert len(SearchRequest.from_query_args({"q": "x" * 500}).text) == 200


def test_request_limit_clamped_and_bad_int_raises():
    assert SearchRequest.from_query_args({"limit": "0"}).limit == 1
    assert SearchRequest.from_query_args({"limit": "500"}).limit == 100
    assert SearchRequest.from_query_args({"offset": "-5"}).offset == 0
    with pytest.raises(ValueError, match="limit"):
        SearchRequest.from_query_args({"limit": "many"})
    with pytest.raises(ValueError, match="seniority_min"):
        SearchRequest.from_query_args({"seniority_min": "senior"})
    with pytest.raises(ValueError, match="seniority_max"):
        SearchRequest.from_query_args({"seniority_max": "6"})
    with pytest.raises(ValueError, match="seniority_min"):
        SearchRequest.from_query_args({"seniority_min": "-1"})
    with pytest.raises(ValueError, match="remote"):
        SearchRequest.from_query_args({"remote": "maybe"})


def test_request_company_param_accepts_repeat_and_comma_list():
    req = SearchRequest.from_query_args({"company": ["A", "B, C", " ", ",D,"]})
    assert req.companies == ["A", "B", "C", "D"]
    req = SearchRequest.from_query_args({"exclude_company": "X,Y"})
    assert req.exclude_companies == ["X", "Y"]


def test_request_from_query_args_accepts_multidict():
    from werkzeug.datastructures import MultiDict

    args = MultiDict([("company", "A"), ("company", "B,C"), ("q", "etl"), ("q", "ignored")])
    req = SearchRequest.from_query_args(args)
    assert req.companies == ["A", "B", "C"]
    assert req.text == "etl"


def test_node_id_is_stable_and_16_hex():
    first = node_id("u1", "skill", "python", None)
    assert first == node_id("u1", "skill", "python", None)
    assert len(first) == 16
    assert all(ch in "0123456789abcdef" for ch in first)
    expected = hashlib.sha1("u1|skill|python|".encode()).hexdigest()[:16]
    assert first == expected
    assert node_id("u1", "role", "engineer", "2020-01") != node_id("u1", "role", "engineer", None)
    assert node_id("u2", "skill", "python", None) != first


def test_profile_graph_round_trip_and_format_marker():
    role_id = node_id("u1", "role", "data engineer", "2020-01")
    comp_id = node_id("u1", "company", "contoso retail", None)
    skill_id = node_id("u1", "skill", "kafka", None)
    nodes = {
        role_id: Node(id=role_id, kind="role", label="Data Engineer", canonical="data engineer",
                      start_ym="2020-01", end_ym="2023-06", attrs={"level": 2},
                      source_span="0:40", evidence="Built pipelines", status="confirmed"),
        comp_id: Node(id=comp_id, kind="company", label="Contoso Retail", canonical="contoso retail"),
        skill_id: Node(id=skill_id, kind="skill", label="Kafka", canonical="kafka"),
    }
    edges = [
        Edge(src=role_id, dst=comp_id, kind="at_company"),
        Edge(src=role_id, dst=skill_id, kind="used_skill", weight=0.8, evidence="Kafka streams"),
    ]
    graph = ProfileGraph(user_id="u1", nodes=nodes, edges=edges, summary={"nodes": 3})
    data = graph.to_dict()
    assert data["format"] == "jobscout-profile"
    assert data["version"] == 1
    assert data["user_id"] == "u1"
    assert isinstance(data["nodes"], list) and isinstance(data["edges"], list)
    assert data["summary"] == {"nodes": 3}
    assert data["nodes"][2]["start_ym"] is None
    assert json.loads(json.dumps(data)) == data
    again = ProfileGraph.from_dict(data)
    assert again == graph
    assert again.to_dict() == data
    assert {n["kind"] for n in data["nodes"]} <= set(NODE_KINDS)
    assert {e["kind"] for e in data["edges"]} <= set(EDGE_KINDS)
    with pytest.raises(ValueError):
        ProfileGraph.from_dict({**data, "format": "other"})
