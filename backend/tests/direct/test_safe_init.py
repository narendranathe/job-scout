"""``python -m direct init`` writes candidate.local.json (0600), asks hidden questions with
getpass and prints no candidate value back (sentinel tests)."""

from __future__ import annotations

import builtins
import getpass
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from direct import cli, config
from direct.safe import init_profile

from tests.direct.test_safe_support import PRIVATE_SENTINELS, set_public_layout

BACKEND = Path(__file__).resolve().parents[2]

ANSWERS = {
    "lane_titles": "SECRETLANE-777, data engineer",
    "seniority.min": "senior",
    "seniority.max": "principal",
    "locations.allow_countries": "US, CA",
    "locations.allow_remote": "y",
    "locations.relocate": "n",
    "work_authorization.needs_sponsorship": "y",
    "comp.target": "424242",
    "comp.relaxed_floor": "313131",
    "comp.currency": "USD",
    "skills.claimed": "SECRETSKILL123, python",
    "skills.in_progress": "SECRETPROGRESS-888",
    "skills.never_claim": "SECRETNEVER-999",
    "skills.hard_gaps": "SECRETGAP-666",
    "profile_text_path": "",
    "registry_path": "",
    "notion_snapshot_path": "",
}
BY_PROMPT = {f.prompt: f for f in init_profile.FIELDS}


class FakeReader:
    def __init__(self, answers=None, script=None):
        self.answers = dict(ANSWERS if answers is None else answers)
        self.script = script or {}
        self.asked = []

    def ask(self, field):
        self.asked.append((field.key, field.sensitive))
        queue = self.script.get(field.key)
        if queue:
            return queue.pop(0)
        return self.answers.get(field.key, "")


def run_init(tmp_path, reader, *extra, out=None):
    target = out or tmp_path / "candidate.local.json"
    return target, init_profile.run_init(target, reader=reader, force="--force" in extra)


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


# ---------------------------------------------------------------- what is written


def test_writes_a_valid_profile_with_mode_0600(tmp_path):
    target, code = run_init(tmp_path, FakeReader())
    assert code == 0 and mode(target) == 0o600
    cand = config.load_candidate(target)
    assert not cand.is_example
    assert cand.lane_titles == ["SECRETLANE-777", "data engineer"] and cand.seniority.max == "principal"
    assert cand.work_authorization.needs_sponsorship is True
    assert cand.comp.target == 424242 and cand.comp.relaxed_floor == 313131
    assert cand.skills.hard_gaps == ["SECRETGAP-666"] and cand.locations.allow_countries == ["US", "CA"]
    assert "example-skill-a" not in target.read_text() and "_comment" not in target.read_text()


def test_blank_optional_answers_use_defaults_and_leave_paths_unset(tmp_path):
    reader = FakeReader({"lane_titles": "data engineer"})
    target, code = run_init(tmp_path, reader)
    cand = config.load_candidate(target)
    assert code == 0 and cand.seniority.min == "senior" and cand.locations.allow_remote is True
    assert cand.comp.target is None and cand.skills.claimed == [] and cand.registry_path is None


def test_hidden_prompts_are_exactly_the_sensitive_fields(tmp_path):
    reader = FakeReader()
    run_init(tmp_path, reader)
    sensitive = {k for k, s in reader.asked if s}
    assert sensitive == {"work_authorization.needs_sponsorship", "comp.target", "comp.relaxed_floor", "skills.claimed",
                         "skills.in_progress", "skills.never_claim", "skills.hard_gaps"}
    assert {k for k, s in reader.asked if not s} >= {"lane_titles", "seniority.min", "locations.allow_countries"}
    assert [k for k, _ in reader.asked] == [f.key for f in init_profile.FIELDS]


def test_the_file_is_created_0600_from_the_start_not_chmodded_afterwards(tmp_path, monkeypatch):
    seen = []
    real_open = os.open

    def spy(path, flags, mode_=0o777, *a, **k):
        if str(path).endswith("candidate.local.json") or ".tmp" in str(path):
            seen.append(mode_)
        return real_open(path, flags, mode_, *a, **k)

    monkeypatch.setattr(os, "open", spy)
    run_init(tmp_path, FakeReader())
    assert seen and all(m == 0o600 for m in seen)


# ---------------------------------------------------------------- the resume text path


