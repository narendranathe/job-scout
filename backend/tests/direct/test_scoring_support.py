"""Shared helpers for the stream-03 (scoring) tests.  Contains no tests."""

import json
from datetime import datetime, timezone
from pathlib import Path

from direct.collectors.base import CollectResult
from direct.http import PoliteClient
from direct.models import CoverageEntry, NormalizedRole, PipelineRole
from direct.stages.base import StageContext
from direct.testing import FakeClock, FakeTransport, Reply

FIXTURES = Path(__file__).parent / "fixtures" / "scoring"
NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)


def make_pr(title="Senior Data Engineer", location="Remote", description="", url=None, **kw) -> PipelineRole:
    role_kw = {k: kw.pop(k) for k in ("comp_min", "comp_max", "remote", "extra") if k in kw}
    role = NormalizedRole(
        url=url or f"https://jobs.example.test/{abs(hash((title, location, description))) % 10**9}",
        company="ExampleCo", title=title, location=location, ats="examplehub", description=description, **role_kw,
    )
    return PipelineRole(role, is_new=True, **kw)


def make_ctx(conn, client, candidate, **run_flags) -> StageContext:
    return StageContext(conn=conn, candidate=candidate, client=client, now=NOW, run_flags=dict(run_flags))


def load_roles() -> list[NormalizedRole]:
    data = json.loads((FIXTURES / "roles.json").read_text("utf-8"))
    return [
        NormalizedRole(url=d["url"], company="ExampleCo", title=d["title"], location=d["location"],
                       ats="examplehub", description=d["description"], comp_min=d.get("comp_min"),
                       comp_max=d.get("comp_max"))
        for d in data
    ]


def profile_path(tmp_path=None) -> str:
    return str(FIXTURES / "profile.txt")


class FixedCollector:
    """Returns a fixed list of roles for any target; no HTTP."""

    ats = "examplehub"
    order = 0

    def __init__(self, roles):
        self.roles = roles

    def collect(self, target, client, ctx):
        return CollectResult(list(self.roles), CoverageEntry(target.company, target.ats, "ok", http_status=200))


def chat_reply(fit=80, strengths=("builds pipelines",), risks=(), knockouts_missed=(), raw=None) -> Reply:
    content = raw if raw is not None else json.dumps(
        {"fit": fit, "strengths": list(strengths), "risks": list(risks), "knockouts_missed": list(knockouts_missed)}
    )
    return Reply(json={"message": {"role": "assistant", "content": content}})


def ollama_client(tmp_path, *chat_replies, embed=None):
    """A PoliteClient configured like the real local one, over a FakeTransport."""
    transport = FakeTransport()
    if chat_replies:
        transport.add("POST", "http://ollama.test:11434/api/chat", *chat_replies)
    if embed is not None:
        transport.add("POST", "http://ollama.test:11434/api/embed", *([embed] if not isinstance(embed, (list, tuple)) else embed))
    client = PoliteClient(transport, FakeClock(), cache_dir=tmp_path / "ollama-cache", cache=False,
                          respect_robots=False, min_interval=0.0, max_attempts=1)
    return client, transport
