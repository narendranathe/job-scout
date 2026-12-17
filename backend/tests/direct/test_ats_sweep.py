"""The real collectors inside a real sweep: coverage rows, persistence, first_seen_at (A6)."""

from datetime import timedelta

from direct import store
from direct.collectors.base import discover_collectors
from direct.models import Target
from direct.pipeline import run_sweep
from direct.stages.base import discover_stages
from direct.testing import Reply
from tests.direct.test_ats_support import fx, jr


def routes(client):
    t = client.transport
    t.add("GET", "https://boards-api.greenhouse.io/v1/boards/acme/jobs*", jr(fx("greenhouse_board.json")))
    t.add("GET", "https://api.ashbyhq.com/posting-api/job-board/acme*", jr(fx("ashby_board.json")))
    t.add("GET", "https://api.lever.co/v0/postings/acme*", jr(fx("lever_page1.json")), jr([]))
    t.add("POST", "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/ext/jobs", jr(fx("workday_paypal_list.json")))
    t.add("GET", "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/ext/job/*", Reply(status=404))


TARGETS = [
    Target("GhCo", "greenhouse", 1, {"slug": "acme"}),
    Target("AbCo", "ashby", 1, {"slug": "acme"}),
    Target("LvCo", "lever", 1, {"slug": "acme"}),
    Target("WdCo", "workday", 1, {"slug": "acme", "wd_instance": "wd5", "wd_board": "ext"}),
    Target("SrCo", "smartrecruiters", 1, {"slug": "acme"}, access={"enabled": False, "note": "robots"}),
]


def sweep(conn, client, candidate, now):
    return run_sweep(conn, TARGETS, discover_collectors(), discover_stages(), client, candidate, now)


def test_all_collectors_run_through_the_pipeline(tmp_db, fake_client, synthetic_candidate, fixed_now):
    routes(fake_client)
    res = sweep(tmp_db, fake_client, synthetic_candidate, fixed_now)
    status = {t["company"]: (t["status"], t["count"]) for t in res.coverage["targets"]}
    assert status == {"GhCo": ("ok", 3), "AbCo": ("ok", 4), "LvCo": ("ok", 1), "WdCo": ("ok", 5), "SrCo": ("restricted", 0)}
    assert res.errors == [] or all(e["kind"] != "collector" for e in res.errors)
    assert store.count_roles(tmp_db, "ats") == {"greenhouse": 3, "ashby": 4, "lever": 1, "workday": 5}


def test_first_seen_at_is_set_once_by_the_store_and_posted_at_is_the_employers(tmp_db, fake_client, synthetic_candidate, fixed_now):
    routes(fake_client)
    sweep(tmp_db, fake_client, synthetic_candidate, fixed_now)
    rows = {r["url"]: r for r in store.list_roles(tmp_db, limit=100)}
    gh = next(r for r in rows.values() if r["title"] == "Deal Desk Manager, AMER")
    first_seen = gh["first_seen_at"]
    assert first_seen == "2026-12-16T12:00:00Z"
    assert gh["posted_at"] and gh["posted_at"] < first_seen  # the employer's date, long before we saw it
    assert (gh["comp_min"], gh["comp_max"]) == (142000, 185000)
    wd = next(r for r in rows.values() if r["ats"] == "workday")
    assert wd["posted_at"] is None  # Workday list = relative text only; detail_fetch fills the date later

    later = fixed_now + timedelta(hours=6)
    fake_client.transport.calls.clear()
    sweep(tmp_db, fake_client, synthetic_candidate, later)
    again = store.get_role(tmp_db, gh["url"])
    assert again["first_seen_at"] == first_seen and again["last_seen_at"] == "2026-12-16T18:00:00Z"
    assert again["posted_at"] == gh["posted_at"]


def test_a_vanished_role_is_closed_only_after_two_clean_runs(tmp_db, fake_client, synthetic_candidate, fixed_now):
    routes(fake_client)
    sweep(tmp_db, fake_client, synthetic_candidate, fixed_now)
    fake_client.transport.routes.clear()
    board = fx("greenhouse_board.json")
    board["jobs"] = board["jobs"][:2]
    fake_client.transport.add("GET", "https://boards-api.greenhouse.io/v1/boards/acme/jobs*", jr(board))
    gone = [Target("GhCo", "greenhouse", 1, {"slug": "acme"})]
    run_sweep(tmp_db, gone, discover_collectors(), [], fake_client, synthetic_candidate, fixed_now + timedelta(hours=1))
    run_sweep(tmp_db, gone, discover_collectors(), [], fake_client, synthetic_candidate, fixed_now + timedelta(hours=2))
    closed = [r for r in store.list_roles(tmp_db, limit=100) if r["closed_at"]]
    assert [r["title"].strip() for r in closed] == ["Account Executive, UK"]
