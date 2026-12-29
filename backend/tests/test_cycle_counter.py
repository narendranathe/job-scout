import json
import tempfile
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_export_includes_cycle_counter():
    """export() must write metadata.cycle_counter into the JSON output."""
    from export_data import export
    import sqlite3
    with tempfile.TemporaryDirectory() as d:
        db_path = os.path.join(d, "test.db")
        out_path = os.path.join(d, "api-data.json")
        from storage.db import init_db
        init_db(db_path)
        export(db_path, out_path, cycle_counter=7)
        with open(out_path) as f:
            data = json.load(f)
        assert "metadata" in data, "metadata key missing from export"
        assert data["metadata"]["cycle_counter"] == 7


def test_next_cycle_reads_and_increments_meta(db_conn):
    """The cycle counter lives in the database and survives between runs."""
    from core import scrape_orchestrator as orch
    from storage.db import meta_get, meta_set

    meta_set(db_conn, "cycle_counter", "42")
    db_conn.commit()

    assert orch._next_cycle(db_conn) == 43
    assert orch._next_cycle(db_conn) == 44
    assert meta_get(db_conn, "cycle_counter") == "44"
    assert not db_conn.in_transaction
