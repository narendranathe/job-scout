"""Tests for the Pages deploy retry and the data push in scrape-and-deploy.yml.

About one scheduled run in five used to fail in the deploy job with
"Fetching artifact metadata failed" from actions/deploy-pages, although the
scrape had passed. The deploy job now retries that one action once, and the
scrape job rebases onto main before it pushes the data commit so a main that
moved during the scrape does not reject the push.

The workflow is checked as parsed YAML (and with actionlint when it is
installed). The commit step is also run for real, offline, against a local bare
repository, because the rebase-then-push order is the part a YAML check cannot
prove.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "scrape-and-deploy.yml"
DATA_FILE = "frontend/public/api-data.json"

FIRST_ID = "deployment"
RETRY_ID = "retry"


@pytest.fixture(scope="module")
def doc():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def deploy_job(doc):
    return doc["jobs"]["deploy"]


@pytest.fixture(scope="module")
def deploy_steps(deploy_job):
    return deploy_job["steps"]


@pytest.fixture(scope="module")
def scrape_steps(doc):
    return doc["jobs"]["scrape"]["steps"]


def _condition(step):
    """The step's `if` with the optional ${{ }} wrapper and extra spaces removed."""
    cond = str(step.get("if", "")).strip()
    match = re.fullmatch(r"\$\{\{(.*)\}\}", cond, flags=re.S)
    if match:
        cond = match.group(1)
    return re.sub(r"\s+", " ", cond).strip()


def _deploy_pages_steps(steps):
    return [s for s in steps if str(s.get("uses", "")).startswith("actions/deploy-pages@v4")]


def _step_with_id(steps, step_id):
    matches = [s for s in steps if s.get("id") == step_id]
    assert len(matches) == 1, "expected exactly one step with id %r" % step_id
    return matches[0]


def _is_true(value):
    return value is True or str(value).strip().lower() == "true"


# ------------------------------------------------------------ the workflow file

def test_workflow_parses_and_actionlint_accepts_it_when_installed():
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert set(parsed["jobs"]) == {"scrape", "deploy"}
    exe = shutil.which("actionlint")
    if exe is None:
        pytest.skip("actionlint is not installed (structure checked with yaml.safe_load)")
    res = subprocess.run([exe, str(WORKFLOW)], capture_output=True, text=True, timeout=60)  # pragma: no cover
    assert res.returncode == 0, res.stdout  # pragma: no cover


# ------------------------------------------------------------ deploy retry

def test_first_deploy_step_keeps_its_id_and_continues_on_error(deploy_steps):
    deploys = _deploy_pages_steps(deploy_steps)
    assert len(deploys) == 2, "one first attempt and one retry"
    first = deploys[0]
    assert first.get("id") == FIRST_ID
    assert _is_true(first.get("continue-on-error"))
    assert "if" not in first, "the first attempt always runs"


def test_retry_runs_only_when_the_first_attempt_failed(deploy_steps):
    first, retry = _deploy_pages_steps(deploy_steps)
    assert retry.get("id") == RETRY_ID
    assert deploy_steps.index(retry) > deploy_steps.index(first)
    cond = _condition(retry)
    assert "steps.%s.outcome == 'failure'" % FIRST_ID in cond
    assert "||" not in cond
    # The retry must not fail the job by itself, so the guard step can report both failures.
    assert _is_true(retry.get("continue-on-error"))


def test_a_short_wait_comes_between_the_attempts(deploy_steps):
    first, retry = _deploy_pages_steps(deploy_steps)
    waits = [s for s in deploy_steps if "sleep" in str(s.get("run", ""))]
    assert len(waits) == 1
    wait = waits[0]
    assert re.search(r"\bsleep 45\b", wait["run"])
    assert _condition(wait) == _condition(retry)
    assert deploy_steps.index(first) < deploy_steps.index(wait) < deploy_steps.index(retry)


def test_final_guard_fails_the_job_when_both_attempts_failed(deploy_steps):
    guard = deploy_steps[-1]
    assert "uses" not in guard, "the guard is a plain script step"
    cond = _condition(guard)
    assert "steps.%s.outcome == 'failure'" % FIRST_ID in cond
    assert "steps.%s.outcome == 'failure'" % RETRY_ID in cond
    assert "&&" in cond and "||" not in cond, "fail only when both failed"
    script = guard["run"]
    assert "::error::" in script
    assert re.search(r"^\s*exit 1\s*$", script, flags=re.M)
    assert "githubstatus.com" in script, "the message should point at the usual cause"


def test_environment_url_uses_the_output_of_whichever_attempt_succeeded(deploy_job):
    env = deploy_job["environment"]
    assert env["name"] == "github-pages"
    url = env["url"]
    assert "steps.%s.outputs.page_url" % FIRST_ID in url
    assert "steps.%s.outputs.page_url" % RETRY_ID in url
    assert "||" in url


def test_nothing_else_is_retried_or_made_optional(doc):
    optional = []
    for job_name, job in doc["jobs"].items():
        for step in job["steps"]:
            if _is_true(step.get("continue-on-error")):
                optional.append((job_name, step.get("id")))
    assert optional == [("deploy", FIRST_ID), ("deploy", RETRY_ID)]
    assert not _deploy_pages_steps(doc["jobs"]["scrape"]["steps"])


def test_deploy_job_keeps_its_other_steps(deploy_steps):
    uses = [str(s.get("uses", "")) for s in deploy_steps]
    assert any(u.startswith("actions/checkout@") for u in uses)
    assert any(u.startswith("actions/setup-node@") for u in uses)
    assert any(u.startswith("actions/upload-pages-artifact@") for u in uses)
    assert any("npm" in str(s.get("run", "")) and "build" in str(s.get("run", "")) for s in deploy_steps)
    assert uses.index(next(u for u in uses if u.startswith("actions/upload-pages-artifact@"))) < \
        deploy_steps.index(_step_with_id(deploy_steps, FIRST_ID))


