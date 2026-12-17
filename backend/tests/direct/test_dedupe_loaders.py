"""Stream 06: tolerant registry / Notion loaders, applied_index and import-registry (offline)."""

import json
from pathlib import Path

import pytest

from direct import store
from direct.cli import main
from direct.dedupe import index as applied_index
from direct.dedupe.loaders import AppliedEntry, entry_from_row, load_file, parse_text
from direct.dedupe.notion import load_notion_snapshot, parse_notion_snapshot
from direct.dedupe.registry import load_registry, parse_registry

FIX = Path(__file__).parent / "fixtures" / "dedupe"


# ------------------------------------------------------------------ registry shapes


@pytest.mark.parametrize("name,shape,entries,skipped", [
    ("registry_list.json", "list", 6, 0),
    ("registry_keyed.json", "keyed", 3, 0),
    ("registry_applications.json", "applications", 6, 0),
    ("registry_entries.json", "entries", 3, 0),
    ("registry_jsonl.jsonl", "jsonl", 3, 1),
])
def test_registry_shapes(name, shape, entries, skipped):
    res = load_registry(FIX / name)
    assert res.ok and res.shape == shape
    assert (len(res.entries), res.skipped) == (entries, skipped)
    assert all(e.source == "registry" for e in res.entries)


def test_registry_field_aliases_map_to_the_minimal_fields():
    res = load_registry(FIX / "registry_list.json")
    by_url = {e.url: e for e in res.entries if e.url}
    e = by_url["https://boards.greenhouse.io/exampleco/jobs/9000001"]
    assert (e.company, e.title, e.status) == ("ExampleCo", "Senior Data Engineer", "applied")
    assert by_url["https://jobs.lever.co/sampleinc/11111111-2222-3333-4444-555555555555"].company == "Sample Inc"  # apply_url / employer / role
    fake = by_url["https://careers.fakeco.example.test/job/9000003"]
    assert (fake.company, fake.title) == ("Fake Co", "ML Engineer")  # "Company Name" / "Position"
    assert by_url["https://jobs.example.test/ref/9000004"].company == "Linky"  # link
    ids = {e.external_id for e in res.entries}
    assert {"REQ-9000005", "R-9000006"} <= ids  # job_id / req_id


def test_registry_unknown_fields_are_never_kept():
    res = load_registry(FIX / "registry_list.json")
    assert all(not hasattr(e, "internal_note") for e in res.entries)
    assert "internal_note" not in json.dumps([vars(e) for e in res.entries])


def test_registry_dict_keyed_by_url_and_by_id():
    res = load_registry(FIX / "registry_keyed.json")
    urls = {e.url for e in res.entries if e.url}
    assert "https://jobs.lever.co/sampleinc/11111111-2222-3333-4444-555555555555" in urls  # {url: "applied"}
    assert any(e.external_id == "9000005" and e.company == "No Url Co" for e in res.entries)  # {id: {...}}
    assert {e.status for e in res.entries if e.url.startswith("https://jobs.lever")} == {"applied"}


def test_registry_wrapper_metadata_is_ignored():
    res = parse_registry(json.dumps({"version": 3, "generated_at": "x", "applications": [{"url": "https://jobs.example.test/1"}]}))
    assert res.shape == "applications" and len(res.entries) == 1 and res.skipped == 0


def test_registry_single_object_and_empty():
    assert len(parse_registry('{"url": "https://jobs.example.test/1", "company": "A"}').entries) == 1
    empty = parse_registry("[]")
    assert empty.ok and empty.entries == [] and empty.rows == 0
    assert parse_registry("").shape == "empty"


def test_registry_nested_container_under_a_wrapper_key():
    res = parse_registry(json.dumps({"data": {"applications": [{"url": "https://jobs.example.test/1"}]}}))
    assert len(res.entries) == 1 and res.shape == "data>applications"


# ------------------------------------------------------------------ malformed tolerance


