"""Direct-sweep.yml uses slices 1 to 3 and runs doctor first.

The workflow is validated structurally (yaml.safe_load, and actionlint when it is
already installed).  The end-to-end claim "a real-profile run leaves no candidate
data in a plain artifact or cache" is checked by reading the paths the workflow
uploads from the YAML and simulating its save steps against a synthetic profile.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from direct import store
from direct.safe import guard

from tests.direct.test_safe_support import (
    PRIVATE_SENTINELS,
    all_files,
    candidate_b64,
    leaked,
    seed_private_db,
    set_public_layout,
)

REPO = Path(__file__).resolve().parents[3]
BACKEND = REPO / "backend"
WORKFLOW = REPO / ".github" / "workflows" / "direct-sweep.yml"
CANDIDATE_SECRET = "DIRECT_CANDIDATE_JSON_B64"
PASSPHRASE_SECRET = "DIRECT_STATE_PASSPHRASE"
needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is not installed")


@pytest.fixture(scope="module")
def wf():
    text = WORKFLOW.read_text(encoding="utf-8")
    return yaml.safe_load(text), text


@pytest.fixture(scope="module")
def steps(wf):
    return wf[0]["jobs"]["sweep"]["steps"]


def step_named(steps, name):
    return next(s for s in steps if s.get("name") == name)


def index_of(steps, predicate):
    return next(i for i, s in enumerate(steps) if predicate(s))


def uses_secret(step, name):
    return f"secrets.{name}" in yaml.safe_dump(step)


def test_the_workflow_still_parses_and_actionlint_accepts_it_when_installed(wf):
    doc, _ = wf
    assert set(doc["jobs"]) == {"sweep"}
    exe = shutil.which("actionlint")
    if exe is None:
        pytest.skip("actionlint is not installed (structure validated with yaml.safe_load above)")
    res = subprocess.run([exe, str(WORKFLOW)], capture_output=True, text=True, timeout=60)  # pragma: no cover
    assert res.returncode == 0, res.stdout  # pragma: no cover


def test_doctor_is_the_first_direct_step_and_gates_the_rest(steps):
    runs = [s.get("run", "") for s in steps]
    first_direct = next(i for i, r in enumerate(runs) if "python -m direct" in r)
    assert "python -m direct doctor" in runs[first_direct]
    assert "--ci" in runs[first_direct]
    # only checkout / python / dependency installation may come before it
    for s in steps[:first_direct]:
        assert str(s.get("uses", "")).startswith(("actions/checkout", "actions/setup-python")) \
            or "pip install" in s.get("run", ""), s.get("name")
    doctor = steps[first_direct]
    assert doctor.get("continue-on-error") is not True          # a misconfiguration stops the run
    assert doctor.get("if") is None


def test_the_secrets_reach_only_the_steps_that_need_them_and_only_through_env(steps):
    holders = {n: [s["name"] for s in steps if uses_secret(s, n)] for n in (CANDIDATE_SECRET, PASSPHRASE_SECRET)}
    assert set(holders[CANDIDATE_SECRET]) == {"Doctor (preflight)", "Materialize candidate profile"}
    assert set(holders[PASSPHRASE_SECRET]) == {"Doctor (preflight)", "Publication guard", "Restore state (decrypt)",
                                               "Save state (encrypt)"}        # the guard needs it to flag plain state + passphrase
    for s in steps:                                              # never interpolated into a script
        assert "secrets." not in s.get("run", ""), s["name"]
    for name, step_names in holders.items():
        for step_name in step_names:
            assert name in step_named(steps, step_name)["env"], (name, step_name)


def test_scripts_never_echo_or_decode_a_secret_or_trace_commands(wf):
    _, text = wf
    code = "\n".join(s.get("run", "") for s in wf[0]["jobs"]["sweep"]["steps"])
    assert "set -x" not in code and "set -o xtrace" not in code
    assert not re.search(r"(echo|printf|cat)[^\n]*(CANDIDATE_JSON_B64|STATE_PASSPHRASE)", code)
    assert "base64" not in code                                  # decoding is done in python, in memory
    assert "--passphrase" not in code and "-k " not in code      # never on an argument list


def test_the_profile_is_materialized_before_anything_scores_roles(steps):
    mat = index_of(steps, lambda s: s.get("name") == "Materialize candidate profile")
    sweep = index_of(steps, lambda s: "python -m direct sweep" in s.get("run", ""))
    doctor = index_of(steps, lambda s: "python -m direct doctor" in s.get("run", ""))
    assert doctor < mat < sweep
    run = steps[mat]["run"]
    assert "direct.safe.secret_profile materialize" in run and "--github-env" in run
    assert steps[mat]["working-directory"] == "backend"


def test_state_is_restored_through_the_staging_directory_then_decrypted(wf, steps):
    doc, _ = wf
    assert doc["env"]["DIRECT_STAGING_DIR"].endswith("/" + guard.DEFAULT_STAGING_NAME)
    cache_restore = index_of(steps, lambda s: str(s.get("uses", "")).startswith("actions/cache/restore"))
    fallback = index_of(steps, lambda s: "gh run download" in s.get("run", ""))
    decrypt = index_of(steps, lambda s: "state_cli restore" in s.get("run", ""))
    check = index_of(steps, lambda s: "statecheck check" in s.get("run", ""))
    assert cache_restore < fallback < decrypt < check
    assert steps[cache_restore]["with"]["path"] == "${{ env.DIRECT_STAGING_DIR }}"
    assert "--dir \"$DIRECT_STAGING_DIR\"" in steps[fallback]["run"]
    assert "--github-env" in steps[decrypt]["run"]               # exports DIRECT_STATE_UNPROTECTED for the alarm


def test_state_is_encrypted_after_finalize_and_before_the_cache_and_artifact_saves(steps):
    finalize = index_of(steps, lambda s: "statecheck finalize" in s.get("run", ""))
    encrypt = index_of(steps, lambda s: "state_cli save" in s.get("run", ""))
    saves = [i for i, s in enumerate(steps)
             if str(s.get("uses", "")).startswith("actions/cache/save")
             or (str(s.get("uses", "")).startswith("actions/upload-artifact") and s.get("with", {}).get("name") == "direct-state")]
    assert len(saves) == 2 and finalize < encrypt < min(saves)
    for i in saves:
        assert steps[i]["with"]["path"] == "${{ env.DIRECT_STAGING_DIR }}"
        assert "always()" in steps[i]["if"]
        assert "hashFiles('.direct-staging/**') != ''" in steps[i]["if"]    # nothing staged -> nothing saved
    assert steps[encrypt]["if"] == "always()"


STATE_ARTIFACT_STEP = "Save state (artifact fallback)"


def _evaluate_if(condition: str, *, state_artifact: str, real_profile: str) -> bool:
    """Evaluate the small GitHub expression subset the artifact step uses (an unset variable is '')."""
    expr = str(condition).strip()
    if expr.startswith("${{"):
        expr = expr[3:-2].strip()
    expr = expr.replace("always()", "True")
    expr = re.sub(r"hashFiles\('[^']*'\)\s*!=\s*''", "True", expr)          # something is staged
    expr = expr.replace("vars.DIRECT_STATE_ARTIFACT", repr(state_artifact))
    expr = expr.replace("env.DIRECT_REAL_PROFILE", repr(real_profile))
    expr = expr.replace("&&", " and ").replace("||", " or ")
    assert re.fullmatch(r"[\sA-Za-z0-9'!=()_]*", expr), expr                     # nothing but the subset
    return bool(eval(expr, {"__builtins__": {}}, {}))                          # noqa: S307 - our own workflow file


def test_the_state_artifact_is_uploaded_only_by_the_default_rule(steps):
    """vars.DIRECT_STATE_ARTIFACT == 'true', or (not 'false' and not a real-profile run)."""
    uploads = [s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact")
               and s.get("with", {}).get("name") == "direct-state"]
    assert [s["name"] for s in uploads] == [STATE_ARTIFACT_STEP]
    condition = uploads[0]["if"]
    assert "vars.DIRECT_STATE_ARTIFACT == 'true'" in condition
    assert "vars.DIRECT_STATE_ARTIFACT != 'false'" in condition
    assert "env.DIRECT_REAL_PROFILE != 'true'" in condition                     # exported by "Materialize candidate profile"
    assert "always()" in condition and "hashFiles('.direct-staging/**') != ''" in condition
    table = {  # (variable, DIRECT_REAL_PROFILE) -> uploaded?
        ("", ""): True,            # placeholder run, variable unset: as before
        ("", "true"): False,       # REAL-profile run, variable unset: NO state artifact
        ("true", "true"): True,    # the owner opted in explicitly
        ("true", ""): True,
        ("false", ""): False,      # the old opt-out still works
        ("false", "true"): False,
        ("1", ""): True,           # only the literal 'true' opts a real-profile run in
        ("1", "true"): False,
        ("", "false"): True,
    }
    for (variable, real), expected in table.items():
        assert _evaluate_if(condition, state_artifact=variable, real_profile=real) is expected, (variable, real)


def test_the_state_cache_steps_and_the_artifact_restore_fallback_are_unchanged(steps):
    cache_save = next(s for s in steps if str(s.get("uses", "")).startswith("actions/cache/save"))
    assert cache_save["if"] == "always() && hashFiles('.direct-staging/**') != ''"        # no variable, no profile test
    assert cache_save["with"]["key"] == "direct-state-v2-${{ github.run_id }}-${{ github.run_attempt }}"
    fallback = step_named(steps, "Restore state (artifact fallback)")
    assert fallback["if"] == "steps.state_cache.outputs.cache-matched-key == '' && vars.DIRECT_STATE_ARTIFACT != 'false'"
    assert step_named(steps, STATE_ARTIFACT_STEP)["with"]["retention-days"] == 90


def test_real_profile_runs_export_the_flag_the_artifact_rule_reads(steps):
    """The rule reads env.DIRECT_REAL_PROFILE; the materialize step is what sets it (to 'true', for a real profile only)."""
    materialize = step_named(steps, "Materialize candidate profile")
    assert "secret_profile materialize" in materialize["run"] and "--github-env" in materialize["run"]
    source = (BACKEND / "direct" / "safe" / "secret_profile.py").read_text(encoding="utf-8")
    assert 'ENV_REAL_PROFILE = "DIRECT_REAL_PROFILE"' in source
    assert steps.index(materialize) < steps.index(step_named(steps, STATE_ARTIFACT_STEP))


def test_the_working_database_directory_is_never_uploaded_or_cached(steps):
    for s in steps:
        if str(s.get("uses", "")).startswith(("actions/cache", "actions/upload-artifact")):
            assert ".direct-state" not in str(s["with"].get("path", "")), s["name"]


def test_every_cache_and_artifact_path_is_staging_or_a_public_export(wf, steps):
    allowed = {"${{ env.DIRECT_STAGING_DIR }}", "frontend/public/direct-coverage.json", "frontend/public/direct-roles/",
               "${{ env.FASTEMBED_CACHE_PATH }}"}
    seen = set()
    for s in steps:
        if str(s.get("uses", "")).startswith(("actions/cache", "actions/upload-artifact")):
            for line in str(s["with"]["path"]).split("\n"):
                if line.strip():
                    seen.add(line.strip())
    assert seen <= allowed, seen - allowed
    assert "${{ env.DIRECT_STAGING_DIR }}" in seen and "frontend/public/direct-coverage.json" in seen


def test_the_coverage_export_is_public_mode_and_guarded_before_upload(steps):
    export = step_named(steps, "Export coverage")
    assert export["env"]["DIRECT_EXPORT_MODE"] == "public"
    guard_step = step_named(steps, "Publication guard")
    upload = step_named(steps, "Upload coverage export")
    order = [steps.index(x) for x in (export, guard_step, upload)]
    assert order == sorted(order)
    assert "python -m direct doctor" in guard_step["run"] and "--only public_leaks" in guard_step["run"]
    assert "steps.guard.outcome == 'success'" in upload["if"]
    assert guard_step["id"] == "guard" and guard_step.get("continue-on-error") is True


def test_the_header_documents_the_safe_real_profile_stance(wf):
    _, text = wf
    header = text.split("name:", 1)[0]
    for needle in (CANDIDATE_SECRET, PASSPHRASE_SECRET, "state_unprotected", "ciphertext", "doctor",
                   "metadata", "DIRECT_STATE_ARTIFACT"):
        assert needle in header, needle
    assert "SECRETVALUE" not in text


# --------------------------------------------------------------------------- simulate the workflow's save path


def _run_state_cli(action, db, staging, env_extra, tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in (CANDIDATE_SECRET, PASSPHRASE_SECRET)}
    env.update({"DIRECT_STAGING_DIR": str(staging), "GITHUB_ENV": str(tmp_path / "gh_env")}, **env_extra)
    return subprocess.run([sys.executable, "-m", "direct.safe.state_cli", action, "--db", str(db), "--staging", str(staging)],
                          cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)


def _prepare(tmp_path):
    db = tmp_path / ".direct-state" / "direct.db"
    db.parent.mkdir()
    conn = store.open_db(db)
    seed_private_db(conn)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    staging = tmp_path / ".direct-staging"
    return db, staging


def test_real_profile_without_a_passphrase_stages_nothing_and_flags_the_alarm(tmp_path):
    db, staging = _prepare(tmp_path)
    res = _run_state_cli("save", db, staging, {CANDIDATE_SECRET: candidate_b64()}, tmp_path)
    assert res.returncode == 0, res.stderr
    assert all_files(staging) == []
    assert "DIRECT_STATE_UNPROTECTED=true" in (tmp_path / "gh_env").read_text()
    assert leaked(all_files(tmp_path / "x"), PRIVATE_SENTINELS) == []
    assert not any(s in res.stdout + res.stderr for s in PRIVATE_SENTINELS)


@needs_openssl
def test_real_profile_with_a_passphrase_leaves_only_ciphertext_in_every_uploadable_place(tmp_path, monkeypatch):
    db, staging = _prepare(tmp_path)
    public, _ = set_public_layout(monkeypatch, tmp_path)
    passphrase = "SECRETVALUE123-passphrase-for-tests"
    res = _run_state_cli("save", db, staging, {CANDIDATE_SECRET: candidate_b64(), PASSPHRASE_SECRET: passphrase}, tmp_path)
    assert res.returncode == 0, res.stderr
    assert [p.name for p in all_files(staging)] == ["direct.db.enc"]
    # the public export (what the workflow uploads next to it) is metadata only
    from direct.exporters.public import write_public_coverage, write_public_shards  # noqa: F401
    from direct.exporters.coverage import build_coverage, write_coverage
    from direct.exporters.shards import write_role_shards
    conn = store.open_db(db)
    write_coverage(build_coverage(conn, targets=None), public / "direct-coverage.json")
    write_role_shards(conn, public / "direct-roles")
    conn.close()
    everything = all_files(public, staging)
    assert leaked(everything) == []
    assert guard.scan_public_paths(real_profile=True) == []
    assert not any(s in res.stdout + res.stderr for s in PRIVATE_SENTINELS + (passphrase,))


# --------------------------------------------------------------------------- docs


def test_the_docs_have_one_section_for_this_prd_and_it_matches_the_commands():
    text = (REPO / "docs" / "direct-sourcing.md").read_text(encoding="utf-8")
    heading = "## Safe real-profile mode, publication stance and first-run doctor"
    assert text.count(heading) == 1 and text.index(heading) > text.index("## Known gaps")    # after "Known gaps"
    # Read up to the next level-2 heading, so other PRDs can add sections after this one.
    section = text.split(heading, 1)[1].split("\n## ", 1)[0]
    assert "\n## " not in section
    for needle in ("DIRECT_CANDIDATE_JSON_B64", "DIRECT_STATE_PASSPHRASE", "state_unprotected", "doctor --ci",
                   "import-registry --dry-run", "python -m direct init", "exit codes", "private", "public"):
        assert needle.lower() in section.lower(), needle
    from direct import cli
    from direct.safe.doctor_checks import GROUPS

    names = set(cli.build_parser()._subparsers._group_actions[0].choices)
    assert {"doctor", "init", "import-registry"} <= names
    for group in GROUPS:
        assert group in section
    assert not any(s in text for s in PRIVATE_SENTINELS)
