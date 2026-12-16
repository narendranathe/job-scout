"""Offline test helpers: FakeTransport, FakeClock, make_candidate, routes files.

Nothing here sleeps or touches the network.  Safe to import from production
code paths (``sweep --fixtures-dir`` uses it) because it has no heavy imports.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Union
from urllib.parse import urlsplit

from direct.http import TransportError, TransportResponse, TransportTimeout


class FakeClock:
    """Deterministic clock: ``sleep`` advances time instantly and is recorded."""

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self._now = float(start)
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self._now

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.sleeps.append(float(seconds))
            self._now += float(seconds)

    def advance(self, seconds: float) -> None:
        self._now += float(seconds)

    @property
    def total_slept(self) -> float:
        return sum(self.sleeps)


class UnroutedRequest(AssertionError):
    """A test made a request no route covers (tests must be offline & explicit)."""


@dataclass
class Reply:
    """One scripted response.  ``exc`` raises instead of responding."""

    status: int = 200
    json: Any = None
    text: Optional[str] = None
    body: Optional[bytes] = None
    headers: dict = field(default_factory=dict)
    exc: Optional[Exception] = None

    def to_response(self, url: str) -> TransportResponse:
        headers = dict(self.headers)
        if self.body is not None:
            body = self.body
        elif self.json is not None:
            body = json.dumps(self.json).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        elif self.text is not None:
            body = self.text.encode("utf-8")
            headers.setdefault("Content-Type", "text/html; charset=utf-8")
        else:
            body = b""
        return TransportResponse(status=self.status, headers=headers, body=body, url=url)


def reply(status: int = 200, **kw: Any) -> Reply:
    return Reply(status=status, **kw)


def timeout_reply() -> Reply:
    return Reply(exc=TransportTimeout("simulated timeout"))


def error_reply() -> Reply:
    return Reply(exc=TransportError("simulated connection error"))


@dataclass
class RecordedCall:
    method: str
    url: str
    headers: dict
    body: Optional[bytes]

    @property
    def path(self) -> str:
        return urlsplit(self.url).path

    @property
    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None


_ReplyLike = Union[Reply, int, Callable[[RecordedCall], Reply]]


class FakeTransport:
    """Route table ``(method, url-pattern) -> scripted replies``.

    Patterns: exact URL, ``fnmatch`` glob (``*``), or a compiled regex.  First
    matching route wins.  Several replies for one route are served in order and
    the last one repeats (sticky) unless ``sticky=False``, in which case an
    exhausted route raises :class:`UnroutedRequest`.  A reply may be a
    ``Reply``, an int status, or ``callable(RecordedCall) -> Reply``.
    Unrouted ``/robots.txt`` requests answer 404 ("no robots file") so the
    polite client works without ceremony; any other unrouted request raises.
    If a reply carries an ``ETag`` and the request sends a matching
    ``If-None-Match`` the transport answers 304 like a real server.
    """

    def __init__(self) -> None:
        self.routes: list[dict] = []
        self.calls: list[RecordedCall] = []

    def add(self, method: str, pattern: Union[str, "re.Pattern[str]"], *replies: _ReplyLike, sticky: bool = True) -> "FakeTransport":
        if not replies:
            replies = (Reply(),)
        self.routes.append(
            {"method": method.upper(), "pattern": pattern, "replies": list(replies), "sticky": sticky, "i": 0}
        )
        return self

    def add_json(self, method: str, pattern: str, payload: Any, status: int = 200, headers: Optional[dict] = None) -> "FakeTransport":
        return self.add(method, pattern, Reply(status=status, json=payload, headers=headers or {}))

    # -- introspection helpers ------------------------------------------------
    def data_calls(self) -> list[RecordedCall]:
        """Every call except robots.txt fetches."""
        return [c for c in self.calls if c.path != "/robots.txt"]

    def calls_to(self, host: str) -> list[RecordedCall]:
        return [c for c in self.calls if urlsplit(c.url).netloc.lower() == host.lower()]

    # -- Transport protocol ---------------------------------------------------
    @staticmethod
    def _matches(pattern, url: str) -> bool:
        if isinstance(pattern, re.Pattern):
            return pattern.search(url) is not None
        return url == pattern or fnmatch.fnmatchcase(url, pattern)

    def request(self, method, url, headers, body, timeout) -> TransportResponse:
        call = RecordedCall(method.upper(), url, dict(headers), body)
        self.calls.append(call)
        for route in self.routes:
            if route["method"] != call.method or not self._matches(route["pattern"], url):
                continue
            replies = route["replies"]
            idx = route["i"]
            if idx >= len(replies):
                if route["sticky"]:
                    idx = len(replies) - 1
                else:
                    raise UnroutedRequest(f"route exhausted: {call.method} {url}")
            route["i"] += 1
            item = replies[idx]
            rep = item(call) if callable(item) else (Reply(status=item) if isinstance(item, int) else item)
            if rep.exc is not None:
                raise rep.exc
            etag = rep.headers.get("ETag") or rep.headers.get("etag")
            sent = {k.lower(): v for k, v in call.headers.items()}
            if etag and sent.get("if-none-match") == etag and rep.status == 200:
                return TransportResponse(304, {"ETag": etag}, b"", url)
            return rep.to_response(url)
        if urlsplit(url).path == "/robots.txt":
            return TransportResponse(404, {}, b"", url)
        raise UnroutedRequest(f"no route for {call.method} {url}")

    # -- fixtures-dir support -------------------------------------------------
    @classmethod
    def from_routes_file(cls, directory: Union[str, Path]) -> "FakeTransport":
        """Build from ``<dir>/routes.json``: a list of
        ``{"method": "GET", "url": "<glob>", "status": 200, "file": "x.json" |
        "json": {...} | "text": "...", "headers": {...}}`` (optionally
        ``"replies": [ ...same keys... ]`` for sequences)."""
        directory = Path(directory)
        spec = json.loads((directory / "routes.json").read_text("utf-8"))
        transport = cls()
        for item in spec:
            entries = item.get("replies") or [item]
            replies = []
            for e in entries:
                kw: dict[str, Any] = {"status": int(e.get("status", 200)), "headers": e.get("headers", {})}
                if "file" in e:
                    kw["body"] = (directory / e["file"]).read_bytes()
                    if str(e["file"]).endswith(".json"):
                        kw["headers"] = {"Content-Type": "application/json", **kw["headers"]}
                elif "json" in e:
                    kw["json"] = e["json"]
                elif "text" in e:
                    kw["text"] = e["text"]
                replies.append(Reply(**kw))
            transport.add(item.get("method", "GET"), item["url"], *replies)
        return transport


def load_fixture_json(path: Union[str, Path]) -> Any:
    return json.loads(Path(path).read_text("utf-8"))


# --------------------------------------------------------------------------- #
# Synthetic candidate (obviously fake values; R5)
# --------------------------------------------------------------------------- #

SYNTHETIC_CANDIDATE: dict = {
    "lane_titles": ["data engineer", "analytics engineer", "ml engineer", "ai engineer"],
    "title_reject_terms": ["intern", "recruiter"],
    "seniority": {
        "min": "senior",
        "max": "staff",
        "junior_terms": ["junior", "entry level"],
        "manager_terms": ["manager", "director"],
    },
    "locations": {
        "allow_countries": ["Testland"],
        "allow_remote": True,
        "relocate": False,
        "reject_terms": ["onsite-only-fakeville"],
    },
    "work_authorization": {
        "needs_sponsorship": True,
        "refusal_phrases": ["no fake sponsorship"],
        "clearance_terms": ["fake clearance"],
        "citizenship_terms": ["fake citizenship"],
    },
    "comp": {
        "target": 111111,
        "relaxed_floor": 99999,
        "currency": "FKE",
        "knockout_when_disclosed_below_floor": True,
    },
    "skills": {
        "claimed": ["fakeskill-a", "fakeskill-b"],
        "in_progress": ["fakeskill-c"],
        "never_claim": ["fakeskill-never"],
        "hard_gaps": ["fakeskill-gap"],
        "hard_gap_required_threshold": 1,
    },
    "thresholds": {"pass": 0.6, "lane_floor": 0.3},
    "models": {
        "embedder": "none",
        "embedder_name": "fake-embedder",
        "rerank_model": "fake-rerank",
        "ollama_host": "http://127.0.0.1:1",
    },
}


def make_candidate(**overrides: Any):
    """Build a synthetic :class:`direct.config.Candidate` in code.

    ``overrides`` replace top-level sections wholesale or, for dict sections,
    are merged key-by-key: ``make_candidate(comp={"relaxed_floor": 1})``.
    """
    from direct.config import candidate_from_dict

    data = json.loads(json.dumps(SYNTHETIC_CANDIDATE))
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key].update(value)
        else:
            data[key] = value
    return candidate_from_dict(data, source="<synthetic>", is_example=False)
