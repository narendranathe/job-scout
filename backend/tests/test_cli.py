"""The command line (backend/cli.py).

Every test runs ``main([...])`` in this process on temporary databases, with no
network. Scrapes use made-up scrapers and companies.
"""
from storage.migrations import migrate


def test_migrating_a_database_writes_nothing_to_stdout(tmp_path, capsys):
    migrate(str(tmp_path / "new.db"))

    assert capsys.readouterr().out == ""
