import sys, os
from collections import Counter

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_platinum_companies_in_every_batch():
    from config.companies import get_batch, COMPANIES
    platinum = [c for c in COMPANIES if c.get("tier") == 0]
    assert len(platinum) >= 5, f"Expected at least 5 Platinum companies, got {len(platinum)}"
    for cycle in [1, 2, 3, 4, 5, 100]:
        batch = get_batch(cycle)
        batch_names = [c["name"] for c in batch]
        for co in platinum:
            assert co["name"] in batch_names, (
                f"Platinum company {co['name']} missing from cycle {cycle} batch"
            )


def test_fast_mode_includes_platinum():
    from config.companies import COMPANIES
    fast_companies = [c for c in COMPANIES if c.get("tier", 3) in (0, 1)]
    platinum = [c for c in COMPANIES if c.get("tier") == 0]
    assert len(platinum) >= 5
    for co in platinum:
        assert co in fast_companies


# ─── Workday entries must carry the URL triple the scraper needs ───
# Without slug + wd_instance + wd_board the Workday POST URL is malformed
# and every scrape attempt logs a 404. Catch missing fields at import time
# instead of in production logs.

def test_workday_companies_have_complete_url_triple():
    from config.companies import COMPANIES
    workday = [c for c in COMPANIES if c.get("ats") == "workday"]
    assert len(workday) > 0, "expected at least one workday entry"
    missing = []
    for co in workday:
        required = ("slug", "wd_instance", "wd_board")
        gaps = [k for k in required if not co.get(k)]
        if gaps:
            missing.append(f"{co.get('name', '?')}: missing {gaps}")
    assert not missing, "Workday entries with incomplete URL fields:\n  " + "\n  ".join(missing)


def test_workday_wd_instance_is_valid_subdomain():
    """Workday hosts companies under wd1.../wd2.../wd3.../wd5.../wd6.../wd103. ...
    A typo'd instance produces an unreachable DNS name. Restrict to the
    set that's actually been observed in the wild to make typos loud."""
    from config.companies import COMPANIES
    valid = {"wd1", "wd2", "wd3", "wd5", "wd6", "wd12", "wd101", "wd102", "wd103", "wd104", "wd105", "wd504"}
    bad = [
        f"{c.get('name')}: wd_instance={c.get('wd_instance')!r}"
        for c in COMPANIES
        if c.get("ats") == "workday" and c.get("wd_instance") not in valid
    ]
    assert not bad, (
        "Workday entries with unrecognized wd_instance — if Workday added a "
        "new instance prefix, extend the `valid` set in this test:\n  "
        + "\n  ".join(bad)
    )


def test_no_duplicate_company_names():
    """Catches the failure mode where a company is added to the list twice
    under different ATSes (e.g. Salesforce on playwright AND workday).
    Each name should appear exactly once."""
    from collections import Counter
    from config.companies import COMPANIES
    counts = Counter(c["name"] for c in COMPANIES)
    dupes = {n: c for n, c in counts.items() if c > 1}
    assert not dupes, f"Duplicate company names: {dupes}"


# ─── Public job boards read through the API ───
# Large employers that were marked for the browser although their board has a
# public API that an existing scraper reads. (ats, slug, tier)

READ_BY_API = {
    "OpenAI": ("ashby", "openai", 0),
    "Ramp": ("ashby", "ramp", 1),
    "DoorDash": ("greenhouse", "doordashusa", 1),
    "Wiz": ("greenhouse", "wizinc", 1),
    "Jane Street": ("greenhouse", "janestreet", 0),
    "AQR Capital": ("greenhouse", "aqr", 0),
    "Jump Trading": ("greenhouse", "jumptrading", 0),
    "IMC Trading": ("greenhouse", "imc", 0),
    "Bridgewater Associates": ("greenhouse", "bridgewater89", 0),
    "Flow Traders": ("greenhouse", "flowtraders", 0),
    "Salesforce": ("workday", "salesforce", 1),
    "Snowflake": ("ashby", "snowflake", 1),
}


