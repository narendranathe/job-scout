"""Shared helpers for the stream-04 (MCP server) tests.  Contains no tests."""

from datetime import datetime, timedelta, timezone

from direct import store
from direct.mcp_server.tools import Toolbox
from direct.models import NormalizedRole

T0 = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
URL = "https://jobs.example.test/role/1"
URL2 = "https://jobs.example.test/role/2"


class Clock:
    """Mutable fake clock: ``clock()`` returns the current datetime."""

    def __init__(self, start=T0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now = self.now + timedelta(**delta)


def seed(conn, url=URL, *, company="ExampleCo", title="Senior Data Engineer", verdict="PASS", score=0.9,
         status="digested", description="<p>Build <b>pipelines</b> with fakeskill-a.</p>", location="Remote",
         now=T0, **extra):
    role = NormalizedRole(url=url, company=company, title=title, location=location, ats="examplehub",
                          description=description)
    store.upsert_role(conn, role, now, verdict=verdict, score=score, status=status,
                      reasons=[{"stage": "semantic", "rule": "pass", "detail": "synthetic reason"}], **extra)
    return url


def box(db_path, clock=None):
    return Toolbox(db_path, clock=clock or Clock())


def mint(conn, url, clock):
    """The human side: what ``python -m direct approve`` does after confirmation."""
    from direct.commands.approve import mint_code

    return mint_code(conn, url, clock())
