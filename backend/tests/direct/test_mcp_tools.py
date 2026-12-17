"""Stream 04: every tool, happy path and error paths (offline, real SQLite file)."""

import json

import pytest

from direct import store
from direct.mcp_server import tools
from direct.mcp_server.tools import DEFAULT_LIMIT, MAX_LIMIT, TOOL_NAMES

from .test_mcp_support import URL, URL2, Clock, box, seed


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def tb(db_path, tmp_db, clock):
    seed(tmp_db, URL, score=0.9)
    seed(tmp_db, URL2, title="Analytics Engineer", company="OtherCo", score=0.7)
    return box(db_path, clock)


def assert_envelope(res):
    assert set(res) >= {"ok", "data"}
    assert isinstance(res["ok"], bool)
    json.dumps(res)  # JSON-serialisable
    if not res["ok"]:
        assert res["error"].startswith(res["error_code"] + ":")
    else:
        assert "error" not in res


def test_every_tool_returns_the_envelope(tb):
    calls = [
        tb.list_new_pass(), tb.search_roles("data"), tb.get_role(URL), tb.claim_role(URL, "agent-a"),
        tb.heartbeat_claim(URL, "agent-a"), tb.request_approval(URL, "agent-a", "n"), tb.coverage_report(),
        tb.release_role(URL, "agent-a"), tb.record_outcome(URL, "applied"), tb.get_role("https://nope.test/x"),
    ]
    for res in calls:
        assert_envelope(res)
    assert set(TOOL_NAMES) == {
        "list_new_pass", "search_roles", "get_role", "claim_role", "release_role", "heartbeat_claim",
        "request_approval", "coverage_report", "record_outcome",
    }


# ---- list_new_pass --------------------------------------------------------- #


def test_list_new_pass_orders_by_score_and_is_compact(tb):
    res = tb.list_new_pass()
    assert res["ok"]
    items = res["data"]["items"]
    assert [i["url"] for i in items] == [URL, URL2]
    first = items[0]
    assert first["verdict"] == "PASS" and first["score"] == 0.9
    assert first["description_excerpt"] == "Build pipelines with fakeskill-a."
    assert first["description_truncated"] is False
    assert first["claim"] is None
    assert "embedding" not in first and "description" not in first
    assert res["data"]["limit"] == DEFAULT_LIMIT and res["data"]["total"] == 2 and not res["data"]["has_more"]


def test_list_new_pass_filters(tb, tmp_db):
    seed(tmp_db, "https://jobs.example.test/role/3", verdict="MAYBE")
    seed(tmp_db, "https://jobs.example.test/role/4", status="applied")
    assert tb.list_new_pass()["data"]["total"] == 2  # MAYBE and applied excluded
    assert [i["url"] for i in tb.list_new_pass(min_score=0.8)["data"]["items"]] == [URL]
    assert tb.list_new_pass(min_score=5)["data"]["total"] == 0  # clamped to 1.0
    assert tb.list_new_pass(since="2026-12-17")["data"]["total"] == 0
    assert tb.list_new_pass(since="2026-12-16")["data"]["total"] == 2
    assert tb.list_new_pass(sort="newest")["ok"]


def test_list_new_pass_pagination_and_clamping(tb, tmp_db):
    for n in range(10, 15):
        seed(tmp_db, f"https://jobs.example.test/role/{n}", score=0.1 + n / 100)
    page = tb.list_new_pass(limit=3, offset=2)["data"]
    assert page["count"] == 3 and page["total"] == 7 and page["has_more"] is True
    assert tb.list_new_pass(limit=10_000)["data"]["limit"] == MAX_LIMIT
    assert tb.list_new_pass(limit=0)["data"]["limit"] == 1
    assert tb.list_new_pass(limit=-5)["data"]["limit"] == 1
    assert tb.list_new_pass(offset=-3)["data"]["offset"] == 0


@pytest.mark.parametrize(
    "kwargs",
    [{"limit": "many"}, {"limit": True}, {"since": "not-a-date"}, {"min_score": "high"}, {"min_score": [1]}, {"sort": "random"}],
)
def test_list_new_pass_invalid_arguments(tb, kwargs):
    res = tb.list_new_pass(**kwargs)
    assert not res["ok"] and res["error_code"] == "invalid_argument"


def test_list_new_pass_include_claimed(tb, clock):
    tb.claim_role(URL, "agent-a", 30)
    shown = {i["url"]: i for i in tb.list_new_pass()["data"]["items"]}
    assert shown[URL]["claim"]["by"] == "agent-a" and shown[URL]["claim"]["active"] is True
    assert shown[URL]["status"] == "claimed"
    hidden = tb.list_new_pass(include_claimed=False)["data"]
    assert [i["url"] for i in hidden["items"]] == [URL2] and hidden["total"] == 1
    clock.advance(minutes=31)  # lease lapsed: available again even though status is still 'claimed'
    again = tb.list_new_pass(include_claimed=False)["data"]
    assert {i["url"] for i in again["items"]} == {URL, URL2}