def test_public_boards_are_read_by_api_and_keep_their_tier():
    from config.companies import COMPANIES
    by_name = {c["name"]: c for c in COMPANIES}
    got = {n: (by_name[n]["ats"], by_name[n]["slug"], by_name[n]["tier"]) for n in READ_BY_API}
    assert got == READ_BY_API


def test_salesforce_names_its_workday_board():
    from config.companies import COMPANIES
    [entry] = [c for c in COMPANIES if c["name"] == "Salesforce"]
    assert (entry["wd_instance"], entry["wd_board"]) == ("wd12", "External_Career_Site")


def test_every_api_company_has_a_supported_scraper_and_a_slug():
    from config.companies import COMPANIES
    from core import scrape_orchestrator

    scrape_orchestrator._load_scrapers()
    bad = [
        c["name"] for c in COMPANIES
        if c["ats"] != "playwright"
        and (c["ats"] not in scrape_orchestrator.SCRAPERS or not c.get("slug", "").strip())
    ]
    assert bad == []


def _browser_target_companies():
    """Company names that have a browser target. A target carries "company"
    when the name it stores on jobs differs from the one in COMPANIES."""
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS
    return {t.get("company", t["name"]) for t in PLAYWRIGHT_TARGETS}


def test_every_browser_company_has_a_target_or_is_listed_as_not_collected():
    from config.companies import COMPANIES
    from scrapers.playwright_scraper import NOT_COLLECTED

    covered = _browser_target_companies() | set(NOT_COLLECTED)
    missing = [c["name"] for c in COMPANIES if c["ats"] == "playwright" and c["name"] not in covered]
    assert missing == []


def test_not_collected_list_is_current_and_gives_reasons():
    from config.companies import COMPANIES
    from scrapers.playwright_scraper import NOT_COLLECTED

    browser = {c["name"] for c in COMPANIES if c["ats"] == "playwright"}
    assert set(NOT_COLLECTED) - browser == set()
    assert set(NOT_COLLECTED) & _browser_target_companies() == set()
    assert all(reason.strip() for reason in NOT_COLLECTED.values())


def test_no_company_is_both_api_scraped_and_a_browser_target():
    """A browser read that fails marks its company unread for the whole run, so
    a target left behind would stop an API company's jobs from ever closing."""
    from config.companies import COMPANIES
    from scrapers.playwright_scraper import PLAYWRIGHT_TARGETS

    api_names = {
        name
        for c in COMPANIES if c["ats"] != "playwright"
        for name in (c["name"], *c.get("former_names", []))
    }
    target_names = {t["name"] for t in PLAYWRIGHT_TARGETS} | _browser_target_companies()
    assert api_names & target_names == set()
    browser = {c["name"] for c in COMPANIES if c["ats"] == "playwright"}
    assert _browser_target_companies() - browser == set()


# ─── Companies that joined another one ───
# Their postings are on the other company's board, which is read once.

JOINED = {"dbt Labs": "Fivetran", "Dagster": "Prefect"}


@pytest.mark.parametrize("old, new", JOINED.items())
def test_a_company_that_joined_another_is_a_former_name_of_it(old, new):
    from config.companies import COMPANIES
    assert [c for c in COMPANIES if c["name"] == old] == []
    assert [c["name"] for c in COMPANIES if old in c.get("former_names", [])] == [new]


def test_no_board_is_read_twice():
    from config.companies import COMPANIES
    boards = Counter((c["ats"], c["slug"]) for c in COMPANIES if c["ats"] != "playwright")
    assert {board: n for board, n in boards.items() if n > 1} == {}


def test_a_former_name_belongs_to_one_company_and_to_no_current_one():
    """A full read closes the rows stored under a former name, so a former name
    that is also in use would close another company's postings."""
    from config.companies import COMPANIES
    former = [n for c in COMPANIES for n in c.get("former_names", [])]
    assert len(former) == len(set(former))
    assert set(former) & {c["name"] for c in COMPANIES} == set()
