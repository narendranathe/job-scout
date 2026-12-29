"""The candidate profile from a secret (DIRECT_CANDIDATE_JSON_B64)."""

from __future__ import annotations

import base64
import json
import logging
import os
import stat

import pytest

from direct import config
from direct.safe import guard, secret_profile

from tests.direct.test_safe_support import (CANDIDATE_FIXTURE, PRIVATE_SENTINELS, candidate_b64, candidate_json_bytes,
                                            leaked, set_public_layout)

ENV = secret_profile.ENV_CANDIDATE_JSON_B64


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv("DIRECT_CANDIDATE_PATH", raising=False)
    monkeypatch.delenv(config.LOCAL_CANDIDATE_ENV_VAR, raising=False)
    monkeypatch.setattr(config, "LOCAL_CANDIDATE_PATH", tmp_path / "no-such-candidate.local.json")


def write_candidate(path, marker):
    data = json.loads(candidate_json_bytes())
    data["lane_titles"] = [marker]
    path.write_text(json.dumps(data))
    return path


# ---- decoding ---------------------------------------------------------------------------------


def test_decode_accepts_wrapped_and_padded_base64():
    wrapped = "\n".join(candidate_b64()[i:i + 60] for i in range(0, len(candidate_b64()), 60)) + "\n"
    assert secret_profile.decode_secret(wrapped)["lane_titles"][0] == "data engineer"


@pytest.mark.parametrize("value", ["", "   ", "\n"])
def test_empty_secret_counts_as_unset(value, monkeypatch):
    """GitHub passes an empty string for a secret that is not defined."""
    monkeypatch.setenv(ENV, value)
    assert secret_profile.secret_value() is None
    assert config.load_candidate().is_example is True


@pytest.mark.parametrize("value", [
    "this is not base64 SECRETSKILL123!!!",
    base64.b64encode(b"not json SECRETSKILL123").decode(),
    base64.b64encode(b'["SECRETSKILL123"]').decode(),
    base64.b64encode(b"\xff\xfe SECRETSKILL123").decode(),
])
def test_a_bad_secret_fails_loudly_and_never_echoes_it(value, monkeypatch, caplog, capsys):
    monkeypatch.setenv(ENV, value)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(config.ConfigError) as err:
            config.load_candidate()
    assert "SECRETSKILL123" not in str(err.value) and value not in str(err.value)
    assert ENV in str(err.value)
    out = capsys.readouterr()
    assert "SECRETSKILL123" not in out.out + out.err + caplog.text


def test_a_schema_error_names_the_key_not_the_value(monkeypatch):
    data = json.loads(candidate_json_bytes())
    data["skills"]["claimed"] = "SECRETSKILL123"  # wrong type
    monkeypatch.setenv(ENV, base64.b64encode(json.dumps(data).encode()).decode())
    with pytest.raises(config.ConfigError) as err:
        config.load_candidate()
    assert "skills.claimed" in str(err.value) and "SECRETSKILL123" not in str(err.value)


# ---- precedence -------------------------------------------------------------------------------


def test_secret_is_loaded_as_a_real_profile_with_a_neutral_source(monkeypatch):
    monkeypatch.setenv(ENV, candidate_b64())
    cand = config.load_candidate()
    assert cand.is_example is False and cand.skills.claimed == ["SECRETSKILL123"]
    assert cand.source == f"secret:{ENV}"
    assert not any(s in cand.source for s in PRIVATE_SENTINELS)


def test_precedence_explicit_path_then_env_path_then_secret_then_local_then_example(monkeypatch, tmp_path):
    explicit = write_candidate(tmp_path / "explicit.json", "explicit-lane")
    envfile = write_candidate(tmp_path / "env.json", "envpath-lane")
    local = write_candidate(tmp_path / "local.json", "local-lane")
    monkeypatch.setattr(config, "LOCAL_CANDIDATE_PATH", local)
    # 5. nothing but the local file
    assert config.load_candidate().lane_titles == ["local-lane"]
    # 4. secret beats the local file
    monkeypatch.setenv(ENV, candidate_b64())
    assert config.load_candidate().lane_titles[0] == "data engineer"
    # 3. DIRECT_CANDIDATE_PATH (an existing file) beats the secret
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(envfile))
    assert config.load_candidate().lane_titles == ["envpath-lane"]
    # 2. an explicit path beats everything
    assert config.load_candidate(explicit).lane_titles == ["explicit-lane"]
    # a DIRECT_CANDIDATE_PATH that points nowhere falls through to the secret
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(tmp_path / "missing.json"))
    assert config.load_candidate().lane_titles[0] == "data engineer"
    # 1. nothing set: the tracked example
    monkeypatch.delenv(ENV)
    monkeypatch.setattr(config, "LOCAL_CANDIDATE_PATH", tmp_path / "gone.json")
    assert config.load_candidate().is_example is True