def test_closed_roles_are_not_listed(tb, tmp_db):
    tmp_db.execute("UPDATE roles SET closed_at = '2026-12-16T13:00:00Z' WHERE url = ?", (URL,))
    assert [i["url"] for i in tb.list_new_pass()["data"]["items"]] == [URL2]


def test_description_truncation_flag(db_path, tmp_db, clock):
    seed(tmp_db, URL, description="<p>" + "word " * 500 + "</p><script>evil()</script>")
    item = box(db_path, clock).list_new_pass()["data"]["items"][0]
    assert item["description_truncated"] is True
    assert len(item["description_excerpt"]) <= tools.EXCERPT_CHARS + 3
    assert "evil" not in item["description_excerpt"] and "<" not in item["description_excerpt"]
    full = box(db_path, clock).get_role(URL)["data"]
    assert full["description_truncated"] is False and len(full["description"]) > 2000


def test_get_role_description_cap(db_path, tmp_db, clock):
    seed(tmp_db, URL, description="x" * 30_000)
    data = box(db_path, clock).get_role(URL)["data"]
    assert data["description_truncated"] is True
    assert len(data["description"]) <= tools.FULL_DESCRIPTION_CHARS + 3


# ---- search_roles ---------------------------------------------------------- #


def test_search_roles(tb):
    res = tb.search_roles("engineer")
    assert res["data"]["total"] == 2
    assert [i["url"] for i in tb.search_roles("analytics")["data"]["items"]] == [URL2]
    assert [i["url"] for i in tb.search_roles("pipelines fakeskill-a")["data"]["items"]] == [URL, URL2]
    assert tb.search_roles("pipelines nonexistentword")["data"]["total"] == 0
    assert [i["url"] for i in tb.search_roles(company="otherco")["data"]["items"]] == [URL2]
    assert tb.search_roles(verdict="MAYBE")["data"]["total"] == 0
    assert tb.search_roles(verdict=["pass"])["data"]["total"] == 2
    assert tb.search_roles()["data"]["total"] == 2


def test_search_roles_is_injection_and_wildcard_safe(tb):
    assert tb.search_roles("%")["data"]["total"] == 0
    assert tb.search_roles("_")["data"]["total"] == 0
    assert tb.search_roles("'; DROP TABLE roles; --")["data"]["total"] == 0
    assert tb.search_roles(company="x' OR '1'='1")["data"]["total"] == 0
    assert tb.list_new_pass()["data"]["total"] == 2


@pytest.mark.parametrize(
    "kwargs",
    [{"verdict": "GREAT"}, {"verdict": 5}, {"verdict": ["PASS", 3]}, {"query": 5}, {"company": 5}, {"limit": {}}],
)
def test_search_roles_invalid_arguments(tb, kwargs):
    res = tb.search_roles(**kwargs)
    assert not res["ok"] and res["error_code"] == "invalid_argument"


def test_search_pagination_and_closed(tb, tmp_db):
    tmp_db.execute("UPDATE roles SET closed_at = '2026-12-16T13:00:00Z' WHERE url = ?", (URL2,))
    assert tb.search_roles()["data"]["total"] == 1
    assert tb.search_roles(include_closed=True)["data"]["total"] == 2
    res = tb.search_roles(include_closed=True, limit=1, offset=1)["data"]
    assert res["count"] == 1 and res["has_more"] is False


def test_claims_show_in_search(tb):
    tb.claim_role(URL, "agent-a")
    item = next(i for i in tb.search_roles("senior")["data"]["items"] if i["url"] == URL)
    assert item["claim"]["by"] == "agent-a" and item["status"] == "claimed"


# ---- get_role -------------------------------------------------------------- #


def test_get_role(tb):
    data = tb.get_role(URL)["data"]
    assert data["url"] == URL and data["reasons"][0]["rule"] == "pass"
    assert data["approval_pending"] is False and data["claim"] is None
    assert "embedding" not in data


@pytest.mark.parametrize("url", ["https://nope.test/x", "", None, 5, "x" * 5000, "a\x00b"])
def test_get_role_validates_url(tb, url):
    res = tb.get_role(url)
    assert not res["ok"] and res["error_code"] in ("not_found", "invalid_argument")


# ---- claim / release / heartbeat -------------------------------------------- #


