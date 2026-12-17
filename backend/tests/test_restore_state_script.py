"""Tests for .github/scripts/restore_state.sh using a fake `gh` on PATH."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "restore_state.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None,
    reason="needs bash and jq",
)

FAKE_GH = """#!/usr/bin/env bash
echo "$@" >> "$FAKE_LOG"
if [ "$1" = "api" ]; then
  [ -n "${FAKE_API_FAIL:-}" ] && { echo "boom" >&2; exit 1; }
  page=""
  while [ $# -gt 0 ]; do
    if [ "$1" = "-F" ] && [[ "$2" == page=* ]]; then page="${2#page=}"; fi
    shift
  done
  f="$FAKE_DIR/page${page}.json"
  [ -f "$f" ] && cat "$f" || echo '{"artifacts":[]}'
elif [ "$1" = "run" ] && [ "$2" = "download" ]; then
  [ -n "${FAKE_DL_FAIL:-}" ] && exit 1
  dest=""
  while [ $# -gt 0 ]; do [ "$1" = "-D" ] && dest="$2"; shift; done
  [ -n "${FAKE_NO_DB:-}" ] || echo "sqlite-bytes" > "$dest/jobscout.db"
fi
"""


def art(run_id, created, branch="main", expired=False):
    return {"expired": expired, "created_at": created,
            "workflow_run": {"id": run_id, "head_branch": branch}}


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    fake = tmp_path / "fake"
    fake.mkdir()
    dest = tmp_path / "dest"
    e = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "FAKE_DIR": str(fake), "FAKE_LOG": str(tmp_path / "log"),
        "GH_REPO": "o/r", "DEFAULT_BRANCH": "main",
        "CURRENT_RUN_ID": "100", "DEST": str(dest),
    }
    for k in ("FAKE_API_FAIL", "FAKE_DL_FAIL", "FAKE_NO_DB"):
        e.pop(k, None)
    return e, fake, dest, tmp_path / "log"


def pages(fake, *page_lists):
    for i, arts in enumerate(page_lists, 1):
        (fake / f"page{i}.json").write_text(json.dumps({"artifacts": arts}))


def run(e):
    return subprocess.run(["bash", str(SCRIPT)], env=e, capture_output=True, text=True)


def downloaded_run(log):
    for line in log.read_text().splitlines():
        if line.startswith("run download"):
            return line.split()[2]
    return None


def test_restores_newest_artifact(env):
    e, fake, dest, log = env
    pages(fake, [art(7, "2026-01-01T00:00:00Z"), art(9, "2026-01-03T00:00:00Z"), art(8, "2026-01-02T00:00:00Z")])
    r = run(e)
    assert r.returncode == 0, r.stderr
    assert downloaded_run(log) == "9"
    assert (dest / "jobscout.db").exists()


def test_rerun_excludes_current_run(env):
    e, fake, dest, log = env
    pages(fake, [art(100, "2026-01-09T00:00:00Z"), art(90, "2026-01-01T00:00:00Z")])
    assert run(e).returncode == 0
    assert downloaded_run(log) == "90"


def test_skips_expired_and_other_branches(env):
    e, fake, dest, log = env
    pages(fake, [art(50, "2026-01-05T00:00:00Z", expired=True),
                 art(60, "2026-01-04T00:00:00Z", branch="feature"),
                 art(40, "2026-01-01T00:00:00Z")])
    assert run(e).returncode == 0
    assert downloaded_run(log) == "40"


def test_filters_across_pages(env):
    e, fake, dest, log = env
    pages(fake,
          [art(60, "2026-01-05T00:00:00Z", branch="feature")],
          [art(30, "2026-01-02T00:00:00Z")])
    assert run(e).returncode == 0
    assert downloaded_run(log) == "30"


def test_empty_history_starts_clean(env):
    e, fake, dest, log = env
    r = run(e)
    assert r.returncode == 0
    assert downloaded_run(log) is None
    assert not (dest / "jobscout.db").exists()


def test_api_failure_stops_the_scrape(env):
    e, fake, dest, log = env
    e["FAKE_API_FAIL"] = "1"
    r = run(e)
    assert r.returncode == 1
    assert "::error::" in r.stdout


def test_download_failure_stops_the_scrape(env):
    e, fake, dest, log = env
    pages(fake, [art(9, "2026-01-03T00:00:00Z")])
    e["FAKE_DL_FAIL"] = "1"
    assert run(e).returncode == 1


def test_artifact_without_database_fails(env):
    e, fake, dest, log = env
    pages(fake, [art(9, "2026-01-03T00:00:00Z")])
    e["FAKE_NO_DB"] = "1"
    assert run(e).returncode == 1
