"""Direct Sourcing's files are made to be published, so it leaves private
companies out: it asks them nothing and exports none of their rows."""

from direct import store
from direct.config import load_targets
from direct.exporters.public import query_public_roles
from direct.exporters.shards import query_roles
from direct.models import NormalizedRole
from direct.pipeline import run_sweep

PRIVATE_TARGETS = ("Microsoft", "Morgan Stanley", "Capital One", "Salesforce", "Snowflake")


def test_a_sweep_asks_a_private_company_nothing(monkeypatch, tmp_db, fake_client,
                                                synthetic_candidate, fixed_now):
    monkeypatch.setenv("COLLECT_PRIVATE", "1")  # not even where the main scraper reads them
    targets = [t for t in load_targets() if t.company in PRIVATE_TARGETS]
    assert len(targets) == len(PRIVATE_TARGETS) and all(t.enabled for t in targets)
    asked = []

    class Reader:
        def collect(self, target, client, ctx):
            asked.append(target.company)
            raise AssertionError("a private company must not be read")

    collectors = {t.ats: [Reader()] for t in targets}

    result = run_sweep(tmp_db, targets, collectors, [], fake_client, synthetic_candidate,
                       fixed_now)

    assert asked == [] and fake_client.total_requests == 0
    assert {(e["company"], e["status"]) for e in result.coverage["targets"]} == {
        (name, "restricted") for name in PRIVATE_TARGETS}
    assert result.errors == []


def test_verify_targets_leaves_private_companies_out():
    from direct.commands.verify_targets import without_private

    kept = {t.company for t in without_private(load_targets())}

    assert not kept & set(PRIVATE_TARGETS)
    assert {"Stripe", "Netflix"} <= kept


def test_no_public_direct_output_lists_a_private_companys_role(tmp_db):
    """A database from an earlier sweep may still hold them."""
    for n, company in enumerate(("Acme", "Microsoft", "Snowflake")):
        url = f"https://jobs.example.test/{n}"
        store.upsert_role(tmp_db, NormalizedRole(url=url, company=company, title="Data Engineer",
                                                 ats="examplehub"), "2026-12-16T06:00:00Z")
        store.set_verdict(tmp_db, url, "PASS", score=0.9, reasons=[])

    rows, total = query_roles(tmp_db, ["PASS"])

    assert total == 1 and [r["company"] for r in rows] == ["Acme"]
    assert [r["company"] for r in query_public_roles(tmp_db)] == ["Acme"]
    assert query_roles(tmp_db, ["PASS"], company="Microsoft") == ([], 0)
