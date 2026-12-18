"""The CLI can write the run stats to a file for the scheduled workflow."""
import json
import sys

import pytest

import main as cli


@pytest.fixture
def cli_run(monkeypatch, tmp_path):
    """Run main() with the scrape and the export replaced by stubs."""
    stats = {"companies": 100, "found": 900, "new": 5, "updated": 80,
             "errors": 3, "skipped": 40, "relevant": 85, "cycle": 12}
    monkeypatch.setattr(cli, "run_scrape", lambda conn, **kw: dict(stats))
    monkeypatch.setattr(cli, "export_json", lambda db, cycle=0: {})

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["main.py", "--db", str(tmp_path / "t.db"), *args])
        cli.main()

    return run, stats


def test_stats_out_writes_the_run_stats_as_json(cli_run, tmp_path):
    run, stats = cli_run
    out = tmp_path / "nested" / "scrape-stats.json"

    run("--stats-out", str(out))

    assert json.loads(out.read_text()) == stats


def test_stats_out_is_optional(cli_run, tmp_path):
    run, _stats = cli_run
    run()  # no flag: nothing is written and nothing breaks
    assert not list(tmp_path.glob("*.json"))