def test_claim_release_roundtrip(tb, clock):
    res = tb.claim_role(URL, "agent-a", 45)
    assert res["ok"] and res["data"]["status"] == "claimed"
    claim = res["data"]["claim"]
    assert claim["by"] == "agent-a" and claim["active"] and claim["expires_at"] == "2026-12-16T12:45:00Z"
    other = tb.claim_role(URL, "agent-b")
    assert not other["ok"] and other["error_code"] == "already_claimed"
    assert other["data"]["claim"]["by"] == "agent-a"
    assert tb.claim_role(URL, "agent-a", 60)["ok"]  # same agent may renew (new lease)
    rel = tb.release_role(URL, "agent-a")
    assert rel["ok"] and rel["data"]["status"] == "digested"
    assert tb.claim_role(URL, "agent-b")["ok"]


def test_release_by_non_owner_rejected(tb):
    tb.claim_role(URL, "agent-a")
    res = tb.release_role(URL, "agent-b")
    assert not res["ok"] and res["error_code"] == "not_owner"
    assert tb.get_role(URL)["data"]["claim"]["by"] == "agent-a"  # still held


def test_release_unclaimed(tb):
    assert tb.release_role(URL, "agent-a")["error_code"] == "not_claimed"


def test_claim_expiry_and_holders_own_lease(tb, clock):
    tb.claim_role(URL, "agent-a", 10)
    clock.advance(minutes=9)
    assert tb.claim_role(URL, "agent-b", 1)["error_code"] == "already_claimed"  # contender's ttl is irrelevant
    clock.advance(minutes=2)  # 11 > holder's 10-minute lease
    won = tb.claim_role(URL, "agent-b", 5)
    assert won["ok"] and won["data"]["claim"]["by"] == "agent-b"
    assert tb.release_role(URL, "agent-a")["error_code"] == "not_owner"  # the old holder lost it


def test_heartbeat_extends_lease(tb, clock):
    tb.claim_role(URL, "agent-a", 10)
    clock.advance(minutes=8)
    hb = tb.heartbeat_claim(URL, "agent-a")
    assert hb["ok"] and hb["data"]["claim"]["expires_at"] == "2026-12-16T12:18:00Z"
    clock.advance(minutes=8)  # 16 min after claim but only 8 after heartbeat
    assert tb.claim_role(URL, "agent-b")["error_code"] == "already_claimed"


def test_heartbeat_lease_lost(tb, clock):
    assert tb.heartbeat_claim(URL, "agent-a")["error_code"] == "lease_lost"  # never claimed
    tb.claim_role(URL, "agent-a", 1)
    clock.advance(minutes=2)
    tb.claim_role(URL, "agent-b")
    assert tb.heartbeat_claim(URL, "agent-a")["error_code"] == "lease_lost"


def test_ttl_is_clamped(tb):
    low = tb.claim_role(URL, "agent-a", 0)
    assert low["data"]["claim"]["expires_at"] == "2026-12-16T12:01:00Z"
    high = tb.claim_role(URL2, "agent-a", 10**9)
    assert high["data"]["claim"]["expires_at"] == "2026-12-17T12:00:00Z"
    assert tb.claim_role(URL, "agent-a", "soon")["error_code"] == "invalid_argument"
    assert tb.claim_role(URL, "agent-a", True)["error_code"] == "invalid_argument"


@pytest.mark.parametrize("agent", [None, "", "a" * 65, "has space", "semi;colon", "-leading", "new\nline", 5, "ünï"])
def test_agent_id_validation(tb, agent):
    for res in (tb.claim_role(URL, agent), tb.release_role(URL, agent), tb.heartbeat_claim(URL, agent),
                tb.request_approval(URL, agent, "x")):
        assert not res["ok"] and res["error_code"] == "invalid_argument"
    assert tb.get_role(URL)["data"]["claim"] is None


def test_agent_id_accepts_realistic_ids(tb):
    assert tb.claim_role(URL, "claude-code:session_01.abc@host")["ok"]
    assert tb.claim_role(URL2, "a" * 64)["ok"]


def test_claim_unknown_and_finished_roles(tb, tmp_db):
    assert tb.claim_role("https://nope.test/x", "agent-a")["error_code"] == "not_found"
    store.set_status(tmp_db, URL, "applied")
    assert tb.claim_role(URL, "agent-a")["error_code"] == "role_finished"
    tmp_db.execute("UPDATE roles SET closed_at = '2026-12-16T13:00:00Z' WHERE url = ?", (URL2,))
    assert tb.claim_role(URL2, "agent-a")["error_code"] == "role_closed"


def test_claim_does_not_touch_other_roles(tb):
    tb.claim_role(URL, "agent-a")
    assert tb.get_role(URL2)["data"]["claim"] is None


