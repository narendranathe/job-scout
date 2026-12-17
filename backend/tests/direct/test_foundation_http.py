import pytest

from direct.http import (
    USER_AGENT,
    BudgetExceeded,
    PoliteClient,
    RequestsTransport,
    parse_retry_after,
)
from direct.testing import (
    FakeClock,
    FakeTransport,
    Reply,
    UnroutedRequest,
    error_reply,
    timeout_reply,
)

API = "https://api.example.test/v1/jobs"


def make(tmp_path, **kw):
    transport = FakeTransport()
    clock = FakeClock()
    client = PoliteClient(transport, clock, cache_dir=tmp_path / "c", **kw)
    return client, transport, clock


def test_ok_json_and_headers(tmp_path):
    client, t, clock = make(tmp_path)
    t.add_json("GET", API, {"jobs": [1, 2]})
    res = client.get(API)
    assert res.ok and res.status == 200 and res.json() == {"jobs": [1, 2]}
    assert res.suggested_status == "ok"
    data = t.data_calls()
    assert len(data) == 1
    assert data[0].headers["User-Agent"] == USER_AGENT
    assert USER_AGENT == "JobScoutDirect/1.0 (personal job-search tool)"


def test_identity_headers_cannot_be_overridden(tmp_path):
    client, t, _ = make(tmp_path)
    for bad in ("User-Agent", "cookie", "Authorization"):
        with pytest.raises(ValueError):
            client.get(API, headers={bad: "x"})
    assert t.calls == []


