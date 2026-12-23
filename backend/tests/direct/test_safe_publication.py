"""Export modes, the allow-list and the publication guard."""

from __future__ import annotations

import json

import pytest

from direct.exporters import coverage, public, shards
from direct.safe import guard

from tests.direct.test_safe_support import (NOW, PRIVATE_SENTINELS, PUBLIC_COMPANY, all_files, leaked,
                                            seed_private_db, set_public_layout)


@pytest.fixture
def seeded(tmp_db):
    seed_private_db(tmp_db)
    return tmp_db


def read(path):
    return json.loads(path.read_text("utf-8"))


# ---- the allow-list ---------------------------------------------------------------------------


def test_public_role_has_exactly_the_allow_listed_fields(seeded):
    rows = public.query_public_roles(seeded)
    role = public.public_role(rows[0], NOW)
    assert tuple(role) == public.PUBLIC_ROLE_FIELDS
    assert set(public.PUBLIC_ROLE_FIELDS) == {"title", "company", "location", "url", "ats", "remote",
                                              "first_seen_bucket"}


def test_public_list_ignores_verdict_and_status_and_skips_only_closed_roles(seeded):
    """Selecting by verdict would itself reveal what the candidate looks for."""
    rows = public.query_public_roles(seeded)
    urls = {r["url"] for r in rows}
    assert len(urls) == 5
    assert "https://jobs.example.test/closed" not in urls
    assert "https://jobs.example.test/skipped" in urls and "https://jobs.example.test/knockout" in urls


def test_the_public_query_never_reads_private_columns(seeded):
    assert set(public._SELECT_COLUMNS) <= {"url", "company", "title", "location", "ats", "first_seen_at"}
    row = public.query_public_roles(seeded)[0]
    assert set(row.keys()) == set(public._SELECT_COLUMNS)


@pytest.mark.parametrize("hours, bucket", [(0.5, "<1d"), (23.9, "<1d"), (24, "1-3d"), (71, "1-3d"), (72, "3-7d"),
                                           (167, "3-7d"), (168, "7-30d"), (719, "7-30d"), (720, ">30d"),
                                           (5000, ">30d")])
def test_age_buckets_use_the_injected_clock(hours, bucket):
    from tests.direct.test_safe_support import ts
    assert public.age_bucket(ts(hours), NOW) == bucket


def test_remote_flag_and_bucket_never_expose_a_timestamp(seeded):
    roles = [public.public_role(r, NOW) for r in public.query_public_roles(seeded)]
    assert any(r["remote"] for r in roles)
    assert all(r["first_seen_bucket"] in public.AGE_BUCKET_LABELS for r in roles)
    assert not any("2026" in json.dumps(r) for r in roles)


def test_shards_are_paginated_and_carry_no_private_field(seeded, tmp_path):
    out = tmp_path / "roles"
    index = public.write_public_shards(seeded, out, per_page=2, now=NOW)
    assert index["pages"] == 3 and index["total"] == 5 and index["mode"] == "public"
    page = read(out / "page-1.json")
    assert set(page) == set(public.PUBLIC_PAGE_FIELDS)
    for p in (1, 2, 3):
        for role in read(out / f"page-{p}.json")["roles"]:
            assert set(role) == set(public.PUBLIC_ROLE_FIELDS)
    assert set(read(out / "index.json")) == set(public.PUBLIC_INDEX_FIELDS)


def test_stale_pages_are_removed(seeded, tmp_path):
    out = tmp_path / "roles"
    public.write_public_shards(seeded, out, per_page=1, now=NOW)
    public.write_public_shards(seeded, out, per_page=100, now=NOW)
    assert sorted(p.name for p in out.glob("page-*.json")) == ["page-1.json"]