RESUME_QUESTION = "Path to your resume text file (plain text, blank to skip): "


def test_the_resume_path_question_comes_before_the_registry_question_and_is_not_hidden():
    prompts = [f.prompt for f in init_profile.FIELDS]
    assert RESUME_QUESTION in prompts and prompts.index(RESUME_QUESTION) + 1 == prompts.index(
        next(f.prompt for f in init_profile.FIELDS if f.key == "registry_path"))
    field = next(f for f in init_profile.FIELDS if f.key == "profile_text_path")
    assert field.prompt == RESUME_QUESTION and field.sensitive is False and field.required is False


def test_a_non_blank_answer_sets_profile_text_path(tmp_path):
    resume = tmp_path / "resume-notes.txt"
    target, code = run_init(tmp_path, FakeReader({**ANSWERS, "profile_text_path": f"  {resume}  "}))
    assert code == 0
    assert config.load_candidate(target).profile_text_path == str(resume)
    assert json.loads(target.read_text())["profile_text_path"] == str(resume)


def test_a_blank_answer_leaves_profile_text_path_unset(tmp_path):
    target, code = run_init(tmp_path, FakeReader({**ANSWERS, "profile_text_path": "   "}))
    assert code == 0 and config.load_candidate(target).profile_text_path is None


def test_the_resume_path_is_read_with_input_and_never_echoed_back(tmp_path, monkeypatch, capsys, caplog):
    out = tmp_path / "candidate.local.json"
    plain = []

    def fake_input(prompt=""):
        plain.append(prompt)
        return "/tmp/SECRETRESUMEPATH-4321.txt" if prompt == RESUME_QUESTION else ANSWERS[BY_PROMPT[prompt].key]

    def fake_getpass(prompt="", stream=None):
        assert prompt != RESUME_QUESTION, "the resume path is an ordinary (not hidden) question"
        return ANSWERS[BY_PROMPT[prompt].key]

    monkeypatch.setattr(builtins, "input", fake_input)
    monkeypatch.setattr(getpass, "getpass", fake_getpass)
    monkeypatch.setattr(config, "LOCAL_CANDIDATE_PATH", out)
    caplog.set_level("DEBUG")
    assert cli.main(["-v", "init"]) == 0
    text = capsys.readouterr()
    assert RESUME_QUESTION in plain
    assert "SECRETRESUMEPATH" not in text.out + text.err + caplog.text
    assert json.loads(out.read_text())["profile_text_path"] == "/tmp/SECRETRESUMEPATH-4321.txt"


# ---------------------------------------------------------------- nothing is echoed back


def test_nothing_the_user_typed_reaches_stdout_stderr_or_logs(tmp_path, monkeypatch, capsys, caplog):
    out = tmp_path / "candidate.local.json"
    plain_asked, hidden_asked = [], []

    def fake_input(prompt=""):
        plain_asked.append(prompt)
        return ANSWERS[BY_PROMPT[prompt].key]

    def fake_getpass(prompt="", stream=None):
        hidden_asked.append(prompt)
        return ANSWERS[BY_PROMPT[prompt].key]

    monkeypatch.setattr(builtins, "input", fake_input)
    monkeypatch.setattr(getpass, "getpass", fake_getpass)
    monkeypatch.setattr(config, "LOCAL_CANDIDATE_PATH", out)
    caplog.set_level("DEBUG")
    assert cli.main(["-v", "init"]) == 0
    text = capsys.readouterr()
    everything = text.out + text.err + caplog.text
    assert not [s for s in PRIVATE_SENTINELS if s in everything], everything
    assert {BY_PROMPT[p].sensitive for p in hidden_asked} == {True}            # getpass only for sensitive fields
    assert {BY_PROMPT[p].sensitive for p in plain_asked} == {False}
    assert "doctor" in text.out and mode(out) == 0o600


def test_invalid_answers_are_rejected_without_echoing_them_and_asked_again(tmp_path, capsys):
    reader = FakeReader(script={"seniority.min": ["SECRETWIZARD-1", "junior"], "comp.target": ["SECRETNOTANUMBER-2", "424242"]})
    target, code = run_init(tmp_path, reader)
    out = capsys.readouterr()
    assert code == 0 and config.load_candidate(target).seniority.min == "junior"
    assert "SECRETWIZARD" not in out.out + out.err and "SECRETNOTANUMBER" not in out.out + out.err
    assert "not one of" in out.out + out.err and "number" in out.out + out.err


