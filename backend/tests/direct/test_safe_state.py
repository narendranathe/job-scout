"""Encrypted state (openssl, passphrase from the environment, never argv)."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from direct import store
from direct.safe import statecrypt
from direct.scheduler import alarms, state

from tests.direct.test_safe_support import (NOW, PRIVATE_SENTINELS, all_files, candidate_b64, leaked, seed_private_db,
                                            set_public_layout)

needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is not installed")
BACKEND = Path(__file__).resolve().parents[2]
PASS = "correct horse battery staple 0123"
ENV_PASS = {state.ENV_PASSPHRASE: PASS}


@pytest.fixture
def plain_db(tmp_path):
    path = tmp_path / "work" / "direct.db"
    path.parent.mkdir()
    conn = store.open_db(path)
    seed_private_db(conn)
    conn.close()
    sqlite3.connect(path).execute("PRAGMA wal_checkpoint(TRUNCATE)").close()
    return path


# ---- decisions --------------------------------------------------------------------------------


def test_example_profile_may_persist_plain():
    d = state.decide_protection(real_profile=False, env={})
    assert d.mode == "plain" and not d.unprotected


def test_real_profile_with_a_passphrase_is_encrypted():
    d = state.decide_protection(real_profile=True, env=ENV_PASS, openssl_available=True)
    assert d.mode == "encrypted" and not d.unprotected


@pytest.mark.parametrize("env", [{}, {state.ENV_PASSPHRASE: ""}, {state.ENV_PASSPHRASE: "   "}])
def test_real_profile_without_a_passphrase_disables_persistence(env):
    d = state.decide_protection(real_profile=True, env=env, openssl_available=True)
    assert d.mode == "disabled" and d.unprotected and "passphrase" in d.reason


def test_a_placeholder_profile_with_a_passphrase_is_encrypted_too():
    d = state.decide_protection(real_profile=False, env=ENV_PASS, openssl_available=True)
    assert d.mode == "encrypted" and not d.unprotected


def test_a_placeholder_profile_with_a_passphrase_but_no_openssl_saves_nothing_rather_than_plain():
    d = state.decide_protection(real_profile=False, env=ENV_PASS, openssl_available=False)
    assert d.mode == "disabled" and "openssl" in d.reason and PASS not in d.reason


@pytest.mark.parametrize("env", [{}, {state.ENV_PASSPHRASE: ""}, {state.ENV_PASSPHRASE: "   "}])
def test_a_blank_passphrase_does_not_make_a_placeholder_profile_encrypt(env):
    assert state.decide_protection(real_profile=False, env=env, openssl_available=True).mode == "plain"


def test_real_profile_without_openssl_disables_persistence_instead_of_writing_plain():
    d = state.decide_protection(real_profile=True, env=ENV_PASS, openssl_available=False)
    assert d.mode == "disabled" and d.unprotected and "openssl" in d.reason


def test_a_short_passphrase_is_reported():
    assert state.passphrase_problem({state.ENV_PASSPHRASE: "short"}) is not None
    assert state.passphrase_problem(ENV_PASS) is None
    assert state.passphrase_problem({}) is None


# ---- a weak passphrase is never used --------------------------------------------------------

WEAK = "SECRETWEAK-15chr"[:15]          # one short of the minimum, with a sentinel prefix
ENV_WEAK = {state.ENV_PASSPHRASE: WEAK}
assert len(WEAK) == state.MIN_PASSPHRASE_LENGTH - 1


def test_a_passphrase_of_exactly_the_minimum_length_is_usable():
    exact = "x" * state.MIN_PASSPHRASE_LENGTH
    assert state.passphrase_usable({state.ENV_PASSPHRASE: exact})
    assert state.decide_protection(True, {state.ENV_PASSPHRASE: exact}, openssl_available=True).mode == "encrypted"
    assert not state.passphrase_usable(ENV_WEAK)


def test_a_weak_passphrase_on_a_real_profile_disables_persistence_and_says_why_without_the_value():
    d = state.decide_protection(real_profile=True, env=ENV_WEAK, openssl_available=True)
    assert d.mode == "disabled" and d.unprotected and d.code == "passphrase_too_short"
    assert "too short" in d.reason and "16" in d.reason
    assert WEAK not in d.reason and "SECRETWEAK" not in d.reason


def test_a_weak_passphrase_on_the_placeholder_profile_behaves_as_if_none_were_set():
    d = state.decide_protection(real_profile=False, env=ENV_WEAK, openssl_available=True)
    assert d.mode == "plain" and not d.unprotected
    assert WEAK not in d.reason and "too short" in d.reason


def test_a_weak_passphrase_is_judged_before_openssl_is_probed():
    d = state.decide_protection(real_profile=True, env=ENV_WEAK, openssl_available=False)
    assert d.mode == "disabled" and d.code == "passphrase_too_short"


def test_a_weak_passphrase_never_encrypts_a_real_profile_state(plain_db, tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    (staging / "direct.db").write_bytes(b"stale plain")
    (staging / "direct.db.enc").write_bytes(b"stale cipher")
    d = state.save_state(plain_db, staging, real_profile=True, env=ENV_WEAK)
    assert d.mode == "disabled" and list(staging.iterdir()) == []
    assert leaked(all_files(staging, public_dir)) == []


def test_a_weak_passphrase_with_the_placeholder_profile_saves_plain_and_never_ciphertext(plain_db, tmp_path):
    staging = tmp_path / "stage"
    d = state.save_state(plain_db, staging, real_profile=False, env=ENV_WEAK)
    assert d.mode == "plain" and [p.name for p in staging.iterdir()] == ["direct.db"]


def test_the_alarm_for_a_weak_passphrase_names_the_reason_and_never_a_value():
    env = {state.ENV_STATE_UNPROTECTED: "true", state.ENV_STATE_UNPROTECTED_REASON: "passphrase_too_short"}
    (alarm,) = state.protection_alarms(env)
    text = alarm.title + " " + alarm.detail
    assert alarm.key == "state_unprotected" and alarm.severity == "critical"
    assert "too short" in text and "DIRECT_STATE_PASSPHRASE" in text and "16" in text
    (default,) = state.protection_alarms({state.ENV_STATE_UNPROTECTED: "true"})
    assert "no encryption passphrase" in default.title                          # the original wording is the default
    (no_openssl,) = state.protection_alarms({state.ENV_STATE_UNPROTECTED: "true",
                                             state.ENV_STATE_UNPROTECTED_REASON: "no_openssl"})
    assert "openssl" in no_openssl.title + no_openssl.detail
    (unknown,) = state.protection_alarms({state.ENV_STATE_UNPROTECTED: "true", state.ENV_STATE_UNPROTECTED_REASON: "<x>"})
    assert unknown.title == default.title and "<x>" not in unknown.title + unknown.detail


# ---- the openssl wrapper ----------------------------------------------------------------------


def test_the_passphrase_is_passed_through_the_environment_never_argv(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = list(cmd), kw.get("env") or {}
        Path(cmd[cmd.index("-out") + 1]).write_bytes(b"x")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(statecrypt.subprocess, "run", fake_run)
    monkeypatch.setattr(statecrypt, "openssl_path", lambda: "/usr/bin/openssl")
    src = tmp_path / "a"
    src.write_bytes(b"data")
    statecrypt.encrypt_file(src, tmp_path / "a.enc", env=ENV_PASS)
    cmd = seen["cmd"]
    assert PASS not in " ".join(cmd)
    assert cmd[cmd.index("-pass") + 1] == f"env:{state.ENV_PASSPHRASE}"
    assert "-pbkdf2" in cmd and "-salt" in cmd and "-aes-256-cbc" in cmd
    assert seen["env"][state.ENV_PASSPHRASE] == PASS


def test_encrypt_requires_a_passphrase(tmp_path):
    src = tmp_path / "a"
    src.write_bytes(b"data")
    with pytest.raises(statecrypt.StateCryptError):
        statecrypt.encrypt_file(src, tmp_path / "a.enc", env={})
    assert not (tmp_path / "a.enc").exists()


def test_passphrase_variable_names_are_validated(tmp_path):
    src = tmp_path / "a"
    src.write_bytes(b"data")
    with pytest.raises(statecrypt.StateCryptError):
        statecrypt.encrypt_file(src, tmp_path / "a.enc", passphrase_env="x; rm -rf /", env={"x; rm -rf /": "p"})


@needs_openssl
def test_round_trip_hides_the_content_and_restores_it_byte_for_byte(plain_db, tmp_path):
    enc, back = tmp_path / "direct.db.enc", tmp_path / "back.db"
    statecrypt.encrypt_file(plain_db, enc, env=ENV_PASS)
    blob = enc.read_bytes()
    assert not any(s.encode() in blob for s in PRIVATE_SENTINELS)
    assert b"SQLite format 3" not in blob and blob.startswith(b"Salted__")
    assert stat.S_IMODE(os.stat(enc).st_mode) == 0o600
    statecrypt.decrypt_file(enc, back, env=ENV_PASS)
    assert back.read_bytes() == plain_db.read_bytes()
    conn = sqlite3.connect(back)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 6


@needs_openssl
def test_wrong_passphrase_and_corruption_fail_and_leave_no_output(plain_db, tmp_path):
    enc, out = tmp_path / "direct.db.enc", tmp_path / "out.db"
    statecrypt.encrypt_file(plain_db, enc, env=ENV_PASS)
    with pytest.raises(statecrypt.StateCryptError) as err:
        statecrypt.decrypt_file(enc, out, env={state.ENV_PASSPHRASE: "a different passphrase entirely"})
    assert PASS not in str(err.value) and not out.exists()
    bad = tmp_path / "bad.enc"
    bad.write_bytes(b"Salted__" + b"\x00" * 100)
    with pytest.raises(statecrypt.StateCryptError):
        statecrypt.decrypt_file(bad, out, env=ENV_PASS)
    assert not out.exists() and not list(tmp_path.glob("*.tmp*"))


@needs_openssl
def test_a_decrypt_that_does_not_yield_sqlite_is_rejected(tmp_path):
    plain, enc, out = tmp_path / "x.txt", tmp_path / "x.enc", tmp_path / "x.out"
    plain.write_bytes(b"not a database " * 20)
    statecrypt.encrypt_file(plain, enc, env=ENV_PASS)
    with pytest.raises(statecrypt.StateCryptError):
        statecrypt.decrypt_file(enc, out, env=ENV_PASS)
    assert not out.exists()
    statecrypt.decrypt_file(enc, out, env=ENV_PASS, expect_sqlite=False)
    assert out.read_bytes() == plain.read_bytes()


@needs_openssl
def test_shell_replay_the_workflow_commands_interoperate_with_the_python_wrapper(plain_db, tmp_path):
    """Run the literal openssl command lines the workflow uses; the wrapper must read/write the same format."""
    enc_shell, enc_py, back = tmp_path / "shell.enc", tmp_path / "py.enc", tmp_path / "back.db"
    env = {**os.environ, state.ENV_PASSPHRASE: PASS}
    enc_cmd = ('openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -in "$SRC" -out "$DST" '
               f'-pass env:{state.ENV_PASSPHRASE}')
    dec_cmd = ('openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in "$SRC" -out "$DST" '
               f'-pass env:{state.ENV_PASSPHRASE}')
    subprocess.run(["bash", "-ec", enc_cmd], check=True, env={**env, "SRC": str(plain_db), "DST": str(enc_shell)})
    statecrypt.decrypt_file(enc_shell, back, env=ENV_PASS)
    assert back.read_bytes() == plain_db.read_bytes()
    statecrypt.encrypt_file(plain_db, enc_py, env=ENV_PASS)
    out2 = tmp_path / "shell-back.db"
    subprocess.run(["bash", "-ec", dec_cmd], check=True, env={**env, "SRC": str(enc_py), "DST": str(out2)})
    assert out2.read_bytes() == plain_db.read_bytes()


# ---- save / restore ---------------------------------------------------------------------------


def test_example_profile_saves_the_plain_state(plain_db, tmp_path):
    staging = tmp_path / "stage"
    d = state.save_state(plain_db, staging, real_profile=False, env={})
    assert d.mode == "plain" and (staging / "direct.db").read_bytes() == plain_db.read_bytes()
    assert not (staging / "direct.db.enc").exists()


@needs_openssl
def test_real_profile_with_a_passphrase_stages_only_ciphertext(plain_db, tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    (staging / "direct.db").write_bytes(b"stale plain copy")           # an old plain file must not survive
    d = state.save_state(plain_db, staging, real_profile=True, env=ENV_PASS)
    assert d.mode == "encrypted"
    assert sorted(p.name for p in staging.iterdir()) == ["direct.db.enc"]
    assert leaked(all_files(staging, public_dir)) == []


@needs_openssl
def test_placeholder_profile_with_a_passphrase_stages_only_ciphertext(plain_db, tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    (staging / "direct.db").write_bytes(b"stale plain copy")           # a plain file from an earlier run must not survive
    d = state.save_state(plain_db, staging, real_profile=False, env=ENV_PASS)
    assert d.mode == "encrypted"
    assert sorted(p.name for p in staging.iterdir()) == ["direct.db.enc"]
    assert leaked(all_files(staging, public_dir)) == []


def test_a_passphrase_with_no_openssl_never_falls_back_to_a_plain_copy(plain_db, tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    (staging / "direct.db").write_bytes(b"stale plain copy")
    d = state.save_state(plain_db, staging, real_profile=False, env=ENV_PASS, openssl_available=False)
    assert d.mode == "disabled" and list(staging.iterdir()) == []


@needs_openssl
def test_rollback_with_the_profile_secret_removed_and_the_passphrase_kept_stays_encrypted(plain_db, tmp_path, monkeypatch):
    """The owner deletes DIRECT_CANDIDATE_JSON_B64 first and leaves DIRECT_STATE_PASSPHRASE for now.

    The next run restores the encrypted real-profile state and then saves it as a PLACEHOLDER profile
    run.  The staging directory must keep holding ciphertext only and the state must survive intact.
    """
    from direct.safe import guard

    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    assert state.save_state(plain_db, staging, real_profile=True, env=ENV_PASS).mode == "encrypted"

    work = tmp_path / "next-run" / "direct.db"
    res = state.restore_state(staging, work, real_profile=False, env=ENV_PASS)
    assert res.status == "restored_encrypted" and work.read_bytes() == plain_db.read_bytes()
    assert state.save_state(work, staging, real_profile=False, env=ENV_PASS).mode == "encrypted"

    assert [p.name for p in all_files(staging)] == ["direct.db.enc"]        # no plain direct.db
    assert leaked(all_files(staging, public_dir)) == []                      # no candidate-derived sentinel
    assert guard.scan_public_paths(env={"DIRECT_STAGING_DIR": str(staging), **ENV_PASS}, real_profile=False) == []

    third = tmp_path / "third-run" / "direct.db"                             # the restored state is intact
    assert state.restore_state(staging, third, real_profile=False, env=ENV_PASS).status == "restored_encrypted"
    assert third.read_bytes() == plain_db.read_bytes()
    conn = sqlite3.connect(third)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 6
    conn.close()


def test_real_profile_without_a_passphrase_stages_nothing(plain_db, tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    (staging / "direct.db").write_bytes(b"stale plain")
    (staging / "direct.db.enc").write_bytes(b"stale cipher")
    d = state.save_state(plain_db, staging, real_profile=True, env={})
    assert d.mode == "disabled" and d.unprotected
    assert list(staging.iterdir()) == []
    assert leaked(all_files(staging, public_dir)) == []


@needs_openssl
def test_restore_decrypts_into_the_database_path(plain_db, tmp_path):
    staging, target = tmp_path / "stage", tmp_path / "fresh" / "direct.db"
    state.save_state(plain_db, staging, real_profile=True, env=ENV_PASS)
    res = state.restore_state(staging, target, real_profile=True, env=ENV_PASS)
    assert res.status == "restored_encrypted" and target.read_bytes() == plain_db.read_bytes()


@needs_openssl
def test_restore_with_the_wrong_passphrase_restores_nothing_and_says_why(plain_db, tmp_path):
    staging, target = tmp_path / "stage", tmp_path / "fresh" / "direct.db"
    state.save_state(plain_db, staging, real_profile=True, env=ENV_PASS)
    res = state.restore_state(staging, target, real_profile=True, env={state.ENV_PASSPHRASE: "another passphrase!!"})
    assert res.status == "decrypt_failed" and not target.exists() and "passphrase" in res.detail
    res = state.restore_state(staging, target, real_profile=True, env={})
    assert res.status == "encrypted_no_passphrase" and not target.exists()


@needs_openssl
@pytest.mark.parametrize("real_profile", [False, True], ids=["placeholder-profile", "real-profile"])
def test_restore_never_decrypts_with_a_weak_passphrase(plain_db, tmp_path, real_profile):
    """Ciphertext made under a 15-character passphrase (a local run that bypassed the preflight) stays unopened."""
    staging, target = tmp_path / "stage", tmp_path / "fresh" / "direct.db"
    staging.mkdir()
    statecrypt.encrypt_file(plain_db, staging / state.STATE_ENCRYPTED_NAME, env=ENV_WEAK)
    res = state.restore_state(staging, target, real_profile=real_profile, env=ENV_WEAK)
    assert res.status == "encrypted_no_passphrase" and not res.restored
    assert not target.exists()                                          # a fresh database, nothing private restored
    assert not (staging / state.STATE_PLAIN_NAME).exists()
    assert WEAK not in res.detail and "too short" in res.detail


@needs_openssl
def test_a_weak_passphrase_with_a_placeholder_profile_never_turns_restored_ciphertext_into_a_plain_state(plain_db, tmp_path):
    """The whole round trip: restore, a fresh run database, save.  Nothing private reaches a plain direct.db."""
    staging, target = tmp_path / "stage", tmp_path / "fresh" / "direct.db"
    staging.mkdir()
    statecrypt.encrypt_file(plain_db, staging / state.STATE_ENCRYPTED_NAME, env=ENV_WEAK)
    assert state.restore_state(staging, target, real_profile=False, env=ENV_WEAK).status == "encrypted_no_passphrase"
    target.parent.mkdir(parents=True, exist_ok=True)
    store.open_db(target).close()                                       # what the run itself would create
    d = state.save_state(target, staging, real_profile=False, env=ENV_WEAK)
    assert d.mode == "plain"
    assert leaked(all_files(staging)) == []


@needs_openssl
def test_a_weak_passphrase_with_a_real_profile_leaves_no_plain_state_in_staging(plain_db, tmp_path):
    staging, target = tmp_path / "stage", tmp_path / "fresh" / "direct.db"
    staging.mkdir()
    statecrypt.encrypt_file(plain_db, staging / state.STATE_ENCRYPTED_NAME, env=ENV_WEAK)
    (staging / state.STATE_PLAIN_NAME).write_bytes(b"stale plain")
    assert state.restore_state(staging, target, real_profile=True, env=ENV_WEAK).status == "encrypted_no_passphrase"
    assert not target.exists() and not (staging / state.STATE_PLAIN_NAME).exists()
    d = state.save_state(target, staging, real_profile=True, env=ENV_WEAK)
    assert d.mode == "disabled" and list(staging.iterdir()) == []


def test_restore_of_a_plain_state_and_of_nothing(plain_db, tmp_path):
    staging, target = tmp_path / "stage", tmp_path / "fresh" / "direct.db"
    assert state.restore_state(staging, target, real_profile=False, env={}).status == "missing"
    state.save_state(plain_db, staging, real_profile=False, env={})
    res = state.restore_state(staging, target, real_profile=False, env={})
    assert res.status == "restored_plain" and target.read_bytes() == plain_db.read_bytes()


def test_restoring_plain_placeholder_state_for_a_real_profile_leaves_staging_clean(plain_db, tmp_path):
    """A cache from a placeholder run, then the owner adds a real profile: the guard must not trip."""
    from direct.safe import guard

    staging, target = tmp_path / "stage", tmp_path / "work" / "direct.db"
    state.save_state(plain_db, staging, real_profile=False, env={})
    assert (staging / state.STATE_PLAIN_NAME).is_file()
    res = state.restore_state(staging, target, real_profile=True, env={})
    assert res.status == "restored_plain" and target.read_bytes() == plain_db.read_bytes()
    assert not (staging / state.STATE_PLAIN_NAME).exists()
    env = {"DIRECT_STAGING_DIR": str(staging)}
    assert guard.scan_public_paths([staging], env=env, real_profile=True) == []


@needs_openssl
def test_restore_with_a_passphrase_removes_a_leftover_plain_copy_for_any_profile(plain_db, tmp_path):
    """A cache from an older placeholder run, then the owner sets a passphrase: nothing plain may stay staged."""
    staging, target = tmp_path / "stage", tmp_path / "work" / "direct.db"
    state.save_state(plain_db, staging, real_profile=False, env={})
    assert (staging / state.STATE_PLAIN_NAME).is_file()
    res = state.restore_state(staging, target, real_profile=False, env=ENV_PASS)
    assert res.status == "restored_plain" and target.read_bytes() == plain_db.read_bytes()
    assert not (staging / state.STATE_PLAIN_NAME).exists()
    from direct.safe import guard                                       # what the workflow's publication guard step sees

    env = {"DIRECT_STAGING_DIR": str(staging), **ENV_PASS}
    assert guard.scan_public_paths([staging], env=env, real_profile=False) == []


def test_restore_without_a_passphrase_keeps_the_plain_placeholder_copy(plain_db, tmp_path):
    staging, target = tmp_path / "stage", tmp_path / "work" / "direct.db"
    state.save_state(plain_db, staging, real_profile=False, env={})
    state.restore_state(staging, target, real_profile=False, env={})
    assert (staging / state.STATE_PLAIN_NAME).is_file()


# ---- the state_unprotected alarm --------------------------------------------------------------


def test_state_unprotected_alarm_is_raised_and_resolves(tmp_db):
    env = {state.ENV_STATE_UNPROTECTED: "true"}
    active, _ = alarms.evaluate(tmp_db, NOW, env=env)
    assert "state_unprotected" in active and active["state_unprotected"].severity == "critical"
    assert PASS not in active["state_unprotected"].detail
    assert "DIRECT_STATE_PASSPHRASE" in active["state_unprotected"].detail
    active2, _ = alarms.evaluate(tmp_db, NOW, env={state.ENV_STATE_UNPROTECTED: "false"})
    assert "state_unprotected" not in active2
    assert "state_unprotected" not in alarms.evaluate(tmp_db, NOW, env={})[0]


# ---- the workflow entry point -----------------------------------------------------------------


def run_cli(args, env_extra, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DIRECT_")}
    env.update(env_extra)
    env["PYTHONPATH"] = str(BACKEND)
    env["DIRECT_DB_PATH"] = str(tmp_path / "unused.db")
    env.setdefault("DIRECT_LOCAL_CANDIDATE_PATH", str(tmp_path / "no-local-candidate.json"))
    return subprocess.run([sys.executable, "-m", "direct.safe.state_cli", *args], cwd=BACKEND, env=env,
                          capture_output=True, text=True)


def test_cli_restore_exports_the_unprotected_flag_for_a_real_profile_without_a_passphrase(tmp_path):
    env_file = tmp_path / "gh_env"
    res = run_cli(["restore", "--db", str(tmp_path / "w" / "direct.db"), "--staging", str(tmp_path / "s"),
                   "--github-env", str(env_file)], {"DIRECT_CANDIDATE_JSON_B64": candidate_b64()}, tmp_path)
    assert res.returncode == 0, res.stderr
    lines = env_file.read_text().splitlines()
    assert "DIRECT_STATE_UNPROTECTED=true" in lines and "DIRECT_STATE_PROTECTION=disabled" in lines
    assert not any(s in res.stdout + res.stderr for s in PRIVATE_SENTINELS)
    env = dict(line.split("=", 1) for line in lines)
    from tests.direct.test_safe_support import NOW as now  # noqa: F401
    assert state.protection_alarms(env)


def test_cli_with_the_example_profile_keeps_the_plain_behaviour(plain_db, tmp_path):
    env_file = tmp_path / "gh_env"
    staging = tmp_path / "s"
    res = run_cli(["save", "--db", str(plain_db), "--staging", str(staging), "--github-env", str(env_file)], {}, tmp_path)
    assert res.returncode == 0, res.stderr
    assert (staging / "direct.db").exists()
    assert "DIRECT_STATE_UNPROTECTED=false" in env_file.read_text().splitlines()


@needs_openssl
def test_cli_real_profile_round_trip_leaves_no_candidate_data_in_staging(plain_db, tmp_path):
    staging, restored = tmp_path / "s", tmp_path / "r" / "direct.db"
    extra = {"DIRECT_CANDIDATE_JSON_B64": candidate_b64(), state.ENV_PASSPHRASE: PASS}
    res = run_cli(["save", "--db", str(plain_db), "--staging", str(staging)], extra, tmp_path)
    assert res.returncode == 0, res.stderr
    assert [p.name for p in staging.iterdir()] == ["direct.db.enc"]
    assert leaked(all_files(staging)) == []
    res = run_cli(["restore", "--db", str(restored), "--staging", str(staging)], extra, tmp_path)
    assert res.returncode == 0, res.stderr
    assert restored.read_bytes() == plain_db.read_bytes()
    assert not any(s in res.stdout + res.stderr for s in PRIVATE_SENTINELS + (PASS,))


@needs_openssl
def test_cli_placeholder_profile_with_a_passphrase_saves_only_ciphertext(plain_db, tmp_path):
    env_file = tmp_path / "gh_env"
    staging, restored = tmp_path / "s", tmp_path / "r" / "direct.db"
    extra = {state.ENV_PASSPHRASE: PASS}
    res = run_cli(["save", "--db", str(plain_db), "--staging", str(staging), "--github-env", str(env_file)], extra, tmp_path)
    assert res.returncode == 0, res.stderr
    assert [p.name for p in staging.iterdir()] == ["direct.db.enc"]
    lines = env_file.read_text().splitlines()
    assert "DIRECT_STATE_PROTECTION=encrypted" in lines and "DIRECT_STATE_UNPROTECTED=false" in lines
    res2 = run_cli(["restore", "--db", str(restored), "--staging", str(staging)], extra, tmp_path)
    assert res2.returncode == 0 and restored.read_bytes() == plain_db.read_bytes()
    assert PASS not in res.stdout + res.stderr + res2.stdout + res2.stderr


@needs_openssl
def test_cli_rollback_with_the_profile_secret_removed_and_the_passphrase_kept_stays_encrypted(plain_db, tmp_path):
    """The same scenario as the in-process test, through the workflow's real entry point."""
    staging = tmp_path / "s"
    both = {"DIRECT_CANDIDATE_JSON_B64": candidate_b64(), state.ENV_PASSPHRASE: PASS}
    only_pass = {state.ENV_PASSPHRASE: PASS}                              # the profile secret was deleted
    assert run_cli(["save", "--db", str(plain_db), "--staging", str(staging)], both, tmp_path).returncode == 0
    assert [p.name for p in staging.iterdir()] == ["direct.db.enc"]
    work = tmp_path / "w" / "direct.db"
    res = run_cli(["restore", "--db", str(work), "--staging", str(staging)], only_pass, tmp_path)
    assert res.returncode == 0, res.stderr
    assert "placeholder profile" in res.stdout and "restored_encrypted" in res.stdout
    assert work.read_bytes() == plain_db.read_bytes()
    res = run_cli(["save", "--db", str(work), "--staging", str(staging)], only_pass, tmp_path)
    assert res.returncode == 0, res.stderr
    assert [p.name for p in all_files(staging)] == ["direct.db.enc"]       # no plain direct.db
    assert leaked(all_files(staging)) == []
    final = tmp_path / "f" / "direct.db"
    assert run_cli(["restore", "--db", str(final), "--staging", str(staging)], only_pass, tmp_path).returncode == 0
    assert final.read_bytes() == plain_db.read_bytes()
    assert not any(x in res.stdout + res.stderr for x in PRIVATE_SENTINELS + (PASS,))


