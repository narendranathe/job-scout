"""Shared helpers for the stream-01 tests (no tests in here)."""

import json
from datetime import datetime, timezone
from pathlib import Path

from direct.collectors.base import CollectContext
from direct.models import Target
from direct.testing import Reply

FIXTURES = Path(__file__).parent / "fixtures" / "ats"
NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)


def fx(name):
    return json.loads((FIXTURES / name).read_text("utf-8"))


def ctx(**flags):
    return CollectContext(now=NOW, flags=dict(flags))


def target(ats, company="Acme", **params):
    params.setdefault("slug", "acme")
    return Target(company, ats, tier=1, params=params)


def jr(payload, status=200, **kw):
    return Reply(status=status, json=payload, **kw)


def entry_of(result):
    return result.coverage


def data_calls(client):
    return client.transport.data_calls()
