"""The test/CLI recipes in CONTRACT.md section 11 must run as written."""

import json
import re
import sys
import types
from pathlib import Path

import pytest

from direct import cli, config
from direct.collectors import base as cbase
from direct.stages import base as sbase

CONTRACT = Path(__file__).resolve().parents[2] / "direct" / "CONTRACT.md"


def block(name, lang="python"):
    text = CONTRACT.read_text("utf-8")
    m = re.search(rf"<!-- example:{re.escape(name)} -->\n```{lang}\n(.*?)```", text, re.S)
    assert m, f"CONTRACT.md has no example:{name} block"
    return m.group(1)


def module_from(name, source):
    mod = types.ModuleType(name)
    mod.__file__ = f"<contract:{name}>"
    sys.modules[name] = mod
    exec(compile(source, mod.__file__, "exec"), mod.__dict__)
    return mod


@pytest.fixture
def recipe_modules(monkeypatch):
    """The recipes' own import paths, without writing into the real package."""
    names = ["direct.collectors.ats_examplehub", "direct.stages.knockouts"]
    for n in names:
        monkeypatch.delitem(sys.modules, n, raising=False)
    module_from("direct.collectors.ats_examplehub", block("collector"))
    module_from("direct.stages.knockouts", block("stage"))
    yield
    cbase.clear_registry("examplehub")
    sbase._REGISTRY.pop("example_title", None)
    for n in names:
        sys.modules.pop(n, None)


def run_test_functions(source, tmp_path, **fixtures):
    """Run every ``test_*`` function of a recipe, each with FRESH fixtures
    (like pytest does): ``fixtures`` may hold constants for any name that is
    not one of tmp_db / fake_client."""
    import inspect

    from direct import store
    from direct.http import PoliteClient
    from direct.testing import FakeClock, FakeTransport

    ns = {"__name__": "recipe_test"}
    exec(compile(source, "<contract-test>", "exec"), ns)
    ran = 0
    for name, fn in list(ns.items()):
        if name.startswith("test_") and callable(fn):
            ran += 1
            work = tmp_path / f"run{ran}"
            work.mkdir()
            fresh = dict(fixtures, tmp_path=work)
            fresh["tmp_db"] = store.open_db(work / "db.sqlite")
            fresh["fake_client"] = PoliteClient(FakeTransport(), FakeClock(), cache_dir=work / "cache")
            try:
                fn(**{k: fresh[k] for k in inspect.signature(fn).parameters})
            finally:
                fresh["tmp_db"].close()
    assert ran >= 1
    return ran


def test_collector_test_recipe_runs_as_written(recipe_modules, tmp_path, synthetic_candidate, fixed_now):
    n = run_test_functions(block("collector-test"), tmp_path,
                           synthetic_candidate=synthetic_candidate, fixed_now=fixed_now)
    assert n == 2


def test_stage_test_recipe_runs_as_written(recipe_modules, tmp_path, synthetic_candidate, fixed_now):
    n = run_test_functions(block("stage-test"), tmp_path,
                           synthetic_candidate=synthetic_candidate, fixed_now=fixed_now)
    assert n == 2


def test_command_test_recipe_runs_as_written(tmp_path, monkeypatch, capsys):
    import direct.commands as commands_pkg

    cmd_dir = tmp_path / "cmds"
    cmd_dir.mkdir()
    (cmd_dir / "hello.py").write_text(block("command"))
    monkeypatch.setattr(commands_pkg, "__path__", list(commands_pkg.__path__) + [str(cmd_dir)])
    monkeypatch.delitem(sys.modules, "direct.commands.hello", raising=False)
    cli.COMMAND_IMPORT_ERRORS.clear()
    try:
        assert run_test_functions(block("command-test"), tmp_path, capsys=capsys) == 1
    finally:
        sys.modules.pop("direct.commands.hello", None)
        cli.COMMAND_IMPORT_ERRORS.clear()


def test_end_to_end_cli_recipe(recipe_modules, tmp_path, monkeypatch, capsys):
    targets_dir = tmp_path / "targets"
    targets_dir.mkdir()
    (targets_dir / "local.json").write_text(block("e2e-targets", "json"))
    fixtures = tmp_path / "examplehub-fixtures"
    fixtures.mkdir()
    (fixtures / "routes.json").write_text(block("e2e-routes", "json"))
    (fixtures / "jobs.json").write_text(block("e2e-jobs", "json"))
    json.loads((fixtures / "jobs.json").read_text())  # the doc's JSON is valid
    monkeypatch.setattr(config, "TARGETS_DIR", targets_dir)
    # discover_collectors() imports the real package; the recipe module is already in sys.modules
    # under its real import path, so re-registering it is all discovery needs.
    from direct.collectors import ats_examplehub  # noqa: F401  (the recipe module)

    db = tmp_path / "e2e.db"
    rc = cli.main(["sweep", "--targets", "Acme", "--fixtures-dir", str(fixtures), "--mode", "fast",
                   "--db", str(db)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "1 targets" in out and "roles seen=1 new=1" in out
    assert cli.main(["status", "--db", str(db)]) == 0
    capsys.readouterr()