# ---- request_approval ------------------------------------------------------- #


def test_request_approval(tb, clock):
    assert tb.request_approval(URL, "agent-a", "ready")["error_code"] == "not_owner"  # not claimed
    tb.claim_role(URL, "agent-a", 10)
    clock.advance(minutes=5)
    res = tb.request_approval(URL, "agent-a", "tailored resume attached\x1b[31m")
    assert res["ok"] and res["data"]["status"] == "awaiting_approval"
    assert "next_step" in res["data"]
    assert tb.request_approval(URL, "agent-b", "x")["error_code"] == "not_owner"
    assert tb.get_role(URL)["data"]["status"] == "awaiting_approval"
    # the request refreshed the lease so the human has time
    assert res["data"]["claim"]["expires_at"] == "2026-12-16T12:15:00Z"
    # the holder renewing its claim keeps awaiting_approval
    renew = tb.claim_role(URL, "agent-a", 30)
    assert renew["ok"] and renew["data"]["status"] == "awaiting_approval"
    assert tb.claim_role(URL, "agent-b")["error_code"] == "already_claimed"


def test_request_approval_validates(tb, tmp_db):
    tb.claim_role(URL, "agent-a")
    assert tb.request_approval(URL, "agent-a", 5)["error_code"] == "invalid_argument"
    assert tb.request_approval("https://nope.test/x", "agent-a", "")["error_code"] == "not_found"
    assert tb.request_approval(URL, "agent-a", "n" * 10_000)["ok"]  # clipped, not rejected


# ---- coverage_report -------------------------------------------------------- #


def test_coverage_report_without_runs(tb):
    data = tb.coverage_report()["data"]
    assert data["last_run"] is None and data["roles"]["open"] == 2
    assert data["roles"]["by_verdict"] == {"PASS": 2}


def test_coverage_report_with_runs(tb, tmp_db):
    def cov(statuses):
        return {
            "schema_version": 1,
            "targets": [{"company": c, "ats": "examplehub", "status": s, "count": n, "http_status": 200, "detail": "d\x1b[0m"}
                        for c, s, n in statuses],
            "flags": {"candidate_is_example": True, "degraded": ["semantic: embedder missing"]},
            "stages_run": ["knockouts_title"],
            "errors": [{"kind": "collector"}],
            "summary": {"targets": len(statuses), "status_counts": {}},
        }

    store.record_run(tmp_db, "2026-12-16T06:00:00Z", cov([("A", "ok", 40), ("B", "ok", 10)]), 3, {})
    store.record_run(tmp_db, "2026-12-16T10:00:00Z", cov([("A", "ok", 5), ("B", "blocked", 0), ("C", "not_found", 0)]), 1,
                     {"collect.x": 1}, mode="fast")
    data = tb.coverage_report()["data"]["last_run"]
    assert data["mode"] == "fast" and data["pass_count"] == 1 and data["error_count"] == 1
    assert data["flags"]["degraded"] == ["semantic: embedder missing"]
    assert {p["company"] for p in data["problems"]} == {"B", "C"}
    assert {(a["kind"], a["company"]) for a in data["alarms"]} == {
        ("count_drop", "A"), ("new_failure", "B"), ("token_404", "C")}
    assert "\x1b" not in json.dumps(data)
    assert data["problems_truncated"] is False and data["alarms_total"] == 3


def test_coverage_report_bounds(tb, tmp_db):
    targets = [{"company": f"Co{i}", "ats": "x", "status": "blocked", "count": 0} for i in range(120)]
    store.record_run(tmp_db, "2026-12-16T10:00:00Z", {"targets": targets, "summary": {}}, 0, {})
    data = tb.coverage_report()["data"]["last_run"]
    assert len(data["problems"]) == tools.MAX_PROBLEM_TARGETS and data["problems_total"] == 120
    assert data["problems_truncated"] is True and len(data["alarms"]) <= tools.MAX_ALARMS


# ---- robustness -------------------------------------------------------------- #


def test_storage_errors_become_structured_failures(tmp_path):
    bad = tmp_path / "missing-dir" / "x" / "db"
    (tmp_path / "missing-dir").write_text("a file, so the parent cannot be created")
    res = tools.Toolbox(bad).list_new_pass()
    assert not res["ok"] and res["error_code"] == "storage_error"


def test_tools_never_raise_on_garbage(tb):
    for res in (tb.record_outcome(None, None), tb.claim_role({}, []), tb.search_roles(query=object()),
                tb.get_role([]), tb.request_approval(URL, "agent-a", note=b"bytes")):
        assert_envelope(res)
        assert not res["ok"]