def test_registry_malformed_rows_are_skipped_and_counted_never_fatal():
    res = load_registry(FIX / "registry_malformed.json")
    assert res.ok
    assert res.rows == 9 and res.skipped == 7 and len(res.entries) == 2
    kept = {e.url for e in res.entries}
    assert kept == {"https://jobs.example.test/ok/1", "https://jobs.example.test/ok/2"}
    second = next(e for e in res.entries if e.url.endswith("/ok/2"))
    assert second.title == "Senior, Data Engineer" and second.status == "Applied"  # list / {"name": ...} values flattened


def test_unparseable_files_report_an_error_instead_of_raising(tmp_path):
    assert "not valid" in load_registry(FIX / "registry_truncated.json").error
    missing = load_registry(tmp_path / "nope.json")
    assert missing.error == "file not found" and missing.entries == []
    binary = tmp_path / "bin.json"
    binary.write_bytes(b"\xff\xfe\x00\x01")
    assert load_registry(binary).error
    assert load_registry(tmp_path).error  # a directory
    big = tmp_path / "big.json"
    big.write_text("[" + ",".join(["{}"] * 5) + "]")
    assert load_file(big, "registry").ok


def test_error_messages_never_contain_paths_or_content(tmp_path):
    secret = tmp_path / "very-private-name.json"
    secret.write_text('[{"url": "https://private.example.test/x", "company": "Private Co"')
    res = load_registry(secret)
    assert "private" not in res.error.lower() and "very-private" not in res.summary()


def test_row_that_raises_is_skipped(monkeypatch):
    import direct.dedupe.loaders as L

    real = L.entry_from_row

    def boom(row, source, ref, key_hint=None):
        if isinstance(row, dict) and row.get("explode"):
            raise RuntimeError("bad row")
        return real(row, source, ref, key_hint)

    monkeypatch.setattr(L, "entry_from_row", boom)
    res = L.parse_text('[{"explode": 1, "url": "https://x.test/1"}, {"url": "https://x.test/2"}]', "registry")
    assert (len(res.entries), res.skipped) == (1, 1)


# ------------------------------------------------------------------ Notion shapes


@pytest.mark.parametrize("name,shape,entries,skipped", [
    ("notion_flat.json", "list", 4, 1),
    ("notion_api.json", "results", 2, 1),
    ("notion.csv", "csv", 3, 1),
    ("notion_rows_wrapped.json", "rows", 1, 0),
])
def test_notion_shapes(name, shape, entries, skipped):
    res = load_notion_snapshot(FIX / name)
    assert res.ok and res.shape == shape
    assert (len(res.entries), res.skipped) == (entries, skipped)
    assert all(e.source == "notion" for e in res.entries)


def test_notion_api_properties_are_flattened_and_name_is_the_company():
    res = load_notion_snapshot(FIX / "notion_api.json")
    first, second = res.entries
    assert (first.company, first.title, first.status) == ("Notion Co", "Senior Data Engineer", "Applied")
    assert first.url == "https://boards.greenhouse.io/notionco/jobs/9100001"
    assert first.date == "2026-11-02"
    assert "notion.so" not in first.url  # the page URL is not the job URL
    assert (second.company, second.title) == ("Other Co", "Staff Data Engineer")


def test_notion_name_column_is_company_or_title_depending_on_siblings():
    only_name = entry_from_row({"Name": "Acme"}, "notion", "r")
    assert only_name is None  # a bare Name with no url / id / second field is not enough to match on
    with_role = entry_from_row({"Name": "Acme", "Role": "Data Engineer"}, "notion", "r")
    assert (with_role.company, with_role.title) == ("Acme", "Data Engineer")
    with_company = entry_from_row({"Name": "Data Engineer", "Company": "Acme"}, "notion", "r")
    assert (with_company.company, with_company.title) == ("Acme", "Data Engineer")


def test_notion_csv_with_bom_and_blank_rows():
    res = load_notion_snapshot(FIX / "notion.csv")
    assert [e.company for e in res.entries] == ["Notion Co", "Page Inc", "Saved Co"]
    assert res.entries[0].date == "2026-11-02"