def test_cli_real_profile_with_a_weak_passphrase_saves_nothing_and_raises_the_alarm(plain_db, tmp_path):
    env_file = tmp_path / "gh_env"
    staging = tmp_path / "s"
    staging.mkdir()
    (staging / "direct.db").write_bytes(b"stale plain")
    extra = {"DIRECT_CANDIDATE_JSON_B64": candidate_b64(), state.ENV_PASSPHRASE: WEAK}
    res = run_cli(["save", "--db", str(plain_db), "--staging", str(staging), "--github-env", str(env_file)], extra, tmp_path)
    assert res.returncode == 0, res.stderr
    assert list(staging.iterdir()) == []
    lines = env_file.read_text().splitlines()
    assert "DIRECT_STATE_UNPROTECTED=true" in lines and "DIRECT_STATE_UNPROTECTED_REASON=passphrase_too_short" in lines
    assert "too short" in res.stdout
    assert not any(x in res.stdout + res.stderr for x in PRIVATE_SENTINELS + (WEAK, "SECRETWEAK"))
    (alarm,) = state.protection_alarms(dict(line.split("=", 1) for line in lines))
    assert "too short" in alarm.title + alarm.detail
    res = run_cli(["restore", "--db", str(tmp_path / "r" / "direct.db"), "--staging", str(staging)], extra, tmp_path)
    assert res.returncode == 0 and "too short" in res.stdout
    assert not any(x in res.stdout + res.stderr for x in PRIVATE_SENTINELS + (WEAK, "SECRETWEAK"))