def test_robots_disallow_means_zero_data_requests(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", "https://api.example.test/robots.txt", Reply(text="User-agent: *\nDisallow: /v1/\n"))
    t.add_json("GET", API, {"jobs": []})
    res = client.get(API)
    assert res.robots_disallowed and not res.ok
    assert res.suggested_status == "robots_disallowed"
    assert [c.path for c in t.calls] == ["/robots.txt"]
    assert t.data_calls() == []


def test_robots_for_our_agent_specifically_and_allow(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", "https://api.example.test/robots.txt",
          Reply(text="User-agent: JobScoutDirect\nDisallow: /private\n\nUser-agent: *\nDisallow: /\n"))
    t.add_json("GET", API, {"ok": 1})
    assert client.get(API).ok
    assert client.get("https://api.example.test/private/x").robots_disallowed


def test_robots_fetched_once_per_host_and_cached_on_disk(tmp_path):
    client, t, clock = make(tmp_path)
    t.add_json("GET", API + "*", {"a": 1})
    client.get(API)
    client.get(API, params={"page": 2})
    robots_calls = [c for c in t.calls if c.path == "/robots.txt"]
    assert len(robots_calls) == 1
    # a brand new client within 24h reuses the on-disk robots cache
    t2 = FakeTransport()
    t2.add_json("GET", API + "*", {"a": 1})
    c2 = PoliteClient(t2, clock, cache_dir=tmp_path / "c")
    c2.get(API, params={"x": 1})
    assert [c.path for c in t2.calls if c.path == "/robots.txt"] == []
    # after 24h it is fetched again
    clock.advance(86400 + 1)
    c3 = PoliteClient(t2, clock, cache_dir=tmp_path / "c")
    c3.get(API, params={"x": 2})
    assert len([c for c in t2.calls if c.path == "/robots.txt"]) == 1


def test_robots_unreachable_assumes_disallow_without_data_request(tmp_path):
    client, t, _ = make(tmp_path, max_attempts=2)
    t.add("GET", "https://api.example.test/robots.txt", 503)
    t.add_json("GET", API, {})
    res = client.get(API)
    assert res.robots_disallowed and "unreachable" in res.error
    assert t.data_calls() == []


def test_robots_403_is_treated_as_unavailable_but_challenge_blocks(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", "https://api.example.test/robots.txt", 403)
    t.add_json("GET", API, {"x": 1})
    assert client.get(API).ok
    client2, t2, _ = make(tmp_path / "b")
    t2.add("GET", "https://api.example.test/robots.txt", Reply(403, text="<html>Just a moment...</html>"))
    t2.add_json("GET", API, {"x": 1})
    res = client2.get(API)
    assert res.blocked and t2.data_calls() == []


def test_429_honors_retry_after_via_fake_clock_without_sleeping(tmp_path):
    client, t, clock = make(tmp_path)
    t.add("GET", API, Reply(429, headers={"Retry-After": "7"}), Reply(200, json={"ok": True}))
    res = client.get(API)
    assert res.ok and res.attempts == 2
    assert any(abs(s - 7) < 1e-9 for s in clock.sleeps)  # waited at least Retry-After
    assert clock.total_slept >= 7


def test_429_exhausted_is_rate_limited_and_host_cools_down(tmp_path):
    client, t, clock = make(tmp_path, max_attempts=3)
    t.add("GET", API, Reply(429, headers={"Retry-After": "5"}))
    res = client.get(API)
    assert res.rate_limited and not res.ok and res.suggested_status == "rate_limited"
    assert res.attempts == 3 and res.retry_after == 5
    before = len(t.data_calls())
    again = client.get(API, params={"p": 2})
    assert again.rate_limited and len(t.data_calls()) == before  # no hammering during cooldown
    clock.advance(6)
    t.routes.clear()
    t.add_json("GET", API + "*", {"ok": 1})
    assert client.get(API, params={"p": 3}).ok


def test_429_with_huge_retry_after_gives_up_without_sleeping_it(tmp_path):
    client, t, clock = make(tmp_path)
    t.add("GET", API, Reply(429, headers={"Retry-After": "3600"}))
    res = client.get(API)
    assert res.rate_limited and res.attempts == 1
    assert clock.total_slept < 5


def test_retry_after_http_date():
    assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT", 0.0) is not None
    assert parse_retry_after("12", 0.0) == 12.0
    assert parse_retry_after("nonsense", 0.0) is None


def test_403_is_blocked_not_retried(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", API, 403)
    res = client.get(API)
    assert res.blocked and not res.ok and res.suggested_status == "blocked"
    assert len(t.data_calls()) == 1 and res.attempts == 1


def test_401_blocked_and_blocked_streak_short_circuits(tmp_path):
    client, t, _ = make(tmp_path, block_threshold=3)
    t.add("GET", API + "*", 401)
    for i in range(3):
        assert client.get(API, params={"i": i}).blocked
    n = len(t.data_calls())
    res = client.get(API, params={"i": 99})
    assert res.blocked and len(t.data_calls()) == n


def test_challenge_page_on_200_is_blocked(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", API, Reply(200, text="<html><title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/x'></script></html>"))
    res = client.get(API)
    assert res.blocked and res.challenge and not res.ok


def test_json_body_mentioning_captcha_is_not_a_challenge(tmp_path):
    client, t, _ = make(tmp_path)
    t.add_json("GET", API, {"description": "just a moment... captcha px-captcha"})
    assert client.get(API).ok


def test_5xx_retried_with_exponential_backoff_then_error(tmp_path):
    client, t, clock = make(tmp_path, respect_robots=False, min_interval=0)
    t.add("GET", API, 503)
    res = client.get(API)
    assert not res.ok and res.status == 503 and res.attempts == 3
    assert res.suggested_status == "error"
    assert clock.sleeps == [1.0, 2.0]


def test_timeout_and_transport_errors(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", API, timeout_reply())
    res = client.get(API)
    assert res.timed_out and res.status == 0 and res.suggested_status == "timeout" and res.attempts == 3
    client2, t2, _ = make(tmp_path / "x")
    t2.add("GET", API, error_reply(), Reply(200, json={"k": 1}))
    res2 = client2.get(API)
    assert res2.ok and res2.attempts == 2


def test_404_is_not_found(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", API, 404)
    res = client.get(API)
    assert res.suggested_status == "not_found" and res.attempts == 1


def test_rate_limiter_spaces_requests_per_host(tmp_path):
    client, t, clock = make(tmp_path, respect_robots=False)
    t.add_json("GET", API + "*", {})
    start = clock.time()
    for i in range(4):
        client.get(API, params={"i": i}, use_cache=False)
    assert clock.time() - start >= 3.0 - 1e-6  # >= 1 req/s
    # per-host override
    c2, t2, clk2 = make(tmp_path / "o", respect_robots=False, host_intervals={"api.example.test": 0.1})
    t2.add_json("GET", API + "*", {})
    s = clk2.time()
    for i in range(4):
        c2.get(API, params={"i": i}, use_cache=False)
    assert clk2.time() - s < 1.0


def test_crawl_delay_is_honored(tmp_path):
    client, t, clock = make(tmp_path)
    t.add("GET", "https://api.example.test/robots.txt", Reply(text="User-agent: *\nCrawl-delay: 4\n"))
    t.add_json("GET", API + "*", {})
    client.get(API, params={"a": 1})
    t0 = clock.time()
    client.get(API, params={"a": 2})
    assert clock.time() - t0 >= 4.0 - 1e-6


def test_cache_hit_and_conditional_request(tmp_path):
    client, t, clock = make(tmp_path)
    t.add("GET", API, Reply(200, json={"v": 1}, headers={"ETag": '"abc"', "Last-Modified": "Mon, 01 Jan 2026 00:00:00 GMT"}))
    first = client.get(API)
    assert first.ok and not first.from_cache
    second = client.get(API)
    assert second.ok and second.from_cache and second.json() == {"v": 1} and second.status == 200
    cond = t.data_calls()[-1]
    assert cond.headers["If-None-Match"] == '"abc"'
    assert cond.headers["If-Modified-Since"] == "Mon, 01 Jan 2026 00:00:00 GMT"
    assert len(t.data_calls()) == 2  # revalidation is still a (cheap) request


def test_cache_ttl_serves_without_any_request(tmp_path):
    client, t, clock = make(tmp_path, cache_ttl=600)
    t.add_json("GET", API, {"v": 1})
    client.get(API)
    before = client.total_requests
    res = client.get(API)
    assert res.from_cache and client.total_requests == before
    clock.advance(601)
    t.routes.clear()
    t.add_json("GET", API, {"v": 2})
    assert client.get(API).json() == {"v": 2}


def test_cache_keyed_by_method_url_and_body(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("POST", API, lambda call: Reply(200, json={"echo": call.json}))
    assert client.post(API, json={"q": "a"}).json() == {"echo": {"q": "a"}}
    assert client.post(API, json={"q": "b"}).json() == {"echo": {"q": "b"}}
    assert client.post(API, json={"q": "a"}).json() == {"echo": {"q": "a"}}
    assert t.data_calls()[0].headers["Content-Type"] == "application/json"


def test_failures_are_not_cached(tmp_path):
    client, t, _ = make(tmp_path, max_attempts=1)
    t.add("GET", API, 500, Reply(200, json={"ok": 1}))
    assert not client.get(API).ok
    assert client.get(API).json() == {"ok": 1}


def test_budget_guard_counts_every_transport_call(tmp_path):
    client, t, _ = make(tmp_path, max_requests=3)
    t.add_json("GET", API + "*", {})
    client.get(API, params={"i": 1})  # robots + data = 2
    assert client.total_requests == 2
    assert client.request_counts["api.example.test"] == 2
    client.get(API, params={"i": 2})  # 3
    with pytest.raises(BudgetExceeded):
        client.get(API, params={"i": 3})
    assert client.total_requests == 3


def test_unrouted_requests_fail_loudly(tmp_path):
    client, t, _ = make(tmp_path)
    with pytest.raises(UnroutedRequest):
        client.get("https://nowhere.example.test/x")


def test_redirects_are_followed_hop_by_hop_through_the_gate(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", "https://a.example.test/jobs", Reply(301, headers={"Location": "https://b.example.test/jobs"}))
    t.add("GET", "https://b.example.test/robots.txt", Reply(text="User-agent: *\nDisallow: /jobs\n"))
    t.add_json("GET", "https://b.example.test/jobs", {"x": 1})
    res = client.get("https://a.example.test/jobs")
    assert res.robots_disallowed
    assert t.calls_to("b.example.test")[-1].path == "/robots.txt"


def test_redirect_ok_and_post_becomes_get(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("POST", "https://a.example.test/s", Reply(302, headers={"Location": "/final"}))
    t.add_json("GET", "https://a.example.test/final", {"done": True})
    res = client.post("https://a.example.test/s", json={"q": 1})
    assert res.ok and res.json() == {"done": True}


def test_non_http_scheme_rejected(tmp_path):
    client, t, _ = make(tmp_path)
    res = client.get("file:///etc/passwd")
    assert not res.ok and t.calls == []


def test_requests_transport_never_stores_cookies():
    jar_session = RequestsTransport()._get_session()
    jar_session.cookies.set("sid", "secret")
    assert "sid" not in [c.name for c in jar_session.cookies]


def test_default_construction_is_lazy():
    client = PoliteClient()  # must not import requests or open a session
    assert client.total_requests == 0
