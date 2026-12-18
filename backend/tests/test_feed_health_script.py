"""Tests for .github/scripts/check_feed_health.sh.

The script runs after the scrape and before the commit step. It warns when
many companies failed and refuses to publish a feed that shrank sharply
against the committed one.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "check_feed_health.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None,
    reason="needs bash and jq",
)


def feed(active, companies, **extra):
    """A feed shaped like export_data.export(): the job list is capped at 500
    but total_active counts every active job."""
    data = {
        "jobs": [],
        "total_active": active,
        "stats": {"total_jobs": min(active, 500), "companies_tracked": companies},
    }
    data.update(extra)
    return data


@pytest.fixture
def env(tmp_path):
    e = {k: v for k, v in os.environ.items()
         if k not in ("NEW_FEED", "PREV_FEED", "STATS_FILE", "FORCE_COMMIT",
                      "MAX_ERRORED_COMPANIES", "MAX_SHRINK_PERCENT")}
    e["NEW_FEED"] = str(tmp_path / "new.json")
    e["PREV_FEED"] = str(tmp_path / "prev.json")
    return e


def write(path, data):
    Path(path).write_text(data if isinstance(data, str) else json.dumps(data))


def run(e):
    return subprocess.run(["bash", str(SCRIPT)], env=e, capture_output=True, text=True)


def check(e, prev, new, **overrides):
    if prev is not None:
        write(e["PREV_FEED"], prev)
    write(e["NEW_FEED"], new)
    e.update({k: str(v) for k, v in overrides.items()})
    return run(e)


# ------------------------------------------------------------ shrink guard

def test_big_drop_in_active_jobs_is_refused(env):
    r = check(env, feed(800, 57), feed(400, 57))
    assert r.returncode == 1
    assert "::error::" in r.stdout
    assert "800" in r.stdout and "400" in r.stdout
    assert "force_commit" in r.stdout


def test_big_drop_in_companies_is_refused(env):
    r = check(env, feed(800, 57), feed(800, 40))
    assert r.returncode == 1
    assert "::error::" in r.stdout
    assert "57" in r.stdout and "40" in r.stdout


def test_small_drop_passes(env):
    r = check(env, feed(800, 57), feed(700, 52))
    assert r.returncode == 0, r.stdout
    assert "::error::" not in r.stdout


def test_growth_and_no_change_pass(env):
    assert check(env, feed(800, 57), feed(900, 60)).returncode == 0
    assert check(env, feed(800, 57), feed(800, 57)).returncode == 0


def test_exactly_the_limit_passes_and_one_past_it_fails(env):
    assert check(env, feed(800, 57), feed(600, 57)).returncode == 0      # 25% drop
    assert check(env, feed(800, 57), feed(599, 57)).returncode == 1      # just over


def test_an_empty_new_feed_is_refused(env):
    r = check(env, feed(800, 57), feed(0, 0))
    assert r.returncode == 1


def test_limit_can_be_changed_with_an_env_variable(env):
    assert check(env, feed(800, 57), feed(700, 57), MAX_SHRINK_PERCENT=10).returncode == 1
    assert check(env, feed(800, 57), feed(400, 57), MAX_SHRINK_PERCENT=60).returncode == 0


def test_older_feed_without_total_active_uses_the_job_count(env):
    old = {"jobs": [{"company": f"C{i % 20}"} for i in range(500)],
           "stats": {"total_jobs": 500}}
    # 500 jobs in 20 companies before; now 200 jobs in 20: refused on jobs.
    new = {"jobs": [{"company": f"C{i % 20}"} for i in range(200)],
           "stats": {"total_jobs": 200}}
    assert check(env, old, new).returncode == 1
    # The company count falls back to distinct companies in the job list.
    new = {"jobs": [{"company": f"C{i % 5}"} for i in range(500)],
           "stats": {"total_jobs": 500}}
    assert check(env, old, new).returncode == 1


# -------------------------------------------------- nothing to compare with

def test_missing_previous_feed_passes(env):
    r = check(env, None, feed(500, 50))
    assert r.returncode == 0, r.stdout
    assert "::error::" not in r.stdout


def test_empty_previous_feed_passes(env):
    # `git show` of a path that was never committed leaves an empty file.
    assert check(env, "", feed(500, 50)).returncode == 0


def test_unreadable_previous_feed_passes_with_a_warning(env):
    r = check(env, "{not json", feed(500, 50))
    assert r.returncode == 0
    assert "::warning::" in r.stdout


def test_previous_feed_with_no_jobs_passes(env):
    assert check(env, feed(0, 0), feed(10, 3)).returncode == 0


def test_unset_previous_feed_variable_passes(env):
    env.pop("PREV_FEED")
    write(env["NEW_FEED"], feed(500, 50))
    assert run(env).returncode == 0


# ----------------------------------------------------------- the new feed

def test_missing_new_feed_fails(env):
    r = run(env)
    assert r.returncode == 1
    assert "::error::" in r.stdout


def test_unreadable_new_feed_fails(env):
    r = check(env, feed(800, 57), "{not json")
    assert r.returncode == 1
    assert "::error::" in r.stdout


def test_new_feed_is_checked_even_when_forced(env):
    r = check(env, feed(800, 57), "{not json", FORCE_COMMIT="true")
    assert r.returncode == 1


# --------------------------------------------------------------- override

@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes"])
def test_force_commit_lets_a_big_drop_through_with_a_warning(env, value):
    r = check(env, feed(800, 57), feed(400, 30), FORCE_COMMIT=value)
    assert r.returncode == 0, r.stdout
    assert "::warning::" in r.stdout
    assert "::error::" not in r.stdout


@pytest.mark.parametrize("value", ["", "false", "0", "no"])
def test_force_commit_off_values_do_not_bypass(env, value):
    r = check(env, feed(800, 57), feed(400, 30), FORCE_COMMIT=value)
    assert r.returncode == 1


# ------------------------------------------------- errored-company warning

def stats(tmp_path, errors, companies=100):
    p = tmp_path / "stats.json"
    p.write_text(json.dumps({"companies": companies, "errors": errors, "found": 10}))
    return str(p)


def test_many_errored_companies_print_a_warning_but_do_not_fail(env, tmp_path):
    r = check(env, feed(800, 57), feed(800, 57), STATS_FILE=stats(tmp_path, 12))
    assert r.returncode == 0
    assert "::warning::" in r.stdout
    assert "12" in r.stdout


def stats_unread(tmp_path, unread, errors=99):
    p = tmp_path / "stats_unread.json"
    p.write_text(json.dumps({"companies": 21, "errors": errors, "unread": unread}))
    return str(p)


def test_unread_company_count_is_used_when_the_stats_have_it(env, tmp_path):
    # 99 errors (API plus browser targets) but only 3 distinct companies unread.
    r = check(env, feed(800, 57), feed(800, 57), STATS_FILE=stats_unread(tmp_path, 3))
    assert r.returncode == 0
    assert "::warning::" not in r.stdout
    assert "3 companies" in r.stdout


def test_unread_count_over_the_limit_warns_with_that_number(env, tmp_path):
    r = check(env, feed(800, 57), feed(800, 57), STATS_FILE=stats_unread(tmp_path, 12))
    assert r.returncode == 0
    assert "::warning::" in r.stdout
    assert "12 companies" in r.stdout
    assert "99" not in r.stdout


def test_ten_errored_companies_is_not_more_than_ten(env, tmp_path):
    r = check(env, feed(800, 57), feed(800, 57), STATS_FILE=stats(tmp_path, 10))
    assert r.returncode == 0
    assert "::warning::" not in r.stdout


def test_error_limit_can_be_changed_with_an_env_variable(env, tmp_path):
    r = check(env, feed(800, 57), feed(800, 57),
              STATS_FILE=stats(tmp_path, 4), MAX_ERRORED_COMPANIES=3)
    assert "::warning::" in r.stdout and r.returncode == 0
    r = check(env, feed(800, 57), feed(800, 57),
              STATS_FILE=stats(tmp_path, 12), MAX_ERRORED_COMPANIES=20)
    assert "::warning::" not in r.stdout


def test_missing_stats_file_is_fine(env, tmp_path):
    r = check(env, feed(800, 57), feed(800, 57), STATS_FILE=str(tmp_path / "none.json"))
    assert r.returncode == 0
    assert "::warning::" not in r.stdout


def test_unreadable_stats_file_warns_but_does_not_fail(env, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    r = check(env, feed(800, 57), feed(800, 57), STATS_FILE=str(bad))
    assert r.returncode == 0
    assert "::warning::" in r.stdout


def test_error_warning_and_shrink_refusal_can_happen_together(env, tmp_path):
    r = check(env, feed(800, 57), feed(300, 57), STATS_FILE=stats(tmp_path, 30))
    assert r.returncode == 1
    assert "::warning::" in r.stdout and "::error::" in r.stdout


# ----------------------------------------------------------- bad settings

@pytest.mark.parametrize("name", ["MAX_SHRINK_PERCENT", "MAX_ERRORED_COMPANIES"])
def test_non_numeric_limits_are_rejected(env, name):
    r = check(env, feed(800, 57), feed(800, 57), **{name: "lots"})
    assert r.returncode != 0
    assert "::error::" in r.stdout