def test_notion_malformed_csv_does_not_crash():
    res = load_notion_snapshot(FIX / "notion_malformed.csv")
    assert res.skipped >= 1 and len(res.entries) <= 1


def test_notion_in_memory_helpers():
    res = parse_notion_snapshot("Company,Role\nA,Data Engineer\n", hint=".csv")
    assert len(res.entries) == 1
    assert parse_notion_snapshot('{"results": []}').entries == []


def test_passive_statuses_are_indexed_but_not_handled():
    res = load_notion_snapshot(FIX / "notion.csv")
    saved = next(e for e in res.entries if e.company == "Saved Co")
    assert saved.handled is False
    assert all(e.handled for e in res.entries if e.company != "Saved Co")


# ------------------------------------------------------------------ applied_index


def _entries(n=3, source="registry"):
    return [AppliedEntry(source, f"row {i}", url=f"https://jobs.example.test/{i}", company="Co", title="Senior Data Engineer",
                         status="applied") for i in range(1, n + 1)]


def test_replace_source_is_per_source_and_atomic(tmp_db):
    assert applied_index.replace_source(tmp_db, "registry", _entries(3), "2026-12-01T00:00:00Z") == 3
    assert applied_index.replace_source(tmp_db, "notion", _entries(2, "notion"), "2026-12-01T00:00:00Z") == 2
    assert applied_index.count_entries(tmp_db) == {"registry": 3, "notion": 2}
    applied_index.replace_source(tmp_db, "registry", _entries(1), "2026-12-02T00:00:00Z")  # refresh shrinks it
    assert applied_index.count_entries(tmp_db) == {"registry": 1, "notion": 2}
    assert len(applied_index.load_entries(tmp_db)) == 3


def test_index_never_touches_the_roles_table(tmp_db, make_role, fixed_now):
    store.upsert_role(tmp_db, make_role(), fixed_now)
    applied_index.replace_source(tmp_db, "registry", _entries(2), fixed_now)
    applied_index.replace_source(tmp_db, "registry", [], fixed_now)
    assert tmp_db.execute("SELECT COUNT(*) AS n FROM roles").fetchone()["n"] == 1


def test_passive_rows_are_stored_but_filtered_by_default(tmp_db):
    rows = _entries(1) + [AppliedEntry("registry", "row 9", url="https://jobs.example.test/9", status="saved")]
    applied_index.replace_source(tmp_db, "registry", rows)
    assert len(applied_index.load_entries(tmp_db)) == 1
    assert len(applied_index.load_entries(tmp_db, only_handled=False)) == 2


def test_fingerprint_changes_with_the_file(tmp_path):
    p = tmp_path / "r.json"
    assert applied_index.file_fingerprint(str(p)) is None
    p.write_text("[]")
    a = applied_index.file_fingerprint(str(p))
    p.write_text('[{"url": "https://x.test/1"}]')
    assert a and applied_index.file_fingerprint(str(p)) != a


# ------------------------------------------------------------------ import-registry command


def test_import_registry_command_builds_the_table(tmp_path, capsys):
    db = tmp_path / "t.db"
    code = main(["--db", str(db), "import-registry", "--registry", str(FIX / "registry_applications.json"),
                 "--notion", str(FIX / "notion.csv")])
    out = capsys.readouterr().out
    assert code == 0
    assert "registry : imported 6 entries" in out and "notion   : imported 3 entries" in out
    assert "index    : notion=3, registry=6" in out
    conn = store.open_db(db)
    assert applied_index.count_entries(conn) == {"notion": 3, "registry": 6}
    conn.close()


def test_import_registry_output_never_echoes_row_content(tmp_path, capsys):
    main(["--db", str(tmp_path / "t.db"), "import-registry", "--registry", str(FIX / "registry_list.json")])
    out = capsys.readouterr().out
    assert "ExampleCo" not in out and "greenhouse" not in out and "registry_list" not in out


def test_import_registry_refreshes_rather_than_appends(tmp_path, capsys):
    db = str(tmp_path / "t.db")
    for _ in range(2):
        main(["--db", db, "import-registry", "--registry", str(FIX / "registry_list.json")])
    conn = store.open_db(db)
    assert applied_index.count_entries(conn) == {"registry": 6}
    conn.close()


