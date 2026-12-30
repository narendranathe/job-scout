"""The "Send alerts" step of scrape-and-deploy.yml.

It runs on main only, after the feed health check and before the state is
saved, and it is the one step that is given the webhook. It can never fail the
job.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "scrape-and-deploy.yml"
ALERT_SECRETS = ("DISCORD_WEBHOOK_URL", "ALERT_SKIP_NO_SPONSORSHIP")


@pytest.fixture(scope="module")
def doc():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def steps(doc):
    return doc["jobs"]["scrape"]["steps"]


def _named(steps, name):
    matches = [s for s in steps if s.get("name") == name]
    assert len(matches) == 1, "expected exactly one step named %r" % name
    return matches[0]


@pytest.fixture(scope="module")
def step(steps):
    return _named(steps, "Send alerts")


def test_the_step_sits_between_the_health_check_and_the_state_save(steps, step):
    health = _named(steps, "Check feed health")
    save = _named(steps, "Save state")
    assert steps.index(health) < steps.index(step) < steps.index(save)


def test_the_step_runs_on_main_only_and_cannot_fail_the_job(step):
    # No status function, so it is also skipped when an earlier step failed.
    assert step["if"] == "github.ref == 'refs/heads/main'"
    assert step["run"].strip() == (
        'timeout 90 python main.py --send-alerts || echo "::warning::Alert step failed"')
    assert "continue-on-error" not in step
    assert step["working-directory"] == "backend"


def test_the_step_uses_the_database_that_is_scraped_and_saved(steps, step):
    scrape = next(s for s in steps if "Scrape all boards" in str(s.get("name")))
    assert step["env"]["DB_PATH"] == scrape["env"]["DB_PATH"]
    saved = _named(steps, "Save state")["with"]["path"].split()
    assert "backend/" + step["env"]["DB_PATH"] in saved


def test_only_the_alert_step_is_given_the_alert_secrets(doc, step):
    for name in ALERT_SECRETS:
        assert step["env"][name] == "${{ secrets.%s }}" % name
    others = []
    for job in doc["jobs"].values():
        others.append({k: v for k, v in job.items() if k != "steps"})
        others.extend(s for s in job["steps"] if s.get("name") != "Send alerts")
    others.append({k: v for k, v in doc.items() if k != "jobs"})
    for part in others:
        text = str(part)
        for name in ALERT_SECRETS:
            assert name not in text, "%s is given to %r" % (name, part.get("name", part))


def test_settings_come_from_variables_and_the_address_from_the_github_context(step):
    env = step["env"]
    assert env["DREAM_COMPANIES"] == "${{ vars.DREAM_COMPANIES }}"
    assert env["DREAM_ROLE_KEYWORDS"] == "${{ vars.DREAM_ROLE_KEYWORDS }}"
    assert env["DASHBOARD_URL"] == (
        "https://${{ github.repository_owner }}.github.io/${{ github.event.repository.name }}/")
    assert set(env) == {"DB_PATH", "DREAM_COMPANIES", "DREAM_ROLE_KEYWORDS",
                        "DASHBOARD_URL", *ALERT_SECRETS}


@pytest.mark.skipif(os.name == "nt" or not (shutil.which("bash") and shutil.which("timeout")),
                    reason="needs bash and timeout")
@pytest.mark.parametrize("exit_code, warned", [(0, False), (1, True), (124, True)])
def test_the_script_stays_green_whatever_the_command_does(tmp_path, step, exit_code, warned):
    fake = tmp_path / "python"
    fake.write_text('#!/bin/sh\necho "ran $*"\nexit %d\n' % exit_code)
    fake.chmod(0o755)
    env = {**os.environ, "PATH": "%s%s%s" % (tmp_path, os.pathsep, os.environ["PATH"])}

    res = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=str(tmp_path), env=env,
                         capture_output=True, text=True, timeout=60)

    assert res.returncode == 0, res.stdout + res.stderr
    assert "ran main.py --send-alerts" in res.stdout
    assert ("::warning::Alert step failed" in res.stdout) is warned