def test_local_profile_env_var_overrides_the_default_location(monkeypatch, tmp_path):
    elsewhere = write_candidate(tmp_path / "elsewhere.json", "elsewhere-lane")
    monkeypatch.setenv(config.LOCAL_CANDIDATE_ENV_VAR, str(elsewhere))
    assert config.load_candidate().lane_titles == ["elsewhere-lane"]
    # a path that does not exist means "no local profile", even if the default location has one
    present = write_candidate(tmp_path / "present.json", "present-lane")
    monkeypatch.setattr(config, "LOCAL_CANDIDATE_PATH", present)
    monkeypatch.setenv(config.LOCAL_CANDIDATE_ENV_VAR, str(tmp_path / "gone.json"))
    assert config.load_candidate().is_example is True
    monkeypatch.delenv(config.LOCAL_CANDIDATE_ENV_VAR)
    assert config.load_candidate().lane_titles == ["present-lane"]


def test_precedence_is_documented():
    doc = config.load_candidate.__doc__
    assert ENV in doc and "candidate.local.json" in doc


# ---- the runtime temp file --------------------------------------------------------------------


def test_materialize_writes_a_0600_file_in_a_0700_directory(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV, candidate_b64())
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    path = secret_profile.materialize()
    try:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
        assert path.read_bytes() == candidate_json_bytes() or json.loads(path.read_text()) == json.loads(
            candidate_json_bytes())
        assert config.load_candidate(path).skills.claimed == ["SECRETSKILL123"]
    finally:
        secret_profile.cleanup(path)
    assert not path.exists() and not path.parent.exists()


def test_materialize_without_a_secret_returns_none():
    assert secret_profile.materialize() is None


def test_materialize_refuses_a_public_destination(monkeypatch, tmp_path):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    monkeypatch.setenv(ENV, candidate_b64())
    for dest in (public_dir, staging):
        with pytest.raises(guard.PublicationError):
            secret_profile.materialize(dest_dir=dest)
    assert not list(public_dir.rglob("*")) and not list(staging.rglob("*"))


def test_materialize_validates_before_writing(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV, base64.b64encode(b'{"lane_titles": []}').decode())
    with pytest.raises(config.ConfigError):
        secret_profile.materialize(dest_dir=tmp_path)
    assert not list(tmp_path.iterdir())


def test_the_cli_exports_the_path_to_github_env_and_prints_no_value(monkeypatch, tmp_path, capsys, caplog):
    monkeypatch.setenv(ENV, candidate_b64())
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    env_file = tmp_path / "github_env"
    with caplog.at_level(logging.DEBUG):
        assert secret_profile.main(["materialize", "--github-env", str(env_file)]) == 0
    text = env_file.read_text()
    lines = dict(line.split("=", 1) for line in text.splitlines())
    path = lines["DIRECT_CANDIDATE_PATH"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert lines["DIRECT_REAL_PROFILE"] == "true"
    out = capsys.readouterr()
    assert leaked([env_file]) == []
    assert not any(s in out.out + out.err + caplog.text for s in PRIVATE_SENTINELS)
    secret_profile.cleanup(path)


def test_the_cli_without_a_secret_does_nothing_and_succeeds(tmp_path, capsys):
    env_file = tmp_path / "github_env"
    assert secret_profile.main(["materialize", "--github-env", str(env_file)]) == 0
    assert not env_file.exists() or env_file.read_text() == ""
    assert "no candidate secret" in capsys.readouterr().out


def test_the_cli_fails_on_a_bad_secret_without_echoing_it(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(ENV, "SECRETSKILL123-not-base64")
    assert secret_profile.main(["materialize", "--github-env", str(tmp_path / "e")]) == 1
    out = capsys.readouterr()
    assert "SECRETSKILL123" not in out.out + out.err
