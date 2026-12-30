"""Role Radar has two copies of its approved job boards: a set in radar.py and a
pattern in the edge worker. They must approve the same hosts, or a release that
passes the first check is refused by the second.
"""
import ast
import os
import re

_RADAR = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "projects", "role-radar"))


def _read(*parts):
    with open(os.path.join(_RADAR, *parts), encoding="utf-8") as handle:
        return handle.read()


def _python_hosts():
    for node in ast.parse(_read("radar.py")).body:
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", "") == "HOSTS" for t in node.targets):
            return set(ast.literal_eval(node.value))
    raise AssertionError("HOSTS not found in projects/role-radar/radar.py")


def _worker_pattern():
    found = re.search(r"/(\^https:.*?\\/)/\.test\(r\.url\)", _read("edge", "worker.mjs"))
    assert found, "URL pattern not found in projects/role-radar/edge/worker.mjs"
    return re.compile(found.group(1).replace("\\/", "/"))


def test_worker_approves_every_host_radar_approves():
    pattern = _worker_pattern()
    refused = sorted(h for h in _python_hosts() if not pattern.match(f"https://{h}/x"))
    assert not refused, f"approved by radar.py but refused by worker.mjs: {refused}"


def test_worker_refuses_other_hosts():
    pattern = _worker_pattern()
    for url in ("https://example.org/x", "https://jobs.ashbyhq.com.example.org/x",
                "http://jobs.ashbyhq.com/x", "javascript:false"):
        assert not pattern.match(url), url
