"""PRD #161 slice 2: per-call max_attempts and a public robots_allows()."""

from direct.http import PoliteClient
from direct.testing import FakeClock, FakeTransport, Reply

API = "https://api.example.test/v1/jobs"
ROBOTS = "https://api.example.test/robots.txt"


def make(tmp_path, **kw):
    transport = FakeTransport()
    clock = FakeClock()
    client = PoliteClient(transport, clock, cache_dir=tmp_path / "c", **kw)
    return client, transport, clock


# ------------------------------------------------------------ max_attempts ---

def test_per_call_max_attempts_one_makes_a_single_attempt(tmp_path):
    client, t, clock = make(tmp_path, max_attempts=3)
    t.add("GET", API, Reply(503))
    res = client.get(API, max_attempts=1)
    assert res.status == 503 and res.attempts == 1
    assert len(t.data_calls()) == 1


def test_per_call_max_attempts_two_stops_after_two(tmp_path):
    client, t, _ = make(tmp_path, max_attempts=3)
    t.add("GET", API, Reply(503))
    res = client.get(API, max_attempts=2)
    assert res.attempts == 2 and len(t.data_calls()) == 2


def test_per_call_value_can_lower_but_never_raise_the_client_policy(tmp_path):
    client, t, _ = make(tmp_path, max_attempts=2)
    t.add("GET", API, Reply(503))
    res = client.get(API, max_attempts=50)
    assert res.attempts == 2 and len(t.data_calls()) == 2  # R3: the client cap is a ceiling


def test_per_call_max_attempts_is_clamped_to_at_least_one(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", API, Reply(503))
    assert client.get(API, max_attempts=0).attempts == 1


def test_per_call_max_attempts_applies_to_429_too(tmp_path):
    client, t, _ = make(tmp_path, max_attempts=3)
    t.add("GET", API, Reply(429, headers={"Retry-After": "5"}))
    res = client.get(API, max_attempts=1)
    assert res.rate_limited and res.attempts == 1


def test_default_behaviour_is_unchanged_without_the_argument(tmp_path):
    client, t, _ = make(tmp_path, max_attempts=3)
    t.add("GET", API, Reply(503))
    res = client.get(API)
    assert res.attempts == 3 and len(t.data_calls()) == 3
    assert client.max_attempts == 3  # the per-call value never mutates the client


def test_post_accepts_max_attempts(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("POST", API, Reply(500))
    assert client.post(API, json={"a": 1}, max_attempts=1).attempts == 1


# ---------------------------------------------------------- robots_allows ---

def test_robots_allows_true_and_false_by_rule(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", ROBOTS, Reply(text="User-agent: *\nDisallow: /private/\n"))
    assert client.robots_allows("https://api.example.test/v1/jobs") is True
    assert client.robots_allows("https://api.example.test/private/x") is False
    assert t.data_calls() == []  # never touches the page itself
    assert len([c for c in t.calls if c.path == "/robots.txt"]) == 1  # fetched once, then cached


def test_robots_allows_when_no_robots_file(tmp_path):
    client, t, _ = make(tmp_path)  # unrouted robots.txt answers 404
    assert client.robots_allows(API) is True


def test_robots_allows_is_false_when_robots_is_unreachable(tmp_path):
    client, t, _ = make(tmp_path, max_attempts=2)
    t.add("GET", ROBOTS, Reply(503))
    assert client.robots_allows(API) is False


def test_robots_allows_is_false_on_a_challenge_or_rate_limit(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", ROBOTS, Reply(403, text="<html>Just a moment...</html>"))
    assert client.robots_allows(API) is False
    client2, t2, _ = make(tmp_path / "b", max_attempts=1)
    t2.add("GET", ROBOTS, Reply(429))
    assert client2.robots_allows(API) is False


def test_robots_allows_true_when_robots_are_not_respected(tmp_path):
    client, t, _ = make(tmp_path, respect_robots=False)
    assert client.robots_allows(API) is True
    assert t.calls == []


def test_robots_allows_rejects_other_schemes_and_agrees_with_request(tmp_path):
    client, t, _ = make(tmp_path)
    t.add("GET", ROBOTS, Reply(text="User-agent: *\nDisallow: /v1/\n"))
    t.add_json("GET", API, {})
    assert client.robots_allows("ftp://api.example.test/x") is False
    assert client.robots_allows(API) is False
    assert client.get(API).robots_disallowed  # the public answer matches what request() does