def test_cli_placeholder_profile_with_a_weak_passphrase_saves_plain_and_names_the_problem(plain_db, tmp_path):
    env_file = tmp_path / "gh_env"
    staging = tmp_path / "s"
    res = run_cli(["save", "--db", str(plain_db), "--staging", str(staging), "--github-env", str(env_file)],
                  {state.ENV_PASSPHRASE: WEAK}, tmp_path)
    assert res.returncode == 0, res.stderr
    assert [p.name for p in staging.iterdir()] == ["direct.db"]
    lines = env_file.read_text().splitlines()
    assert "DIRECT_STATE_UNPROTECTED=false" in lines and "DIRECT_STATE_PROTECTION=plain" in lines
    assert "too short" in res.stdout and "SECRETWEAK" not in res.stdout + res.stderr


def test_cli_restore_of_placeholder_state_with_a_real_profile_passes_the_guard(plain_db, tmp_path):
    staging, work = tmp_path / "s", tmp_path / "w" / "direct.db"
    assert run_cli(["save", "--db", str(plain_db), "--staging", str(staging)], {}, tmp_path).returncode == 0
    extra = {"DIRECT_CANDIDATE_JSON_B64": candidate_b64(), "DIRECT_STAGING_DIR": str(staging)}
    res = run_cli(["restore", "--db", str(work), "--staging", str(staging)], extra, tmp_path)
    assert res.returncode == 0, res.stderr
    assert work.read_bytes() == plain_db.read_bytes()
    from direct.safe import guard
    assert guard.scan_public_paths([staging], env=extra, real_profile=True) == []
