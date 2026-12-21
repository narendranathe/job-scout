import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from direct import store
from direct.cli import main
from direct.collectors.base import CollectResult, Collector
from direct.models import CoverageEntry, NormalizedRole

BACKEND = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures" / "foundation"


def run_py(args, tmp_path, env_extra=None, code=None):
    env = dict(os.environ)
    env.update({"DIRECT_DB_PATH": str(tmp_path / "cli.db"), "DIRECT_CACHE_DIR": str(tmp_path / "cache"),
                "PYTHONDONTWRITEBYTECODE": "1"})
    env.pop("DIRECT_CANDIDATE_PATH", None)
    env["DIRECT_LOCAL_CANDIDATE_PATH"] = str(tmp_path / "no-local-candidate.json")
    env.update(env_extra or {})
    cmd = [sys.executable] + (["-c", code] if code else ["-m", "direct"] + args)
    return subprocess.run(cmd, cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60)


def test_import_direct_and_cli_with_optional_deps_blocked(tmp_path):
    code = textwrap.dedent('''
        import sys, importlib.abc
        BLOCKED = {"sqlite_vec", "fastembed", "mcp", "ollama"}
        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path, target=None):
                if name.split(".")[0] in BLOCKED:
                    raise ImportError("blocked optional dependency: " + name)
        sys.meta_path.insert(0, Block())
        import direct, direct.cli
        from direct import models, schema, store, config, http, testing, pipeline
        from direct.collectors import base as cb
        from direct.stages import base as sb
        cb.discover_collectors(); sb.discover_stages()
        assert direct.cli.main(["status", "--db", sys.argv[1]]) == 0
        assert "requests" not in sys.modules, "requests must stay lazily imported"
        assert not (BLOCKED & set(sys.modules))
        print("IMPORT-OK")
    ''')
    env = dict(os.environ, DIRECT_DB_PATH=str(tmp_path / "x.db"))
    res = subprocess.run([sys.executable, "-c", code, str(tmp_path / "blocked.db")], cwd=BACKEND, env=env,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert "IMPORT-OK" in res.stdout


def test_python_dash_m_direct_help_offline(tmp_path):
    res = run_py(["--help"], tmp_path)
    assert res.returncode == 0, res.stderr
    for cmd in ("sweep", "status", "seed-targets", "show-config"):
        assert cmd in res.stdout


def test_python_dash_m_direct_status_offline_temp_db(tmp_path):
    res = run_py(["--db", str(tmp_path / "t.db"), "status"], tmp_path)
    assert res.returncode == 0, res.stderr
    assert "0 total" in res.stdout and "none yet" in res.stdout
    assert (tmp_path / "t.db").exists()
    res = run_py(["status", "--json"], tmp_path)  # DB path from $DIRECT_DB_PATH
    assert json.loads(res.stdout)["roles"]["total"] == 0
    assert json.loads(res.stdout)["db"].endswith("cli.db")


def test_show_config_prints_no_candidate_values(tmp_path):
    local = tmp_path / "cand.json"
    from direct.testing import SYNTHETIC_CANDIDATE

    local.write_text(json.dumps(SYNTHETIC_CANDIDATE))
    res = run_py(["show-config"], tmp_path, {"DIRECT_CANDIDATE_PATH": str(local)})
    assert res.returncode == 0, res.stderr
    assert "is_example     : False" in res.stdout and str(local) in res.stdout
    for secret in ("fakeskill", "111111", "99999", "Testland", "fake clearance"):
        assert secret not in res.stdout
    res = run_py(["show-config", "--json"], tmp_path)
    assert json.loads(res.stdout)["candidate_is_example"] is True


def test_show_config_reports_invalid_candidate(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"lane_titles": ["x"], "oops": 1}')
    res = run_py(["show-config", "--candidate", str(bad)], tmp_path)
    assert res.returncode == 1 and "oops: unknown key" in res.stdout


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "usage:" in capsys.readouterr().out


class StripeCollector(Collector):
    ats = "greenhouse"

    def collect(self, target, client, ctx):
        res = client.get(f"https://boards.example.test/v1/{target.params['slug']}/jobs")
        if not res.ok:
            return CollectResult([], CoverageEntry(target.company, target.ats, res.suggested_status))
        roles = [NormalizedRole(url=j["url"], company=target.company, title=j["title"], location=j["location"],
                                ats=target.ats, description=j["desc"], external_id=str(j["id"]))
                 for j in res.json()["jobs"]]
        return CollectResult(roles, CoverageEntry(target.company, target.ats, "ok", http_status=res.status))


@pytest.fixture
def patched_discovery(monkeypatch):
    from direct.collectors import base

    monkeypatch.setattr(base, "discover_collectors", lambda *a, **k: {"greenhouse": [StripeCollector()]})


def test_sweep_with_fixtures_dir_is_offline_and_persists(tmp_path, patched_discovery, capsys, monkeypatch):
    db = tmp_path / "s.db"
    rc = main(["--db", str(db), "sweep", "--targets", "Stripe", "--fixtures-dir", str(FIXTURES)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "1 targets" in out and "roles seen=2" in out and "example.json" in out
    conn = store.open_db(db)
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 2
    assert store.latest_runs(conn, 1)[0]["coverage"]["flags"]["candidate_is_example"] is True
    conn.close()
    rc = main(["--db", str(db), "status"])
    assert rc == 0 and "run #1" in capsys.readouterr().out


def test_sweep_dry_run_persists_nothing(tmp_path, patched_discovery, capsys):
    db = tmp_path / "d.db"
    assert main(["--db", str(db), "sweep", "--targets", "stripe", "--fixtures-dir", str(FIXTURES), "--dry-run"]) == 0
    assert "dry run" in capsys.readouterr().out
    conn = store.open_db(db)
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_sweep_json_and_budget_abort(tmp_path, patched_discovery, capsys):
    db = tmp_path / "j.db"
    assert main(["--db", str(db), "sweep", "--targets", "Stripe", "--fixtures-dir", str(FIXTURES), "--json"]) == 0
    cov = json.loads(capsys.readouterr().out)
    assert cov["targets"][0]["company"] == "Stripe" and cov["targets"][0]["requests"] == 2
    assert main(["--db", str(db), "sweep", "--targets", "Stripe", "--fixtures-dir", str(FIXTURES),
                 "--max-requests", "1"]) == 3
    assert "budget" in capsys.readouterr().out


def test_sweep_unknown_target_filter(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "n.db"), "sweep", "--targets", "NoSuchCompany*"]) == 2


def test_sweep_unsupported_targets_without_collectors(tmp_path, capsys, monkeypatch):
    from direct.collectors import base

    monkeypatch.setattr(base, "discover_collectors", lambda *a, **k: {})
    # a playwright target has no collector anywhere: reported, not crashed
    assert main(["sweep", "--targets", "Jane Street", "--fixtures-dir", str(FIXTURES), "--db", str(tmp_path / "u.db")]) == 0
    assert "unsupported=1" in capsys.readouterr().out