def test_validators_reject_any_extra_field():
    good = {"schema_version": 2, "mode": "public", "page": 1, "pages": 1, "per_page": 1, "total": 1,
            "generated_at": "x", "roles": [dict.fromkeys(public.PUBLIC_ROLE_FIELDS, "v")]}
    public.validate_public_shard(good)
    for extra in ("verdict", "score", "reasons", "snippet", "description", "status", "comp_min"):
        bad = json.loads(json.dumps(good))
        bad["roles"][0][extra] = "x"
        with pytest.raises(guard.PublicationError):
            public.validate_public_shard(bad)
    bad = json.loads(json.dumps(good))
    bad["verdict_counts"] = {}
    with pytest.raises(guard.PublicationError):
        public.validate_public_shard(bad)


def test_a_regression_that_adds_a_private_field_is_refused_before_anything_is_written(seeded, tmp_path, monkeypatch):
    original = public.public_role

    def leaky(row, now=None):
        return {**original(row, now), "verdict": "PASS"}

    monkeypatch.setattr(public, "public_role", leaky)
    out = tmp_path / "roles"
    with pytest.raises(guard.PublicationError):
        public.write_public_shards(seeded, out, now=NOW)
    assert not list(out.glob("page-*.json"))


# ---- coverage projection ----------------------------------------------------------------------


def full_coverage(conn):
    return coverage.build_coverage(conn, NOW)


def test_the_full_coverage_document_is_private_and_the_projection_drops_it(seeded):
    doc = full_coverage(seeded)
    assert doc["funnel"] is not None and "by_verdict" in doc["roles"] and "flags" in doc
    proj = public.public_coverage(doc)
    assert "funnel" not in proj and "roles" not in proj and "flags" not in proj
    assert set(proj) <= set(public.COVERAGE_TOP_FIELDS)
    assert all("PASS" not in b and "MAYBE" not in b for b in proj["freshness"]["buckets"])
    assert "pass_count" not in proj["latest_run"] and "new_pass" not in proj["latest_run"]
    assert proj["targets"] and proj["targets"][0]["company"] == PUBLIC_COMPANY


def test_coverage_projection_is_allow_list_based_new_fields_are_dropped(seeded):
    doc = full_coverage(seeded)
    doc["new_private_section"] = {"x": 1}
    doc["targets"][0]["new_private_column"] = "SECRETEVIDENCE-SNIPPET"
    proj = public.public_coverage(doc)
    assert "new_private_section" not in proj and "new_private_column" not in proj["targets"][0]


# ---- the guard --------------------------------------------------------------------------------


def test_public_paths_include_frontend_public_and_the_staging_dir(tmp_path):
    env = {}
    assert guard.is_public_path(guard.REPO_ROOT / "frontend" / "public" / "x.json", env)
    assert guard.is_public_path(guard.REPO_ROOT / ".direct-staging" / "state", env)
    assert not guard.is_public_path(tmp_path / "somewhere" / "x.json", env)
    assert not guard.is_public_path(guard.REPO_ROOT / "frontend" / "src" / "x.json", env)
    assert guard.is_public_path(tmp_path / "stage" / "a", {"DIRECT_STAGING_DIR": str(tmp_path / "stage")})
    assert guard.is_public_path(tmp_path / "extra" / "a", {"DIRECT_PUBLIC_DIRS": str(tmp_path / "extra")})


def test_symlinks_cannot_smuggle_a_public_path(tmp_path, monkeypatch):
    public_dir, _ = set_public_layout(monkeypatch, tmp_path)
    link = tmp_path / "innocent"
    link.symlink_to(public_dir, target_is_directory=True)
    assert guard.is_public_path(link / "direct-coverage.json")


def test_mode_resolution(tmp_path, monkeypatch):
    public_dir, _ = set_public_layout(monkeypatch, tmp_path)
    assert guard.resolve_mode(None, public_dir / "a") == "public"
    assert guard.resolve_mode(None, tmp_path / "private-dir") == "private"
    assert guard.resolve_mode("private", tmp_path / "private-dir") == "private"
    monkeypatch.setenv("DIRECT_EXPORT_MODE", "public")
    assert guard.resolve_mode(None, tmp_path / "private-dir") == "public"
    monkeypatch.setenv("DIRECT_EXPORT_MODE", "bogus")
    with pytest.raises(ValueError):
        guard.resolve_mode(None, tmp_path)


