"""Pins the container start command.

server.py starts the background scrape thread when it is imported. With
gunicorn --preload the import happens in the master process, so the thread
lives in the master and never ticks in the worker that serves requests. The
live /api/health then shows total_cycles 0 and a cache time that never moves.
"""
import json
import os
import re

DOCKERFILE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "Dockerfile")
)


def _instructions():
    """Return Dockerfile instructions with comments removed and continuation
    lines joined, so a flag named only inside a comment is not counted."""
    with open(DOCKERFILE, encoding="utf-8") as fh:
        raw = fh.read().splitlines()
    out, current = [], ""
    for line in raw:
        stripped = line.strip()
        if not current and (not stripped or stripped.startswith("#")):
            continue
        if stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            current += stripped[:-1] + " "
            continue
        out.append(current + stripped)
        current = ""
    if current:
        out.append(current.strip())
    return out


def _cmd_args():
    cmds = [i for i in _instructions() if re.match(r"CMD\s", i)]
    assert len(cmds) == 1, "expected exactly one CMD instruction"
    return json.loads(cmds[0][len("CMD"):].strip())


def test_cmd_starts_gunicorn_with_server_app():
    args = _cmd_args()
    assert args[0] == "gunicorn"
    assert "server:app" in args


def test_cmd_does_not_use_preload():
    # --preload imports the app in the master and the scrape thread never
    # runs in the worker. See the module docstring.
    assert "--preload" not in _cmd_args()


def test_cmd_keeps_a_single_worker():
    args = _cmd_args()
    assert args[args.index("--workers") + 1] == "1"
