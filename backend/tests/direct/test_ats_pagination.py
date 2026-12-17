"""Pagination end conditions and the REPORTED safety caps (A1 pagination end, A4)."""

from urllib.parse import parse_qs, urlsplit

from direct.collectors.ats_ashby import AshbyCollector
from direct.collectors.ats_bamboohr import BambooHRCollector
from direct.collectors.ats_greenhouse import GreenhouseCollector
from direct.collectors.ats_lever import LeverCollector
from direct.collectors.ats_smartrecruiters import SmartRecruitersCollector
from direct.testing import Reply
from tests.direct.test_ats_support import ctx, fx, jr, target

LEVER = "https://api.lever.co/v0/postings/acme*"
SR = "https://api.smartrecruiters.com/v1/companies/acme/postings*"


def _query(call):
    return {k: v[0] for k, v in parse_qs(urlsplit(call.url).query).items()}


def lever_job(n):
    return {"id": f"id-{n}", "text": f"Data Engineer {n}", "hostedUrl": f"https://jobs.lever.co/acme/id-{n}",
            "categories": {"location": "Remote"}, "createdAt": 1_790_000_000_000 + n}


# -------------------------------------------------------------------- lever --

def test_lever_pages_until_an_empty_page(fake_client):
    fake_client.transport.add("GET", LEVER, jr([lever_job(1), lever_job(2)]), jr([lever_job(3)]), jr([]))
    res = LeverCollector().collect(target("lever"), fake_client, ctx())
    assert (res.coverage.status, res.coverage.count) == ("ok", 3)
    skips = [_query(c)["skip"] for c in fake_client.transport.data_calls()]
    assert skips == ["0", "2", "3"]  # skip advances by what the server really returned
    assert "pages=3" in res.coverage.detail and "cap_hit" not in res.coverage.detail


def test_lever_safety_cap_is_reported_and_marks_the_board_incomplete(fake_client):
    pages = [jr([lever_job(i)]) for i in range(1, 10)]
    fake_client.transport.add("GET", LEVER, *pages)
    res = LeverCollector().collect(target("lever", max_pages=3), fake_client, ctx())
    assert res.coverage.count == 3 == len(res.roles)
    assert "cap_hit=max_pages=3" in res.coverage.detail
    assert res.coverage.status == "error"  # incomplete: reconcile_closed must not trust it
    assert len(fake_client.transport.data_calls()) == 3  # the cap really stops the requests


def test_lever_server_ignoring_skip_does_not_loop(fake_client):
    fake_client.transport.add("GET", LEVER, jr([lever_job(1)]))  # the same page forever
    res = LeverCollector().collect(target("lever"), fake_client, ctx())
    assert res.coverage.status == "ok" and res.coverage.count == 1
    assert "pagination_stalled" in res.coverage.detail
    assert len(fake_client.transport.data_calls()) == 2


def test_lever_failure_after_first_page_keeps_roles_but_is_not_ok(fake_client):
    fake_client.transport.add("GET", LEVER, jr([lever_job(1)]), Reply(status=429))
    res = LeverCollector().collect(target("lever"), fake_client, ctx())
    assert res.coverage.status == "rate_limited" and res.coverage.count == 0 and len(res.roles) == 1
    assert "partial=1 roles before failure" in res.coverage.detail


# ---------------------------------------------------------- smartrecruiters --

def test_smartrecruiters_pages_by_offset_until_total_found(fake_client):
    fake_client.transport.add("GET", SR, jr(fx("smartrecruiters_page1.json")), jr(fx("smartrecruiters_page2.json")))
    res = SmartRecruitersCollector().collect(target("smartrecruiters"), fake_client, ctx())
    assert (res.coverage.status, res.coverage.count) == ("ok", 3)
    offsets = [_query(c)["offset"] for c in fake_client.transport.data_calls()]
    assert offsets == ["0", "2"] and "total_found=3" in res.coverage.detail


def test_smartrecruiters_safety_cap_reported(fake_client):
    page1 = fx("smartrecruiters_page1.json")
    page1["totalFound"] = 500
    fake_client.transport.add("GET", SR, jr(page1), jr(fx("smartrecruiters_page2.json") | {"totalFound": 500}))
    res = SmartRecruitersCollector().collect(target("smartrecruiters", max_pages=1), fake_client, ctx())
    assert res.coverage.status == "error" and "cap_hit=max_pages=1 total_found=500" in res.coverage.detail
    assert len(fake_client.transport.data_calls()) == 1


def test_smartrecruiters_unknown_company_is_empty_with_a_note(fake_client):
    fake_client.transport.add("GET", SR, jr({"offset": 0, "limit": 100, "totalFound": 0, "content": []}))
    res = SmartRecruitersCollector().collect(target("smartrecruiters"), fake_client, ctx())
    assert res.coverage.status == "empty" and "unknown company slug" in res.coverage.detail


# ------------------------------------------------------ single-document boards --

def test_greenhouse_role_cap_reported(fake_client):
    board = fx("greenhouse_board.json")
    fake_client.transport.add("GET", "https://boards-api.greenhouse.io/v1/boards/acme/jobs*", jr(board))
    res = GreenhouseCollector().collect(target("greenhouse", max_roles=2), fake_client, ctx())
    assert res.coverage.status == "error" and len(res.roles) == 2
    assert "cap_hit=max_roles=2 board_total=3" in res.coverage.detail


def test_ashby_role_cap_reported(fake_client):
    fake_client.transport.add("GET", "https://api.ashbyhq.com/posting-api/job-board/acme*", jr(fx("ashby_board.json")))
    res = AshbyCollector().collect(target("ashby", max_roles=3), fake_client, ctx())
    assert res.coverage.status == "error" and "cap_hit=max_roles=3 board_total=4" in res.coverage.detail


def test_bamboohr_role_cap_reported(fake_client):
    fake_client.transport.add("GET", "https://acme.bamboohr.com/careers/list", jr(fx("bamboohr_list.json")))
    fake_client.transport.add("GET", "https://acme.bamboohr.com/careers/*/detail", Reply(status=404))
    res = BambooHRCollector().collect(target("bamboohr", max_roles=2), fake_client, ctx())
    assert res.coverage.status == "error" and "cap_hit=max_roles=2 board_total=3" in res.coverage.detail


def test_cap_hit_never_closes_roles_in_a_sweep(tmp_db, fake_client, synthetic_candidate, fixed_now):
    """The status stays non-ok on a capped board, so a role beyond the cap is not closed."""
    from direct import store
    from direct.pipeline import run_sweep

    fake_client.transport.add("GET", LEVER, jr([lever_job(1)]), jr([lever_job(2)]), jr([]))
    tgt = target("lever", company="Acme")
    run_sweep(tmp_db, [tgt], [LeverCollector()], [], fake_client, synthetic_candidate, fixed_now)
    assert store.count_roles(tmp_db, "status")  # 2 stored
    for _ in range(3):  # three capped runs in a row would close role 2 if the status were ok
        fake_client.transport.routes.clear()
        fake_client.transport.add("GET", LEVER, jr([lever_job(1)]), jr([lever_job(9)]), jr([lever_job(10)]))
        capped = target("lever", company="Acme", max_pages=1)
        run_sweep(tmp_db, [capped], [LeverCollector()], [], fake_client, synthetic_candidate, fixed_now)
    row = store.get_role(tmp_db, "https://jobs.lever.co/acme/id-2")
    assert row["closed_at"] is None
