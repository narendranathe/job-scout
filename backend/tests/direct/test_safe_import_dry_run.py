"""PRD #159 slice 6: ``import-registry --dry-run`` reports counts, unmatched rows and title-only examples."""

from __future__ import annotations

import json
import shutil

from direct import store
from direct.cli import main
from direct.dedupe import index as applied_index
from direct.models import NormalizedRole

from tests.direct.test_safe_support import FIXTURES, ts

MIXED = FIXTURES / "registry_mixed.json"
UNUSABLE = FIXTURES / "registry_unusable.json"


def dry(tmp_path, capsys, *extra, registry=MIXED, db=None):
    argv = ["--db", str(db or tmp_path / "t.db"), "import-registry", "--registry", str(registry), "--dry-run", *extra]
    code = main(argv)
    return code, capsys.readouterr().out


def test_counts_cover_every_kind_of_row(tmp_path, capsys):
    code, out = dry(tmp_path, capsys, "--json")
    assert code == 0
    info = json.loads(out)["sources"]["registry"]
    assert (info["rows"], info["entries"], info["skipped"]) == (8, 6, 2)
    assert info["unusable_refs"] == ["row 7", "row 8"]
    assert (info["with_url"], info["id_only"], info["title_only"]) == (2, 1, 3)
    assert (info["handled"], info["passive"]) == (5, 1)
    assert info["would_replace"] == 0 and info["written"] == 0


def test_text_report_names_unusable_rows_and_shows_title_only_examples(tmp_path, capsys):
    code, out = dry(tmp_path, capsys)
    assert code == 0 and "would import 6 entries from 8 rows" in out          # the historical line stays
    assert "unusable rows: 2 (row 7, row 8)" in out
    assert "title-only: 3" in out
    assert "row 4: Gamma Synthetic | Staff Analytics Engineer" in out
    assert "row 2" not in out.split("title-only examples")[-1]                # a url row is never listed as title-only
    assert "dry run: nothing was written" in out


def test_examples_are_limited_and_can_be_switched_off(tmp_path, capsys):
    _, one = dry(tmp_path, capsys, "--examples", "1")
    assert one.count(" Synthetic | ") == 1
    _, none = dry(tmp_path, capsys, "--examples", "0")
    assert " Synthetic | " not in none and "title-only: 3" in none


def test_long_example_values_are_truncated(tmp_path, capsys):
    reg = tmp_path / "long.json"
    reg.write_text(json.dumps([{"company": "C" * 200, "title": "T" * 200}]))
    _, out = dry(tmp_path, capsys, registry=reg)
    assert "C" * 41 not in out and "T" * 41 not in out


def test_dry_run_writes_nothing_and_never_creates_the_database(tmp_path, capsys):
    db = tmp_path / "never.db"
    code, _ = dry(tmp_path, capsys, db=db)
    assert code == 0 and not db.exists()


def test_dry_run_leaves_an_existing_index_untouched_and_reports_what_it_would_replace(tmp_path, capsys):
    db = tmp_path / "t.db"
    assert main(["--db", str(db), "import-registry", "--registry", str(MIXED)]) == 0
    capsys.readouterr()
    before = db.read_bytes()
    code, out = dry(tmp_path, capsys, "--json", db=db)
    assert json.loads(out)["sources"]["registry"]["would_replace"] == 6
    assert db.read_bytes() == before
    conn = store.open_db(db)
    assert applied_index.count_entries(conn) == {"registry": 6}
    conn.close()


def test_the_report_says_how_many_entries_match_a_stored_role(tmp_path, capsys):
    db = tmp_path / "t.db"
    conn = store.open_db(db)
    store.upsert_role(conn, NormalizedRole(url="https://boards.example.test/acme-synthetic/jobs/9100001", company="Acme Synthetic",
                                           title="Senior Data Engineer", location="Remote", ats="examplehub", description=""), ts(5))
    store.upsert_role(conn, NormalizedRole(url="https://x.example.test/staff", company="Gamma Synthetic",
                                           title="Staff Analytics Engineer", location="Remote", ats="examplehub", description=""), ts(5))
    conn.close()
    _, out = dry(tmp_path, capsys, "--json", db=db)
    info = json.loads(out)["sources"]["registry"]
    assert info["matches_stored_roles"] == 2 and info["roles_considered"] == 2
    code, text = dry(tmp_path, capsys, db=db)
    assert "2 of 6 entries match a stored role" in text


def test_a_file_with_no_usable_rows_fails_with_exit_two_and_a_hint(tmp_path, capsys):
    code, out = dry(tmp_path, capsys, registry=UNUSABLE)
    assert code == 2 and "no usable rows" in out and "url, an id or company + title" in out


def test_a_missing_file_is_reported_without_its_path(tmp_path, capsys):
    code, out = dry(tmp_path, capsys, registry=tmp_path / "secret-folder" / "gone.json")
    assert code == 2 and "FAILED" in out and "secret-folder" not in out


def test_most_rows_matching_by_title_only_is_called_out(tmp_path, capsys):
    reg = tmp_path / "titles.json"
    reg.write_text(json.dumps([{"company": f"Co{i}", "title": "Data Engineer"} for i in range(5)]
                              + [{"url": "https://jobs.example.test/1"}]))
    _, out = dry(tmp_path, capsys, registry=reg)
    assert "matched by company + title only" in out


def test_a_real_import_still_prints_counts_only(tmp_path, capsys):
    db = tmp_path / "t.db"
    code = main(["--db", str(db), "import-registry", "--registry", str(MIXED)])
    out = capsys.readouterr().out
    assert code == 0 and "Synthetic" not in out and "title-only examples" not in out
