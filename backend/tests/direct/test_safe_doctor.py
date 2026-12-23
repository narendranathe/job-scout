"""``python -m direct doctor`` (offline, read-only, value-free, tested exit codes)."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from direct import cli, store
from direct.config import ConfigError
from direct.dedupe import index as applied_index
from direct.dedupe.loaders import AppliedEntry
from direct.safe import doctor_checks as dc
from direct.safe import guard
from direct.testing import make_candidate

from tests.direct.test_safe_support import (
    NOW,
    PRIVATE_SENTINELS,
    candidate_b64,
    candidate_json_bytes,
    seed_private_db,
    set_public_layout,
    ts,
)

BACKEND = Path(__file__).resolve().parents[2]
STRONG = "SECRETVALUE123-a-long-test-passphrase"
FRESH_ENV = {"DIRECT_STATE_PASSPHRASE": STRONG}


@pytest.fixture
def layout(tmp_path, monkeypatch):
    """A repo-like tree: public dir, staging dir, working db, registry file; env wired to it."""
    public, staging = set_public_layout(monkeypatch, tmp_path)
    for var in ("DIRECT_CANDIDATE_JSON_B64", "DIRECT_STATE_PASSPHRASE", "DIRECT_EXPORT_MODE"):
        monkeypatch.delenv(var, raising=False)
    db = tmp_path / "state" / "direct.db"
    db.parent.mkdir()
    conn = store.open_db(db)
    seed_private_db(conn)
    reg = tmp_path / "registry.json"
    reg.write_text("[]")
    os.utime(reg, (NOW.timestamp() - 5 * 86400,) * 2)
    applied_index.replace_source(conn, "registry", [AppliedEntry(source="registry", ref="row 1", company="Acme Synthetic", title="Old Role")],
                                 ts(24))
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return {"root": tmp_path, "public": public, "staging": staging, "db": db, "registry": reg}


def good_candidate(layout, **kw):
    kw.setdefault("models", {"embedder": "fastembed"})
    return make_candidate(registry_path=str(layout["registry"]), **kw)


def make_ctx(layout, **kw):
    values = dict(
        now=NOW, env=dict(FRESH_ENV), db_path=layout["db"], repo_root=layout["root"],
        load_candidate=lambda: good_candidate(layout), openssl_available=True,
        module_present=lambda name: True, dist_version=lambda name: "999.0", git_tracked=lambda path: False,
    )
    values.update(kw)
    return dc.Context(**values)


def codes(checks, level=None):
    return {c.code for c in checks if level is None or c.level == level}


def check_all(layout, **kw):
    ctx = make_ctx(layout, **kw)
    checks = dc.run_checks(ctx)
    return checks, dc.exit_code(checks, ctx.ci)


# ---------------------------------------------------------------- the clean case and the exit codes


def test_a_clean_installation_exits_zero(layout):
    checks, code = check_all(layout)
    assert code == 0, [c for c in checks if c.level in ("warn", "fail")]
    assert {"profile_real", "state_encrypted", "state_fresh", "registry_fresh", "public_clean", "embedder_ready"} <= codes(checks)


def test_the_placeholder_profile_is_a_warning_with_a_fix(layout):
    cand = make_candidate()
    cand.is_example = True
    checks, code = check_all(layout, load_candidate=lambda: cand)
    assert code == 2 and "profile_example" in codes(checks, "warn")
    assert "init" in next(c for c in checks if c.code == "profile_example").fix
    assert dc.exit_code(checks, ci=True) == 0                      # the workflow's designed degraded mode


def test_an_invalid_profile_is_a_failure_and_the_run_is_treated_as_real(layout):
    def broken():
        raise ConfigError("skills.claimed: expected a list of str, got int")
    checks, code = check_all(layout, load_candidate=broken)
    assert code == 1 and "profile_invalid" in codes(checks, "fail")
    assert dc.exit_code(checks, ci=True) == 1


def test_a_profile_file_readable_by_others_warns_and_0600_is_clean(layout):
    path = layout["root"] / "cand.json"
    path.write_text("{}")
    cand = good_candidate(layout)
    cand.source = str(path)
    os.chmod(path, 0o644)
    checks, code = check_all(layout, load_candidate=lambda: cand)
    assert code == 2 and "profile_permissions" in codes(checks, "warn")
    os.chmod(path, 0o600)
    assert "profile_permissions" not in codes(check_all(layout, load_candidate=lambda: cand)[0])


def test_a_profile_file_under_a_public_path_or_tracked_by_git_fails(layout):
    inside = layout["public"] / "candidate.json"
    inside.write_text("{}")
    os.chmod(inside, 0o600)
    cand = good_candidate(layout)
    cand.source = str(inside)
    checks, code = check_all(layout, load_candidate=lambda: cand)
    assert code == 1 and "profile_in_public_path" in codes(checks, "fail")
    outside = layout["root"] / "local.json"
    outside.write_text("{}")
    os.chmod(outside, 0o600)
    cand.source = str(outside)
    checks, code = check_all(layout, load_candidate=lambda: cand, git_tracked=lambda p: True)
    assert code == 1 and "profile_tracked" in codes(checks, "fail")


def test_a_short_passphrase_fails(layout):
    checks, code = check_all(layout, env={"DIRECT_STATE_PASSPHRASE": "short"})
    assert code == 1 and "passphrase_weak" in codes(checks, "fail")


def test_a_short_passphrase_fails_for_both_profiles_and_is_never_printed(layout):
    weak = {"DIRECT_STATE_PASSPHRASE": "SECRETWEAK-15ch"}
    placeholder = make_candidate()
    placeholder.is_example = True
    for loader in (lambda: good_candidate(layout), lambda: placeholder):
        ctx = make_ctx(layout, env=weak, load_candidate=loader)
        checks = dc.run_checks(ctx)
        assert dc.exit_code(checks) == 1 and "passphrase_weak" in codes(checks, "fail")
        assert "state_encrypted" not in codes(checks)                       # a weak passphrase never encrypts
        for text in (dc.render_text(checks), dc.render_ci(checks), dc.render_json(checks)):
            assert "SECRETWEAK" not in text
    real = dc.run_checks(make_ctx(layout, env=weak, ci=True))
    message = next(c.message for c in real if c.code == "state_unprotected")
    assert "too short" in message


def test_a_passphrase_with_the_placeholder_profile_is_reported_as_encrypted_not_plain(layout):
    cand = make_candidate()
    cand.is_example = True
    checks, code = check_all(layout, load_candidate=lambda: cand)
    assert "state_encrypted" in codes(checks, "ok") and "state_plain_ok" not in codes(checks)
    assert code == 2                                                        # only the placeholder-profile warning
    checks, _ = check_all(layout, load_candidate=lambda: cand, env={})
    assert "state_plain_ok" in codes(checks, "ok")                          # no passphrase: plain stays fine for it


def test_a_passphrase_without_openssl_fails_for_the_placeholder_profile_too(layout):
    cand = make_candidate()
    cand.is_example = True
    checks, code = check_all(layout, load_candidate=lambda: cand, openssl_available=False)
    assert code == 1 and "openssl_missing" in codes(checks, "fail")


def test_a_passphrase_without_openssl_fails(layout):
    checks, code = check_all(layout, openssl_available=False)
    assert code == 1 and "openssl_missing" in codes(checks, "fail")


def test_a_real_profile_without_a_passphrase_is_informational_locally_and_a_warning_in_ci(layout):
    local, local_code = check_all(layout, env={})
    assert "state_unprotected" in codes(local, "info") and local_code == 0
    ci, ci_code = check_all(layout, env={}, ci=True)
    assert "state_unprotected" in codes(ci, "warn") and ci_code == 0          # --ci maps warnings to 0 (alarmed at run time)
    assert "state_unprotected" in dc.render_ci(ci)                              # and shows up as an annotation
    assert dc.render_ci(ci).startswith("::warning")


def test_missing_model_runtimes_warn_and_the_ollama_rerank_is_never_probed(layout):
    checks, code = check_all(layout, module_present=lambda name: name not in ("fastembed", "sqlite_vec"))
    assert code == 2 and {"embedder_missing", "vecstore_missing"} <= codes(checks, "warn")
    assert "rerank_unprobed" in codes(checks, "info")


RERANK_SENTINEL = "SECRETRERANK-MODEL-901"


def test_doctor_never_prints_the_rerank_model_name_in_any_mode(layout):
    cand = good_candidate(layout, models={"embedder": "fastembed", "rerank_model": RERANK_SENTINEL})
    assert cand.models.rerank_model == RERANK_SENTINEL                     # control: the profile really carries it
    for ci in (False, True):
        ctx = make_ctx(layout, load_candidate=lambda: cand, ci=ci)
        checks = dc.run_checks(ctx)
        for text in (dc.render_text(checks), dc.render_ci(checks), dc.render_json(checks, ci)):
            assert RERANK_SENTINEL not in text and "SECRETRERANK" not in text
        rerank = next(c for c in checks if c.code == "rerank_unprobed")
        assert rerank.level == "info" and "rerank model is configured" in rerank.message
        assert "Ollama" in rerank.message and "does not probe" in rerank.message
    blank = good_candidate(layout, models={"embedder": "fastembed", "rerank_model": ""})
    checks = dc.run_checks(make_ctx(layout, load_candidate=lambda: blank))
    assert "no rerank model configured" in next(c for c in checks if c.code == "rerank_unprobed").message


def test_an_outdated_optional_dependency_warns_and_a_missing_one_is_only_noted(layout):
    checks, code = check_all(layout, dist_version=lambda name: "0.0.1" if name == "fastembed" else None)
    assert code == 2 and "dep_outdated" in codes(checks, "warn") and "dep_not_installed" in codes(checks, "info")


# ---------------------------------------------------------------- registry and state


def test_no_registry_configured_warns_for_a_real_profile_only(layout):
    plain = make_candidate()
    checks, code = check_all(layout, load_candidate=lambda: plain)
    assert code == 2 and "registry_not_configured" in codes(checks, "warn")
    plain.is_example = True
    assert "registry_not_configured" in codes(check_all(layout, load_candidate=lambda: plain)[0], "info")


def test_a_configured_registry_file_that_is_gone_warns(layout):
    layout["registry"].unlink()
    checks, code = check_all(layout)
    assert code == 2 and "registry_file_missing" in codes(checks, "warn")


def test_a_registry_that_was_never_imported_warns(layout):
    conn = store.open_db(layout["db"])
    conn.execute("DELETE FROM applied_index")
    conn.close()
    assert "registry_not_imported" in codes(check_all(layout)[0], "warn")


def test_a_stale_import_and_a_changed_file_warn(layout):
    conn = store.open_db(layout["db"])
    conn.execute("UPDATE applied_index SET imported_at = ?", (ts(24 * 40),))
    conn.close()
    os.utime(layout["registry"], (NOW.timestamp() - 90 * 86400,) * 2)         # file older than the import: not "changed"
    checks, code = check_all(layout)
    assert code == 2 and "registry_stale" in codes(checks, "warn")
    os.utime(layout["registry"], (NOW.timestamp() - 3600,) * 2)               # file newer than the import
    assert "registry_changed" in codes(check_all(layout)[0], "warn")


def test_a_missing_database_warns_and_is_never_created(layout):
    layout["db"].unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(layout["db"]) + suffix).unlink(missing_ok=True)
    checks, code = check_all(layout)
    assert code == 2 and "state_missing" in codes(checks, "warn")
    assert not layout["db"].exists()


def test_a_stale_state_warns_and_a_corrupt_one_fails(layout):
    checks, code = check_all(layout, now=NOW + timedelta(hours=30))
    assert code == 2 and "state_stale" in codes(checks, "warn")
    layout["db"].write_bytes(b"not a database" * 100)
    Path(str(layout["db"]) + "-wal").unlink(missing_ok=True)
    checks, code = check_all(layout)
    assert code == 1 and "state_corrupt" in codes(checks, "fail")


def test_a_database_without_a_runs_table_fails_and_one_without_runs_warns(layout, tmp_path):
    other = tmp_path / "other.db"
    sqlite3.connect(other).executescript("CREATE TABLE t (x)")
    assert "state_corrupt" in codes(check_all(layout, db_path=other)[0], "fail")
    empty = tmp_path / "empty.db"
    store.open_db(empty).close()
    assert "state_no_runs" in codes(check_all(layout, db_path=empty)[0], "warn")


def test_ci_preflight_defers_the_state_and_registry_checks(layout):
    layout["db"].unlink()
    checks, code = check_all(layout, ci=True)
    assert code == 0 and {"state_deferred", "registry_deferred"} <= codes(checks, "skip")
    assert "state_missing" not in codes(checks)


# ---------------------------------------------------------------- public paths


def test_a_private_field_in_a_public_export_fails(layout):
    (layout["public"] / "direct-coverage.json").write_text(json.dumps({"schema_version": 1, "verdict_counts": {"PASS": 3}}))
    checks, code = check_all(layout)
    assert code == 1 and "leak_non_allowlisted_field" in codes(checks, "fail")


def test_a_plain_database_in_staging_fails_for_a_real_profile_only(layout):
    (layout["staging"] / "direct.db").write_bytes(b"SQLite format 3\x00" + b"x" * 100)
    assert "leak_plain_state_in_staging" in codes(check_all(layout)[0], "fail")
    placeholder = make_candidate()
    placeholder.is_example = True
    assert "leak_plain_state_in_staging" not in codes(check_all(layout, load_candidate=lambda: placeholder)[0])
    (layout["staging"] / "notes.txt").write_text("hello")
    assert "leak_unexpected_staging_file" in codes(check_all(layout)[0], "fail")


def test_a_plain_database_next_to_a_passphrase_fails_for_any_profile(layout):
    (layout["staging"] / "direct.db").write_bytes(b"SQLite format 3\x00" + b"x" * 100)
    placeholder = make_candidate()
    placeholder.is_example = True
    for loader in (lambda: placeholder, lambda: good_candidate(layout)):
        for ci in (False, True):                                          # the workflow's guard step runs --ci --only public_leaks
            ctx = make_ctx(layout, load_candidate=loader, ci=ci, only=("public_leaks",))
            checks = dc.run_checks(ctx)
            assert "leak_plain_state_with_passphrase" in codes(checks, "fail"), (ci, codes(checks))
            assert dc.exit_code(checks, ci) == 1
            assert "SECRETVALUE123" not in dc.render_ci(checks) + dc.render_json(checks)
    no_passphrase = dc.run_checks(make_ctx(layout, load_candidate=lambda: placeholder, env={}, only=("public_leaks",)))
    assert "leak_plain_state_with_passphrase" not in codes(no_passphrase)     # the placeholder profile alone may stage plain
    assert codes(no_passphrase) == {"public_clean"}                           # exactly one finding: the scan is clean
    assert codes(no_passphrase, "ok") == {"public_clean"} and codes(no_passphrase, "fail") == set()


def test_a_real_public_export_passes_the_scan(layout):
    from direct.exporters.coverage import build_coverage, write_coverage
    from direct.exporters.shards import write_role_shards

    conn = store.open_db(layout["db"])
    write_coverage(build_coverage(conn, targets=None), layout["public"] / "direct-coverage.json")
    write_role_shards(conn, layout["public"] / "direct-roles")
    conn.close()
    checks, code = check_all(layout)
    assert code == 0 and "public_clean" in codes(checks)


def test_a_profile_skill_term_in_a_public_file_is_flagged_as_a_warning(layout):
    cand = good_candidate(layout, skills={"never_claim": ["SECRETNEVER-999"]})
    (layout["public"] / "direct-coverage.json").write_text(json.dumps({"schema_version": 1, "note": "SECRETNEVER-999"}))
    checks, code = check_all(layout, load_candidate=lambda: cand)
    assert "leak_private_term" in codes(checks, "warn")
    other = layout["public"] / "api-data.json"                            # legacy public data is not scanned for terms
    other.write_text("SECRETNEVER-999")
    (layout["public"] / "direct-coverage.json").unlink()
    assert "leak_private_term" not in codes(check_all(layout, load_candidate=lambda: cand)[0])


def test_only_runs_the_selected_group(layout):
    ctx = make_ctx(layout, only=("public_leaks",))
    assert {c.group for c in dc.run_checks(ctx)} == {"public_leaks"}
    with pytest.raises(ValueError):
        dc.run_checks(make_ctx(layout, only=("nope",)))


# ---------------------------------------------------------------- the command


@pytest.fixture
def cli_env(layout, monkeypatch):
    monkeypatch.setenv("DIRECT_DB_PATH", str(layout["db"]))
    monkeypatch.setattr(guard, "REPO_ROOT", layout["root"])
    return layout


def run_cli(argv, capsys):
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, out.out + out.err


def test_the_command_exits_one_for_an_undecodable_secret_and_echoes_nothing(cli_env, monkeypatch, capsys):
    monkeypatch.setenv("DIRECT_CANDIDATE_JSON_B64", "SECRETVALUE123!!not-base64")
    code, text = run_cli(["doctor", "--only", "profile"], capsys)
    assert code == 1 and "profile_invalid" not in text and "does not load" in text
    assert "SECRETVALUE123" not in text and "fix:" in text


def test_the_command_with_a_real_secret_profile_prints_no_candidate_value(cli_env, monkeypatch, capsys):
    monkeypatch.setenv("DIRECT_CANDIDATE_JSON_B64", candidate_b64())
    monkeypatch.setenv("DIRECT_STATE_PASSPHRASE", STRONG)
    for argv in (["doctor"], ["doctor", "--ci"], ["doctor", "--json"]):
        code, text = run_cli(argv, capsys)
        assert code in (0, 1, 2)
        assert not [s for s in PRIVATE_SENTINELS + (STRONG,) if s in text], (argv, text)
        assert "the CI secret" in text or "profile_real" in text
    code, text = run_cli(["doctor", "--json"], capsys)
    doc = json.loads(text)
    assert doc["exit_code"] == code and {c["group"] for c in doc["checks"]} >= {"profile", "protection", "public_leaks"}


def test_the_command_never_prints_the_rerank_model_name_from_a_real_secret_profile(cli_env, monkeypatch, capsys):
    doc = json.loads(candidate_json_bytes())
    doc["models"]["rerank_model"] = RERANK_SENTINEL
    monkeypatch.setenv("DIRECT_CANDIDATE_JSON_B64", base64.b64encode(json.dumps(doc).encode()).decode())
    monkeypatch.setenv("DIRECT_STATE_PASSPHRASE", STRONG)
    for argv in (["doctor"], ["doctor", "--ci"], ["doctor", "--json"], ["doctor", "--only", "models"],
                 ["doctor", "--ci", "--json", "--only", "models"]):
        _, text = run_cli(argv, capsys)
        assert "rerank" in text.lower()                                      # the line is there ...
        assert RERANK_SENTINEL not in text and "SECRETRERANK" not in text, argv   # ... without the name
        assert not [x for x in PRIVATE_SENTINELS + (STRONG,) if x in text], argv


def test_doctor_is_offline_and_never_creates_the_database(cli_env, monkeypatch, capsys):
    missing = cli_env["root"] / "never" / "direct.db"
    monkeypatch.setenv("DIRECT_DB_PATH", str(missing))
    code, text = run_cli(["doctor"], capsys)                      # conftest turns any socket use into a failure
    assert "state_missing" in text or "no database file" in text
    assert not missing.exists() and not missing.parent.exists()


def test_the_process_exit_code_is_the_doctor_result(layout, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DIRECT_")}
    env.update({"PYTHONPATH": str(BACKEND), "DIRECT_DB_PATH": str(tmp_path / "none.db"), "DIRECT_CANDIDATE_JSON_B64": "!!!",
                "DIRECT_LOCAL_CANDIDATE_PATH": str(tmp_path / "no-local-candidate.json")})
    res = subprocess.run([sys.executable, "-m", "direct", "doctor", "--ci", "--only", "profile"], cwd=BACKEND, env=env,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 1 and res.stdout.startswith("::error")
    env.pop("DIRECT_CANDIDATE_JSON_B64")
    res = subprocess.run([sys.executable, "-m", "direct", "doctor", "--ci", "--only", "profile"], cwd=BACKEND, env=env,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0 and "::warning" in res.stdout      # placeholder profile in CI mode: warning, exit 0