# ------------------------------------------------------------ data commit

def _commit_step(scrape_steps):
    matches = [s for s in scrape_steps if "git commit" in str(s.get("run", ""))]
    assert len(matches) == 1, "expected exactly one step that commits the data"
    return matches[0]


def test_commit_step_rebases_onto_main_before_it_pushes(scrape_steps):
    script = _commit_step(scrape_steps)["run"]
    assert "git pull --rebase origin main" in script
    assert script.index("git commit") < script.index("git pull --rebase origin main") < script.index("git push")


def test_data_commit_message_still_carries_both_skip_tags(scrape_steps):
    script = _commit_step(scrape_steps)["run"]
    commit_line = next(line for line in script.splitlines() if "git commit" in line)
    assert "[skip ci]" in commit_line
    assert "[skip render]" in commit_line
    assert commit_line.lstrip().startswith("git commit -m \"data: ")


# ---------------------------------------------- running the commit step offline

needs_git = pytest.mark.skipif(shutil.which("git") is None or shutil.which("bash") is None,
                               reason="needs git and bash")


def _git(cwd, *args, env, check=True):
    return subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True, text=True, check=check)


@pytest.fixture
def git_env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Test Person",
        "GIT_AUTHOR_EMAIL": "person@example.test",
        "GIT_COMMITTER_NAME": "Test Person",
        "GIT_COMMITTER_EMAIL": "person@example.test",
    })
    return env


@pytest.fixture
def repos(tmp_path, git_env):
    """A bare 'origin' on main and a runner clone, as actions/checkout leaves it."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(origin), env=git_env)
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", str(origin), str(seed), env=git_env)
    _git(seed, "checkout", "-b", "main", env=git_env, check=False)
    (seed / "frontend" / "public").mkdir(parents=True)
    (seed / DATA_FILE).write_text('{"stats": {"total_jobs": 1}}\n')
    (seed / "notes.txt").write_text("first\n")
    _git(seed, "add", "-A", env=git_env)
    _git(seed, "commit", "-m", "seed", env=git_env)
    _git(seed, "push", "-u", "origin", "main", env=git_env)
    runner = tmp_path / "runner"
    _git(tmp_path, "clone", str(origin), str(runner), env=git_env)
    return {"origin": origin, "seed": seed, "runner": runner}


def _run_commit_step(scrape_steps, runner, git_env, tmp_path):
    script = tmp_path / "commit-step.sh"
    script.write_text(_commit_step(scrape_steps)["run"])
    # GitHub runs a bare `run:` block with `bash -e`.
    return subprocess.run(["bash", "-e", str(script)], cwd=str(runner), env=git_env,
                          capture_output=True, text=True, timeout=120)


def _origin_log(origin, git_env):
    return _git(origin, "log", "--format=%s", "main", env=git_env).stdout.splitlines()


@needs_git
def test_push_succeeds_when_main_moved_during_the_scrape(repos, scrape_steps, git_env, tmp_path):
    (repos["runner"] / DATA_FILE).write_text('{"stats": {"total_jobs": 7}}\n')
    # Someone else lands a commit on main while the scrape is still running.
    (repos["seed"] / "notes.txt").write_text("second\n")
    _git(repos["seed"], "commit", "-am", "other change", env=git_env)
    _git(repos["seed"], "push", "origin", "main", env=git_env)

    res = _run_commit_step(scrape_steps, repos["runner"], git_env, tmp_path)

    assert res.returncode == 0, res.stdout + res.stderr
    log = _origin_log(repos["origin"], git_env)
    assert log[0].startswith("data: 7 jobs")
    assert "[skip ci]" in log[0] and "[skip render]" in log[0]
    assert "other change" in log, "the other commit must stay on main"
    shown = _git(repos["origin"], "show", "main:" + DATA_FILE, env=git_env).stdout
    assert '"total_jobs": 7' in shown


@needs_git
def test_push_still_works_when_main_did_not_move(repos, scrape_steps, git_env, tmp_path):
    (repos["runner"] / DATA_FILE).write_text('{"stats": {"total_jobs": 9}}\n')
    res = _run_commit_step(scrape_steps, repos["runner"], git_env, tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert _origin_log(repos["origin"], git_env)[0].startswith("data: 9 jobs")


@needs_git
def test_nothing_is_committed_when_the_feed_did_not_change(repos, scrape_steps, git_env, tmp_path):
    before = _origin_log(repos["origin"], git_env)
    res = _run_commit_step(scrape_steps, repos["runner"], git_env, tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert _origin_log(repos["origin"], git_env) == before


@needs_git
def test_step_fails_loudly_when_the_rebase_cannot_finish(repos, scrape_steps, git_env, tmp_path):
    (repos["runner"] / DATA_FILE).write_text('{"stats": {"total_jobs": 7}}\n')
    # Another commit changes the same lines of the same file, so the rebase conflicts.
    (repos["seed"] / DATA_FILE).write_text('{"stats": {"total_jobs": 3}}\n')
    _git(repos["seed"], "commit", "-am", "conflicting change", env=git_env)
    _git(repos["seed"], "push", "origin", "main", env=git_env)
    before = _origin_log(repos["origin"], git_env)

    res = _run_commit_step(scrape_steps, repos["runner"], git_env, tmp_path)

    assert res.returncode != 0
    assert _origin_log(repos["origin"], git_env) == before, "nothing may be pushed after a failed rebase"


def test_the_scrape_job_is_allowed_thirty_minutes(doc):
    """Long enough for every board in one run; a runaway run is still stopped."""
    assert doc["jobs"]["scrape"]["timeout-minutes"] == 30
