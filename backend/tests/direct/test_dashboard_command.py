"""07-A1: `python -m direct export-coverage` end to end on a temp DB (offline)."""

import json

from direct import store
from direct.cli import main

from tests.direct.test_dashboard_support import add_role, seed_runs


def _seed(path):
    conn = store.open_db(path)
    seed_runs(conn)
    for i in range(120):
        add_role(conn, f"https://x.test/{i}", verdict="PASS", first_seen_hours_ago=500 - i)
    conn.close()


def test_export_writes_coverage_and_shards(tmp_path, capsys):
    db = tmp_path / "d.db"
    _seed(db)
    out = tmp_path / "public"
    assert main(["--db", str(db), "export-coverage", "--out-dir", str(out), "--no-targets", "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["shards"] == {"pages": 2, "total": 120} and summary["health"] == "red"
    doc = json.loads((out / "direct-coverage.json").read_text("utf-8"))
    assert doc["schema_version"] == 1 and (out / "direct-coverage.json").stat().st_size < 200 * 1024
    assert len(json.loads((out / "direct-roles" / "page-1.json").read_text("utf-8"))["roles"]) == 100
    assert len(json.loads((out / "direct-roles" / "page-2.json").read_text("utf-8"))["roles"]) == 20


def test_no_shards_flag_and_missing_db(tmp_path, capsys):
    db = tmp_path / "d.db"
    _seed(db)
    out = tmp_path / "public"
    assert main(["--db", str(db), "export-coverage", "--out-dir", str(out), "--no-targets", "--no-shards"]) == 0
    assert (out / "direct-coverage.json").exists() and not (out / "direct-roles").exists()
    capsys.readouterr()
    gone = tmp_path / "gone.db"
    assert main(["--db", str(gone), "export-coverage", "--out-dir", str(out)]) == 2
    assert "no database" in capsys.readouterr().err and not gone.exists()


def test_export_includes_never_swept_configured_targets(tmp_path):
    db = tmp_path / "d.db"
    _seed(db)
    out = tmp_path / "public"
    assert main(["--db", str(db), "export-coverage", "--out-dir", str(out), "--no-shards"]) == 0
    doc = json.loads((out / "direct-coverage.json").read_text("utf-8"))
    statuses = {g["status"] for g in doc["not_covered"]}
    assert "never_swept" in statuses and "unsupported" in statuses     # real seed targets vs the 8 seeded companies


def test_default_output_files_are_gitignored():
    import subprocess
    from direct.commands.export_coverage import REPO_ROOT
    r = subprocess.run(["git", "check-ignore", "frontend/public/direct-coverage.json",
                        "frontend/public/direct-roles/page-1.json"], cwd=REPO_ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