def test_private_mode_into_a_public_path_is_refused(seeded, tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    for target in (public_dir / "direct-roles", staging / "direct-roles"):
        with pytest.raises(guard.PublicationError):
            shards.write_role_shards(seeded, target, mode="private", now=NOW)
        assert not target.exists() or not list(target.glob("*.json"))
    with pytest.raises(guard.PublicationError):
        coverage.write_coverage(full_coverage(seeded), public_dir / "direct-coverage.json", mode="private")
    assert not (public_dir / "direct-coverage.json").exists()
    monkeypatch.setenv("DIRECT_EXPORT_MODE", "private")
    with pytest.raises(guard.PublicationError):
        shards.write_role_shards(seeded, public_dir / "direct-roles", now=NOW)


def test_default_writers_downgrade_to_public_when_the_destination_is_public(seeded, tmp_path, monkeypatch):
    public_dir, _ = set_public_layout(monkeypatch, tmp_path)
    index = shards.write_role_shards(seeded, public_dir / "direct-roles", now=NOW)
    assert index["mode"] == "public"
    coverage.write_coverage(full_coverage(seeded), public_dir / "direct-coverage.json")
    assert "funnel" not in read(public_dir / "direct-coverage.json")


def test_private_destinations_keep_the_historical_private_format(seeded, tmp_path, monkeypatch):
    set_public_layout(monkeypatch, tmp_path)
    out = tmp_path / "elsewhere"
    shards.write_role_shards(seeded, out, now=NOW, verdicts=("PASS",))
    page = read(out / "page-1.json")
    assert {r["verdict"] for r in page["roles"]} == {"PASS"}
    coverage.write_coverage(full_coverage(seeded), tmp_path / "cov.json")
    assert read(tmp_path / "cov.json")["funnel"] is not None


# ---- the leak test (acceptance) ---------------------------------------------------------------


def run_public_export(conn, public_dir, staging):
    doc = full_coverage(conn)
    public.write_public_export(conn, doc, public_dir, now=NOW)
    public.write_public_export(conn, doc, staging, now=NOW)  # an artifact built from the same export


def test_leak_no_private_sentinel_reaches_public_paths_or_the_staging_dir(seeded, tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    run_public_export(seeded, public_dir, staging)
    # the defaults of the existing command path are covered too
    shards.write_role_shards(seeded, public_dir / "direct-roles", now=NOW)
    coverage.write_coverage(full_coverage(seeded), public_dir / "direct-coverage.json")
    files = all_files(public_dir, staging)
    assert files, "the export wrote nothing, so the scan proves nothing"
    assert leaked(files) == []
    assert guard.scan_public_paths() == []


def test_the_leak_scan_is_able_to_fail(seeded, tmp_path, monkeypatch):
    """Control: the private writers DO contain the sentinels, and copying them into a public path is detected."""
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    private_out = tmp_path / "private-out"
    shards.write_role_shards(seeded, private_out, now=NOW, verdicts=("PASS", "MAYBE", "KNOCKOUT", "LOW"))
    coverage.write_coverage(full_coverage(seeded), private_out / "direct-coverage.json")
    found = {s for _, s in leaked(all_files(private_out))}
    assert found, "control failed: the private export should carry sentinel data"
    assert guard.scan_public_paths() == []
    # smuggle the private files in (what a careless copy step would do)
    (public_dir / "direct-roles").mkdir()
    for p in private_out.glob("page-*.json"):
        (public_dir / "direct-roles" / p.name).write_text(p.read_text())
    (public_dir / "direct-coverage.json").write_text((private_out / "direct-coverage.json").read_text())
    codes = {(f.path, f.code) for f in guard.scan_public_paths()}
    assert ("direct-coverage.json", "non_allowlisted_field") in codes
    assert any(p.startswith("direct-roles/page-") for p, _ in codes)
    assert leaked(all_files(public_dir))


def test_scan_flags_explicit_private_terms_and_stray_staging_files(tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    (staging / "notes.txt").write_text("hello SECRETSKILL123")
    (staging / "direct.db").write_bytes(b"SQLite format 3\x00")
    codes = {(f.path, f.code) for f in guard.scan_public_paths(terms=["SECRETSKILL123"], real_profile=True)}
    assert ("notes.txt", "unexpected_staging_file") in codes and ("notes.txt", "private_term") in codes
    assert ("direct.db", "plain_state_in_staging") in codes
    plain_ok = {(f.path, f.code) for f in guard.scan_public_paths(real_profile=False)}
    assert ("direct.db", "plain_state_in_staging") not in plain_ok


def test_a_plain_state_next_to_a_passphrase_is_flagged_for_any_profile(tmp_path, monkeypatch):
    public_dir, staging = set_public_layout(monkeypatch, tmp_path)
    (staging / "direct.db").write_bytes(b"SQLite format 3\x00")
    layout_env = {"DIRECT_STAGING_DIR": str(staging), "DIRECT_PUBLIC_DIRS": str(public_dir)}
    strong = {**layout_env, "DIRECT_STATE_PASSPHRASE": "SECRETVALUE123-a-long-test-passphrase"}

    def found(real_profile, env):
        return {(f.path, f.code) for f in guard.scan_public_paths(env={**layout_env, **env}, real_profile=real_profile)}

    assert ("direct.db", "plain_state_with_passphrase") in found(False, strong)          # placeholder profile
    both = found(True, strong)                                                           # real profile: both findings stay
    assert ("direct.db", "plain_state_with_passphrase") in both and ("direct.db", "plain_state_in_staging") in both
    assert not [c for _, c in found(False, {}) if c == "plain_state_with_passphrase"]    # no passphrase: no finding
    assert not [c for _, c in found(False, {"DIRECT_STATE_PASSPHRASE": "   "}) if c == "plain_state_with_passphrase"]
    # a passphrase too short to be used is not a passphrase: the placeholder state is plain by design
    assert not [c for _, c in found(False, {"DIRECT_STATE_PASSPHRASE": "short"}) if c == "plain_state_with_passphrase"]
    (staging / "direct.db").unlink()
    (staging / "direct.db.enc").write_bytes(b"Salted__" + b"x" * 40)
    assert found(False, strong) == found(True, strong) == set()                          # ciphertext next to a passphrase is fine
    assert "SECRETVALUE123" not in repr(guard.scan_public_paths(env=strong, real_profile=True))


def test_scan_messages_never_contain_file_content(seeded, tmp_path, monkeypatch):
    public_dir, _ = set_public_layout(monkeypatch, tmp_path)
    (public_dir / "direct-coverage.json").write_text(json.dumps({"flags": "SECRETEVIDENCE-SNIPPET"}))
    findings = guard.scan_public_paths()
    assert findings and not any(s in repr(findings) for s in PRIVATE_SENTINELS)


def test_the_export_coverage_command_writes_public_metadata_into_a_public_directory(seeded, db_path, tmp_path,
                                                                                    monkeypatch, capsys):
    from direct import cli

    public_dir, _ = set_public_layout(monkeypatch, tmp_path)
    monkeypatch.setenv("DIRECT_DB_PATH", db_path)
    assert cli.main(["export-coverage", "--out-dir", str(public_dir), "--no-targets"]) == 0
    files = all_files(public_dir)
    assert {f.name for f in files} >= {"direct-coverage.json", "index.json", "page-1.json"}
    assert leaked(files) == []
    assert guard.scan_public_paths() == []
