"""Shared helpers for the stream-02 (hard portals) tests.  Contains no tests."""

from datetime import datetime, timezone
from pathlib import Path

from direct.collectors.base import CollectContext
from direct.testing import Reply

FIXTURES = Path(__file__).parent / "fixtures" / "portals"
NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
DISALLOW_ALL = "User-agent: *\nDisallow: /\n"


def ctx() -> CollectContext:
    return CollectContext(now=NOW)


def fx(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fx_text(name: str) -> str:
    return (FIXTURES / name).read_text("utf-8")


def json_reply(name: str, status: int = 200, **kw) -> Reply:
    return Reply(status=status, body=fx(name), headers={"Content-Type": "application/json"}, **kw)


def xml_reply(name: str, status: int = 200) -> Reply:
    return Reply(status=status, body=fx(name), headers={"Content-Type": "application/xml"})


def html_reply(name: str, status: int = 200) -> Reply:
    return Reply(status=status, body=fx(name), headers={"Content-Type": "text/html; charset=utf-8"})


def refuse_all(transport, host: str, status: int, **headers) -> None:
    """Every data request to ``host`` answers ``status`` (robots.txt stays unrouted => 404 => allowed)."""
    transport.add("GET", f"https://{host}/*", Reply(status=status, text="refused", headers=dict(headers)))


def disallow_robots(transport, host: str) -> None:
    transport.add("GET", f"https://{host}/robots.txt", Reply(status=200, text=DISALLOW_ALL,
                                                            headers={"Content-Type": "text/plain"}))