def test_import_registry_dry_run_writes_nothing(tmp_path, capsys):
    db = tmp_path / "t.db"
    code = main(["--db", str(db), "import-registry", "--registry", str(FIX / "registry_list.json"), "--dry-run"])
    assert code == 0 and "would import 6 entries" in capsys.readouterr().out
    assert not db.exists()


def test_import_registry_failure_leaves_the_index_unchanged(tmp_path, capsys):
    db = str(tmp_path / "t.db")
    main(["--db", db, "import-registry", "--registry", str(FIX / "registry_list.json")])
    code = main(["--db", db, "import-registry", "--registry", str(FIX / "registry_truncated.json"),
                 "--notion", str(FIX / "notion.csv")])
    out = capsys.readouterr().out
    assert code == 2 and "registry : FAILED" in out and "notion   : imported 3" in out
    conn = store.open_db(db)
    assert applied_index.count_entries(conn) == {"registry": 6, "notion": 3}
    conn.close()


def test_import_registry_unusable_rows_do_not_wipe_the_index(tmp_path, capsys):
    db = str(tmp_path / "t.db")
    main(["--db", db, "import-registry", "--registry", str(FIX / "registry_list.json")])
    junk = tmp_path / "junk.json"
    junk.write_text('[{"foo": 1}, {"bar": 2}]')
    assert main(["--db", db, "import-registry", "--registry", str(junk)]) == 2
    conn = store.open_db(db)
    assert applied_index.count_entries(conn) == {"registry": 6}
    conn.close()


def test_import_registry_json_output_and_missing_arguments(tmp_path, capsys):
    db = str(tmp_path / "t.db")
    assert main(["--db", db, "import-registry", "--registry", str(FIX / "registry_list.json"), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["sources"]["registry"]["entries"] == 6 and report["index"] == {"registry": 6}
    assert main(["--db", db, "import-registry"]) == 2  # no flags and nothing configured
    assert "nothing to import" in capsys.readouterr().out


def test_import_registry_uses_configured_paths(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "cand.json"
    cfg.write_text(json.dumps({
        "lane_titles": ["data engineer"],
        "registry_path": str(FIX / "registry_list.json"),
        "notion_snapshot_path": str(FIX / "notion.csv"),
    }))
    monkeypatch.setenv("DIRECT_CANDIDATE_PATH", str(cfg))
    assert main(["--db", str(tmp_path / "t.db"), "import-registry"]) == 0
    out = capsys.readouterr().out
    assert "registry : imported 6" in out and "notion   : imported 3" in out


def test_command_is_registered_in_the_cli():
    from direct import cli

    assert "import-registry" in cli.build_parser()._subparsers._group_actions[0].choices
    assert not cli.COMMAND_IMPORT_ERRORS


# ------------------------------------------------------------------ pathological nesting (regression)


DEEP = "[" * 100000


@pytest.mark.parametrize("hint", [".json", ".jsonl", ""])
def test_deeply_nested_json_is_an_error_not_a_recursion_crash(hint):
    res = parse_text(DEEP, "registry", hint=hint)
    assert res.error and res.entries == []


def test_deeply_nested_file_never_raises_from_load_file(tmp_path):
    p = tmp_path / "deep.json"
    p.write_text(DEEP)
    assert "not valid" in load_registry(p).error
    assert load_notion_snapshot(p).error


def test_deeply_nested_but_parseable_document_never_raises():
    depth = 900  # inside json's own limit, deep enough to stress the row walkers
    text = '{"entries": [' + '{"a":' * depth + "1" + "}" * depth + "]}"
    res = parse_text(text, "registry")
    assert res.entries == [] or res.error is not None or res.rows >= 0


def test_deeply_nested_file_is_a_cli_error_not_a_traceback(tmp_path):
    p = tmp_path / "deep.json"
    p.write_text(DEEP)
    assert main(["--db", str(tmp_path / "t.db"), "import-registry", "--registry", str(p)]) == 2