def test_three_bad_answers_abort_and_write_nothing(tmp_path, capsys):
    reader = FakeReader(script={"seniority.min": ["SECRETBAD-1", "SECRETBAD-2", "SECRETBAD-3"]})
    target, code = run_init(tmp_path, reader)
    out = capsys.readouterr()
    assert code == 1 and not target.exists() and "SECRETBAD" not in out.out + out.err


def test_a_cross_field_error_aborts_with_a_value_free_message(tmp_path, capsys):
    reader = FakeReader({**ANSWERS, "skills.never_claim": "SECRETSKILL123"})       # also in claimed
    target, code = run_init(tmp_path, reader)
    out = capsys.readouterr()
    assert code == 1 and not target.exists() and "both claimed and never_claim" in out.out + out.err
    assert not [s for s in PRIVATE_SENTINELS if s in out.out + out.err]
    reader = FakeReader({**ANSWERS, "comp.target": "100", "comp.relaxed_floor": "200"})
    assert run_init(tmp_path, reader)[1] == 1


def test_a_required_answer_that_stays_empty_aborts(tmp_path):
    target, code = run_init(tmp_path, FakeReader({"lane_titles": ""}))
    assert code == 1 and not target.exists()


def test_interrupting_the_prompts_leaves_no_file(tmp_path):
    class Boom(FakeReader):
        def ask(self, field):
            if field.key == "comp.target":
                raise KeyboardInterrupt
            return super().ask(field)

    target, code = run_init(tmp_path, Boom())
    assert code == 130 and not target.exists() and list(tmp_path.iterdir()) == []

    class Eof(FakeReader):
        def ask(self, field):
            raise EOFError

    assert run_init(tmp_path, Eof())[1] == 1


# ---------------------------------------------------------------- where it writes


def test_an_existing_file_is_kept_unless_forced_and_the_replacement_is_0600(tmp_path):
    target = tmp_path / "candidate.local.json"
    target.write_text("{}")
    os.chmod(target, 0o644)
    _, code = run_init(tmp_path, FakeReader())
    assert code == 1 and target.read_text() == "{}"
    _, code = run_init(tmp_path, FakeReader(), "--force")
    assert code == 0 and mode(target) == 0o600 and "SECRETLANE-777" in target.read_text()
    assert [p.name for p in tmp_path.iterdir()] == ["candidate.local.json"]


def test_a_public_destination_is_refused(tmp_path, monkeypatch):
    public, _ = set_public_layout(monkeypatch, tmp_path)
    target, code = run_init(tmp_path, FakeReader(), out=public / "candidate.json")
    assert code == 1 and not target.exists()


def test_the_default_destination_is_candidate_local_json(tmp_path, monkeypatch):
    target = tmp_path / "candidate.local.json"
    monkeypatch.setattr(config, "LOCAL_CANDIDATE_PATH", target)
    monkeypatch.setattr(init_profile, "default_reader", lambda: FakeReader())
    assert cli.main(["init"]) == 0 and target.is_file()


def test_the_prompts_never_prefill_values_from_an_existing_profile(tmp_path):
    target = tmp_path / "candidate.local.json"
    target.write_text(json.dumps({"lane_titles": ["SECRETLANE-777"]}))
    assert all("SECRETLANE" not in f.prompt and "SECRETLANE" not in (f.default or "") for f in init_profile.FIELDS)


# ---------------------------------------------------------------- end to end through a real process


def test_a_real_process_fed_from_a_pipe_prints_no_candidate_value(tmp_path):
    target = tmp_path / "candidate.local.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith("DIRECT_")}
    env["PYTHONPATH"] = str(BACKEND)
    stdin = "".join(ANSWERS.get(f.key, "") + "\n" for f in init_profile.FIELDS)
    res = subprocess.run([sys.executable, "-m", "direct", "init", "--out", str(target)], cwd=BACKEND, env=env, input=stdin,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert not [s for s in PRIVATE_SENTINELS if s in res.stdout + res.stderr]
    assert mode(target) == 0o600 and config.load_candidate(target).skills.hard_gaps == ["SECRETGAP-666"]
