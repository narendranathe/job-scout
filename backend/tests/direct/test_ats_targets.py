"""targets/ats.json: completeness, policy fields, and no dead token left enabled (A5, A7)."""

import json
from pathlib import Path

import pytest

from direct.config import TARGETS_DIR, load_targets
from direct.collectors.base import discover_collectors, discovery_errors
from direct.stages.base import discover_stages

ATS_FILE = Path(TARGETS_DIR) / "ats.json"
API_ATS = {"greenhouse", "lever", "ashby", "smartrecruiters", "bamboohr", "workday"}

#: (ats, slug) pairs that answered HTTP 404 (or a retired-tenant redirect) on 2026-12-16.
DEAD_TOKENS = {
    ("greenhouse", s) for s in (
        "notion", "hashicorp", "crowdstrike", "miro", "navan", "grammarly", "canva", "zapier", "temporal", "vanta",
        "wandb", "cohere", "mistral", "huggingface", "perplexityai", "snap", "sentinelone", "loom", "amplitude",
        "clickup", "hubspot", "atlassian", "zoomvideocommunications", "nutanix", "materialize", "clickhouse",
        "criaboratories", "klarna", "checkout", "plaid", "snowflake", "confluent", "zendesk")
} | {("lever", s) for s in ("plaid", "netflix", "joinhandshake", "calm", "klarna")} \
  | {("ashby", s) for s in ("retool", "neondatabase", "tinybird")} \
  | {("bamboohr", s) for s in ("prefect", "elementl", "greatexpectations")}


@pytest.fixture(scope="module")
def doc():
    return json.loads(ATS_FILE.read_text("utf-8"))["targets"]


@pytest.fixture(scope="module")
def merged():
    return load_targets()


def test_every_api_company_of_the_config_is_listed(doc):
    from config.companies import COMPANIES

    listed = {t["company"] for t in doc}
    missing = [c["name"] for c in COMPANIES if c["ats"] in API_ATS and c["name"] not in listed]
    assert missing == []


@pytest.mark.parametrize("name", ["PayPal", "Palo Alto Networks", "Walmart", "Cloudflare", "Reddit", "Figma", "Adyen",
                                  "Coinbase", "Notion", "Brex", "Charles Schwab"])
def test_required_targets_exist(merged, name):
    assert merged.get(name) is not None


def test_walmart_is_on_wd504_and_schwab_is_not_enabled(merged):
    walmart = merged.get("Walmart")
    assert walmart.params["wd_instance"] == "wd504" and walmart.params["host"] == "walmart.wd504.myworkdayjobs.com"
    schwab = merged.get("Charles Schwab")
    assert schwab.access["enabled"] is False and "422" in schwab.access["note"]


def test_every_entry_records_robots_tos_enabled_note(doc):
    for t in doc:
        access = t["access"]
        assert set(access) == {"robots", "tos", "enabled", "note"}, t["company"]
        assert isinstance(access["enabled"], bool)
        assert access["tos"] in {"allowed", "unreviewed", "restricted", "disallowed"}, t["company"]
        assert access["robots"].strip() and access["note"].strip(), t["company"]


def test_enabled_entries_are_verified_or_have_a_documented_reason(doc):
    for t in doc:
        if not t["access"]["enabled"]:
            continue
        note = t["access"]["note"].lower()
        assert "verified 2026-12-16" in note or "verified 2026-12-30" in note or "not re-verified" in note or "not live-verified" in note or "carried over" in note, t["company"]


def test_no_dead_token_is_enabled(merged):
    """A5: a dead (ats, slug) never stays enabled; corrected entries use a new ats/slug."""
    offenders = [t.company for t in merged
                 if t.access["enabled"] and (t.ats, t.params.get("slug")) in DEAD_TOKENS]
    assert offenders == []


def test_dead_tokens_that_were_in_the_config_are_all_dispositioned(merged):
    """Every dead token of config/companies.py is either corrected (other ats/slug) or disabled."""
    from config.companies import COMPANIES

    for c in COMPANIES:
        if (c["ats"], c["slug"]) in DEAD_TOKENS:
            t = merged.get(c["name"])
            assert t is not None and ((t.ats, t.params.get("slug")) != (c["ats"], c["slug"]) or not t.access["enabled"]), c["name"]


def test_smartrecruiters_stays_disabled_because_of_robots(merged):
    sr = [t for t in merged if t.ats == "smartrecruiters"]
    assert len(sr) == 4 and not any(t.access["enabled"] for t in sr)
    assert all("DISALLOWED" in t.access["robots"] for t in sr)


def test_workday_entries_are_complete(merged):
    for t in merged:
        if t.ats == "workday":
            assert {"slug", "wd_instance", "wd_board"} <= set(t.params), t.company
            assert t.params["host"] == f"{t.params['slug']}.{t.params['wd_instance']}.myworkdayjobs.com"


def test_no_personal_data_in_the_targets_file():
    text = ATS_FILE.read_text("utf-8")
    assert "@" not in text  # no emails / handles in a public file


def test_all_six_collectors_and_the_stage_are_discovered():
    found = discover_collectors()
    assert API_ATS <= set(found)
    errors = {k: v for k, v in discovery_errors().items() if "ats_" in k}
    assert errors == {}
    assert "detail_fetch" in [s.name for s in discover_stages()]
