"""The recipes in CONTRACT.md must actually work (acceptance 00-A4)."""

import importlib
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from direct import store
from direct.collectors import base as cbase
from direct.models import Target
from direct.pipeline import run_sweep
from direct.stages import base as sbase

CONTRACT = Path(__file__).resolve().parents[2] / "direct" / "CONTRACT.md"
NOW = datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)


def example(name: str) -> str:
    text = CONTRACT.read_text("utf-8")
    m = re.search(rf"<!-- example:{name} -->\n```python\n(.*?)```", text, re.S)
    assert m, f"CONTRACT.md has no example:{name} block"
    return m.group(1)


def test_contract_has_required_sections():
    text = CONTRACT.read_text("utf-8")
    for needle in ("## 1. Schema", "## 2. Vocabulary", "## 3. Collectors", "## 5. Stages", "## 6. Sweep",
                   "## 9. Test helpers", "## 10. Ownership", "## 11. Recipes", "R5", "live-request",
                   "Live requests", "tmp_db", "fake_client", "synthetic_candidate", "make_role", "fixed_clock"):
        assert needle in text, needle
    assert len(example("collector").strip().splitlines()) <= 17  # the "15 lines" promise (+ imports)
    for stream in ("00 foundation", "01 ats-collectors", "02 hard-portals", "03 scoring", "04 mcp-server",
                   "05 scheduler-alerts", "06 eval-dedupe", "07 dashboard-coverage", "integrator"):
        assert stream in text


def test_collector_recipe_passes_through_the_registry_and_a_sweep(tmp_db, fake_client, synthetic_candidate, tmp_path, monkeypatch):
    # write the recipe into a real throwaway package so *discovery* finds it
    pkg = tmp_path / "recipe_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "ats_examplehub.py").write_text(example("collector"))
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        found = cbase.discover_collectors("recipe_pkg")
        assert list(found) == ["examplehub"]
        fake_client.transport.add_json("GET", "https://api.examplehub.test/v1/boards/acme/jobs", {"jobs": [
            {"id": 7, "url": "https://examplehub.test/acme/7", "title": "Senior Data Engineer",
             "location": "Remote", "posted": "2026-12-15", "desc": "Synthetic."}]})
        res = run_sweep(tmp_db, [Target("Acme", "examplehub", params={"slug": "acme"})], found, [],
                        fake_client, synthetic_candidate, NOW)
        entry = res.coverage["targets"][0]
        assert entry["status"] == "ok" and entry["count"] == 1 and entry["requests"] == 2
        row = store.get_role(tmp_db, "https://examplehub.test/acme/7")
        assert row["posted_at"] == "2026-12-15T00:00:00Z" and row["first_seen_at"] == "2026-12-16T08:00:00Z"
        # and the failure path of the recipe maps HttpResult flags to coverage statuses
        fake_client.transport.routes.clear()
        fake_client.transport.add("GET", "https://api.examplehub.test/v1/boards/acme/jobs", 403)
        res2 = run_sweep(tmp_db, [Target("Acme", "examplehub", params={"slug": "acme"})], found, [],
                         fake_client, synthetic_candidate, NOW)
        assert res2.coverage["targets"][0]["status"] == "blocked"
    finally:
        cbase.clear_registry("examplehub")
        for name in [m for m in sys.modules if m.startswith("recipe_pkg")]:
            del sys.modules[name]


def test_stage_recipe_runs(tmp_db, fake_client, synthetic_candidate, make_role, tmp_path, monkeypatch):
    pkg = tmp_path / "recipe_stage_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "knockouts.py").write_text(example("stage"))
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        stages = sbase.discover_stages("recipe_stage_pkg")
        assert [s.name for s in stages] == ["example_title"]
        from direct.collectors.base import CollectResult, Collector
        from direct.models import CoverageEntry

        roles = [make_role(title="Data Engineer Intern"), make_role(title="Senior Data Engineer")]

        class C(Collector):
            ats = "examplehub"

            def collect(self, target, client, ctx):
                return CollectResult(roles, CoverageEntry(target.company, target.ats, "ok"))

        res = run_sweep(tmp_db, [Target("ExampleCo", "examplehub")], {"examplehub": [C()]}, stages,
                        fake_client, synthetic_candidate, NOW)
        assert res.cut_counts == {"example_title.reject_term": 1}
        verdicts = {r["title"]: r["verdict"] for r in store.list_roles(tmp_db)}
        assert verdicts == {"Data Engineer Intern": "KNOCKOUT", "Senior Data Engineer": "UNSCORED"}
    finally:
        sbase._REGISTRY.pop("example_title", None)
        for name in [m for m in sys.modules if m.startswith("recipe_stage_pkg")]:
            del sys.modules[name]


def test_command_recipe_is_discovered_by_the_cli(tmp_path, monkeypatch, capsys):
    import direct.commands as commands_pkg

    cmd_dir = tmp_path / "cmds"
    cmd_dir.mkdir()
    (cmd_dir / "hello.py").write_text(example("command"))
    (cmd_dir / "broken.py").write_text("raise RuntimeError('boom at import')\n")
    (cmd_dir / "noregister.py").write_text("x = 1\n")
    monkeypatch.setattr(commands_pkg, "__path__", list(commands_pkg.__path__) + [str(cmd_dir)])
    for mod in ("hello", "broken", "noregister"):
        monkeypatch.delitem(sys.modules, f"direct.commands.{mod}", raising=False)
    from direct import cli

    cli.COMMAND_IMPORT_ERRORS.clear()
    assert cli.main(["--db", str(tmp_path / "h.db"), "hello", "--name", "tester"]) == 0
    assert "hello tester: 0 roles" in capsys.readouterr().out
    # broken command modules are reported but do not take the CLI down
    assert "direct.commands.broken" in cli.COMMAND_IMPORT_ERRORS
    assert "direct.commands.noregister" in cli.COMMAND_IMPORT_ERRORS
    assert cli.main(["--db", str(tmp_path / "h.db"), "status"]) == 0
    cli.COMMAND_IMPORT_ERRORS.clear()
    for mod in ("hello", "broken", "noregister"):
        sys.modules.pop(f"direct.commands.{mod}", None)
