"""05-A4: the sweep workflow parses, runs 4x/day, is serialised and bounded, persists state, and alarms when state is lost."""

from __future__ import annotations

import os
import re
from io import StringIO

import pytest
import yaml

from direct import store
from direct.scheduler import alarms, statecheck

from tests.direct.test_scheduler_support import NOW, FakeChannel, Sleeps, add_role, add_run, cov_target, hours_ago

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
WORKFLOW = os.path.join(REPO, ".github", "workflows", "direct-sweep.yml")
EXISTING = os.path.join(REPO, ".github", "workflows", "scrape-and-deploy.yml")
ALLOWED_SECRETS = {"DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
                   "DIRECT_CANDIDATE_JSON_B64", "DIRECT_STATE_PASSPHRASE"}   # the last two are for safe real-profile mode, pinned in test_safe_workflow.py
SAFE_MODE_STEPS = {"Doctor (preflight)", "Materialize candidate profile", "Publication guard", "Restore state (decrypt)",
                   "Save state (encrypt)"}   # "Publication guard" sees the passphrase to flag a plain state next to it


def load(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    return yaml.safe_load(text), text


def triggers(doc):
    return doc.get("on", doc.get(True))     # YAML 1.1 reads the bare key `on` as the boolean True


_FIELD_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


def expand_field(field, lo, hi):
    values = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, step_s = part.split("/")
            step = int(step_s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-"))
        else:
            a = b = int(part)
        assert lo <= a <= b <= hi, f"{field!r} out of range"
        values.update(range(a, b + 1, step))
    return values


def cron_slots(expr):
    fields = expr.split()
    assert len(fields) == 5, f"cron needs 5 fields: {expr!r}"
    minutes, hours, dom, month, dow = (expand_field(f, lo, hi) for f, (lo, hi) in zip(fields, _FIELD_RANGES))
    assert dom == set(range(1, 32)) and month == set(range(1, 13)) and dow == set(range(0, 8)), "daily schedule expected"
    return {(h, m) for h in hours for m in minutes}


def slots_of(doc):
    out = set()
    for entry in triggers(doc)["schedule"]:
        out |= cron_slots(entry["cron"])
    return out


@pytest.fixture(scope="module")
def wf():
    return load(WORKFLOW)


def test_yaml_parses_and_has_the_expected_shape(wf):
    doc, _ = wf
    assert isinstance(doc, dict) and doc["name"]
    assert set(doc["jobs"]) == {"sweep"}
    assert "workflow_dispatch" in triggers(doc)


def test_runs_four_times_a_day_at_valid_cron_slots(wf):
    doc, _ = wf
    slots = slots_of(doc)
    assert len(slots) == 4
    assert len({h for h, _ in slots}) == 4                       # four distinct hours


def test_slots_are_off_peak_non_zero_minutes_and_distinct_from_the_existing_workflow(wf):
    doc, _ = wf
    mine = slots_of(doc)
    existing = slots_of(load(EXISTING)[0])
    assert mine.isdisjoint(existing)
    assert all(m not in (0, 20, 30, 15, 45) for _, m in mine)   # not the :00/:30 rush, not the :20 slot of scrape-and-deploy
    assert {m for _, m in existing} == {20} and all(m != 20 for _, m in mine)


def test_gaps_between_runs_stay_below_the_stale_sweep_limit(wf):
    doc, _ = wf
    hours = sorted(h + m / 60 for h, m in slots_of(doc))
    gaps = [(b - a) for a, b in zip(hours, hours[1:])] + [24 - hours[-1] + hours[0]]
    assert max(gaps) < alarms.DEFAULT_STALE_HOURS


def test_concurrency_group_serialises_runs_without_cancelling_a_state_write(wf):
    doc, _ = wf
    assert doc["concurrency"]["group"] == "direct-sweep"
    assert doc["concurrency"]["cancel-in-progress"] is False


def test_job_has_a_timeout(wf):
    job = wf[0]["jobs"]["sweep"]
    assert isinstance(job["timeout-minutes"], int) and 5 <= job["timeout-minutes"] <= 30


def test_installs_both_requirement_files_with_python_312(wf):
    doc, text = wf
    steps = doc["jobs"]["sweep"]["steps"]
    install = next(s for s in steps if "pip install" in s.get("run", ""))
    assert "backend/requirements.txt" in install["run"] and "backend/requirements-direct.txt" in install["run"]
    setup = next(s for s in steps if str(s.get("uses", "")).startswith("actions/setup-python"))
    assert str(setup["with"]["python-version"]) == "3.12"


def test_runs_sweep_then_digest_then_alarms_in_order(wf):
    steps = wf[0]["jobs"]["sweep"]["steps"]
    runs = [s.get("run", "") for s in steps]
    idx = lambda needle: next(i for i, r in enumerate(runs) if needle in r)  # noqa: E731
    assert idx("python -m direct sweep") < idx("python -m direct digest") < idx("python -m direct alarms")
    for needle in ("digest", "alarms"):
        step = steps[idx(f"python -m direct {needle}")]
        assert step["if"] == "always()"                          # a failed sweep must not skip them
    sweep = steps[idx("python -m direct sweep")]
    assert sweep["continue-on-error"] is True and sweep["id"] == "sweep"
    alarm_step = steps[idx("python -m direct alarms")]
    assert "steps.sweep.outcome" in alarm_step["env"]["DIRECT_SWEEP_OUTCOME"]


def test_rerank_degradation_is_declared_expected_only_when_ollama_is_absent(wf):
    _, text = wf
    assert "DIRECT_EXPECTED_DEGRADED=rerank" in text and "localhost:11434" in text
    assert "fastembed" in text.lower()


def test_state_is_restored_verified_and_saved(wf):
    doc, text = wf
    steps = doc["jobs"]["sweep"]["steps"]
    uses = [str(s.get("uses", "")) for s in steps]
    assert any(u.startswith("actions/cache/restore") for u in uses)             # primary restore
    assert any(u.startswith("actions/cache/save") for u in uses)                # primary save
    assert any(u.startswith("actions/upload-artifact") for u in uses)           # fallback save
    assert any("gh run download" in s.get("run", "") for s in steps)            # explicit fallback restore
    runs = [s.get("run", "") for s in steps]
    first_check = next(i for i, r in enumerate(runs) if "statecheck check" in r)
    first_sweep = next(i for i, r in enumerate(runs) if "python -m direct sweep" in r)
    first_save = next(i for i, u in enumerate(uses) if u.startswith("actions/cache/save"))
    finalize = next(i for i, r in enumerate(runs) if "statecheck finalize" in r)
    restore_idx = [i for i, u in enumerate(uses) if u.startswith("actions/cache/restore")][0]
    assert restore_idx < first_check < first_sweep < finalize < first_save
    for save in (s for s in steps if str(s.get("uses", "")).startswith(("actions/cache/save", "actions/upload-artifact"))):
        assert "always()" in save["if"]                                          # saved even when the sweep failed
    assert doc["env"]["DIRECT_DB_PATH"].endswith("/.direct-state/direct.db")
    assert "--github-env" in text                                                # exports DIRECT_STATE_RESTORED


def test_the_state_not_restored_alarm_exists_and_is_documented(wf):
    _, text = wf
    assert "state_not_restored" in text and "DIRECT_STATE_RESTORED" in text
    assert "first_seen_at" in text and "freshness" in text.lower()
    assert "bootstrap" in text


def test_header_documents_trade_offs_failure_mode_and_budget(wf):
    _, text = wf
    header = text.split("name:", 1)[0]
    for needle in ("TRADE-OFF", "FAILURE MODE", "state branch", "2,000", "min/month", "timeout"):
        assert needle in header, needle
    m = re.search(r"~(\d[\d,]*) min/month", header)
    assert m and int(m.group(1).replace(",", "")) <= 1_000       # leaves room next to scrape-and-deploy.yml's ~1,080


def test_only_existing_secrets_are_used_and_only_for_alert_steps(wf):
    doc, text = wf
    assert set(re.findall(r"secrets\.([A-Z0-9_]+)", text)) <= ALLOWED_SECRETS
    for step in doc["jobs"]["sweep"]["steps"]:
        has_secret = "secrets." in yaml.safe_dump(step)
        assert has_secret == (step.get("name") in ("Digest", "Alarms") or step.get("name") in SAFE_MODE_STEPS), step.get("name")


def test_permissions_are_read_only(wf):
    perms = wf[0]["permissions"]
    assert perms["contents"] == "read" and perms.get("actions") == "read"
    assert "write" not in perms.values()


def test_workflow_contains_no_personal_identifiers(wf):
    _, text = wf
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)               # no e-mail addresses
    assert "github.com/" not in text                                      # no repo owner / user names


def test_no_submission_or_login_wall_logic_is_present(wf):
    _, text = wf
    for bad in ("playwright", "apply", "cookie", "proxy"):
        assert bad not in text.lower().replace("applies", ""), bad


# --------------------------------------------------------------------------- statecheck (the "state not restored" detection)


def make_db(path, runs=1):
    conn = store.open_db(path)
    for i in range(runs):
        add_run(conn, hours_ago(12 - i), [cov_target("A")])
    add_role(conn, 1)
    conn.close()


def test_missing_file_means_not_restored(tmp_path):
    rep = statecheck.inspect_state(str(tmp_path / "nope.db"))
    assert not rep.restored and "first_seen_at history restarts" in rep.detail


def test_garbage_file_means_not_restored(tmp_path):
    p = tmp_path / "x.db"
    p.write_bytes(b"this is not a database" * 50)
    assert not statecheck.inspect_state(str(p)).restored


def test_database_without_runs_means_not_restored(tmp_path):
    p = tmp_path / "empty.db"
    store.open_db(p).close()
    rep = statecheck.inspect_state(str(p))
    assert not rep.restored and "no recorded sweep" in rep.detail


def test_good_database_is_restored(tmp_path):
    p = tmp_path / "ok.db"
    make_db(p, runs=2)
    rep = statecheck.inspect_state(str(p))
    assert rep.restored and rep.runs == 2 and rep.roles == 1


def test_bootstrap_run_does_not_alarm(tmp_path):
    rep = statecheck.inspect_state(str(tmp_path / "nope.db"), bootstrap=True)
    assert rep.restored and rep.bootstrap and "expected" in rep.detail


def test_check_writes_github_env_and_never_prints_database_content(tmp_path, capsys):
    p, env_file = tmp_path / "ok.db", tmp_path / "env"
    make_db(p)
    assert statecheck.main(["check", "--db", str(p), "--github-env", str(env_file)]) == 0
    assert "DIRECT_STATE_RESTORED=true" in env_file.read_text()
    assert statecheck.main(["check", "--db", str(tmp_path / "missing.db"), "--github-env", str(env_file)]) == 0
    text = env_file.read_text()
    assert "DIRECT_STATE_RESTORED=false" in text.splitlines()
    out = capsys.readouterr().out
    assert "jobs.example.test" not in out and "restored=false" in out


def test_finalize_checkpoints_the_wal_into_the_main_file(tmp_path):
    p = tmp_path / "w.db"
    conn = store.open_db(p)
    add_run(conn, hours_ago(1), [cov_target("A")])
    add_role(conn, 1)
    assert os.path.getsize(str(p) + "-wal") > 0
    assert statecheck.finalize(str(p)) is True
    assert os.path.getsize(str(p) + "-wal") == 0
    conn.close()
    assert not statecheck.finalize(str(tmp_path / "none.db"))


def test_lost_state_end_to_end_raises_then_resolves_the_alarm(tmp_path, tmp_db):
    """Missing state -> env file -> alarms: a critical alarm; the next run with state restored resolves it."""
    env_file = tmp_path / "env"
    statecheck.main(["check", "--db", str(tmp_path / "missing.db"), "--github-env", str(env_file)])
    env = dict(line.split("=", 1) for line in env_file.read_text().splitlines())
    add_run(tmp_db, hours_ago(1), [cov_target("A")])
    ch = FakeChannel()
    out = alarms.run_alarms(tmp_db, NOW, [ch.sender], env=env, sleep=Sleeps(), out=StringIO())
    assert "state_not_restored" in out.active and "freshness is unreliable" in ch.messages[0]
    out2 = alarms.run_alarms(tmp_db, NOW, [ch.sender], env={"DIRECT_STATE_RESTORED": "true"}, sleep=Sleeps(), out=StringIO())
    assert [n.type for n in out2.notices] == ["resolved"]


def test_digest_step_exposes_the_placeholder_override_variable_and_documents_the_gate():
    _, text = load(WORKFLOW)
    assert "DIRECT_ALLOW_EXAMPLE_DIGEST: ${{ vars.DIRECT_ALLOW_EXAMPLE_DIGEST }}" in text
    assert "WITHHOLDS" in text
