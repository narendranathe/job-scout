"""07-A1: paginated role shards (pagination, ordering, size guard, privacy)."""

import json

import pytest

from direct.exporters import shards

from tests.direct.test_dashboard_support import NOW, add_role


def seed_many(conn, n, verdict="PASS"):
    for i in range(n):
        # strictly increasing first_seen_at: i=0 is the oldest
        add_role(conn, f"https://x.test/r{i:04d}", first_seen_hours_ago=1000 - i * 0.5, verdict=verdict,
                 score=0.7, title=f"Senior Data Engineer {i}")


def read(path):
    return json.loads(path.read_text("utf-8"))


def test_pagination_100_per_page_newest_first(tmp_db, tmp_path):
    seed_many(tmp_db, 250)
    add_role(tmp_db, "https://x.test/low", verdict="LOW", first_seen_hours_ago=0.1)
    add_role(tmp_db, "https://x.test/ko", verdict="KNOCKOUT", first_seen_hours_ago=0.1)
    add_role(tmp_db, "https://x.test/un", first_seen_hours_ago=0.1)
    add_role(tmp_db, "https://x.test/closed", verdict="PASS", first_seen_hours_ago=0.1, closed=True)
    out = tmp_path / "direct-roles"
    index = shards.write_role_shards(tmp_db, out, now=NOW)
    assert index["pages"] == 3 and index["total"] == 250 and index["per_page"] == 100
    p1, p2, p3 = (read(out / f"page-{n}.json") for n in (1, 2, 3))
    assert [len(p["roles"]) for p in (p1, p2, p3)] == [100, 100, 50]
    assert p1["page"] == 1 and p3["pages"] == 3 and p2["total"] == 250
    seen = [r["first_seen_at"] for p in (p1, p2, p3) for r in p["roles"]]
    assert seen == sorted(seen, reverse=True)
    assert p1["roles"][0]["url"] == "https://x.test/r0249"
    urls = [r["url"] for p in (p1, p2, p3) for r in p["roles"]]
    assert len(set(urls)) == 250
    assert {r["verdict"] for p in (p1, p2, p3) for r in p["roles"]} == {"PASS"}


def test_pass_and_maybe_only_by_default(tmp_db, tmp_path):
    for v in ("PASS", "MAYBE", "LOW", "KNOCKOUT", "UNSCORED"):
        add_role(tmp_db, f"https://x.test/{v}", verdict=v)
    index = shards.write_role_shards(tmp_db, tmp_path / "o", now=NOW)
    page = read(tmp_path / "o" / "page-1.json")
    assert {r["verdict"] for r in page["roles"]} == {"PASS", "MAYBE"}
    assert index["by_verdict"] == {"PASS": 1, "MAYBE": 1}


def test_stale_pages_are_removed_and_nothing_else(tmp_db, tmp_path):
    out = tmp_path / "o"
    seed_many(tmp_db, 30)
    shards.write_role_shards(tmp_db, out, per_page=10, now=NOW)
    assert sorted(p.name for p in out.glob("page-*.json")) == ["page-1.json", "page-2.json", "page-3.json"]
    (out / "notes.txt").write_text("keep me")
    shards.write_role_shards(tmp_db, out, per_page=20, now=NOW)
    assert sorted(p.name for p in out.glob("page-*.json")) == ["page-1.json", "page-2.json"]
    assert (out / "notes.txt").exists() and not list(out.glob("*.tmp"))


def test_empty_db_writes_an_index_with_zero_pages(tmp_db, tmp_path):
    index = shards.write_role_shards(tmp_db, tmp_path / "o", now=NOW)
    assert index["pages"] == 0 and index["total"] == 0
    assert not list((tmp_path / "o").glob("page-*.json"))
    assert read(tmp_path / "o" / "index.json")["schema_version"] == shards.SHARD_SCHEMA_VERSION


def test_page_size_guard_sheds_snippets_then_reasons(tmp_db, tmp_path):
    reasons = [{"stage": "knockouts_title", "rule": "R%d" % i, "evidence": "e" * 200} for i in range(6)]
    for i in range(20):
        add_role(tmp_db, f"https://x.test/{i}", verdict="PASS", reasons=reasons)
    out = tmp_path / "o"
    shards.write_role_shards(tmp_db, out, now=NOW, max_page_bytes=12000)
    page = read(out / "page-1.json")
    assert (out / "page-1.json").stat().st_size <= 12000
    assert all("snippet" not in x for r in page["roles"] for x in r["reasons"])
    assert page["roles"][0]["reasons"], "codes survive when only snippets had to go"
    with pytest.raises(ValueError):
        shards.write_role_shards(tmp_db, out, now=NOW, max_page_bytes=500)


def test_default_pages_stay_well_under_the_size_limit(tmp_db, tmp_path):
    reasons = [{"stage": "semantic", "rule": "SEM_PASS", "detail": "d" * 500, "evidence": "e" * 500}] * 6
    for i in range(100):
        add_role(tmp_db, f"https://x.test/{i}", verdict="PASS", reasons=reasons, title="T" * 500)
    shards.write_role_shards(tmp_db, tmp_path / "o", now=NOW)
    assert (tmp_path / "o" / "page-1.json").stat().st_size < shards.MAX_PAGE_BYTES


def test_reasons_are_codes_plus_short_snippets_only():
    out = shards.public_reasons([
        {"stage": "knockouts_desc", "rule": "KO_HARD_GAP_REQUIRED", "detail": "candidate lacks fake-gap-skill",
         "evidence": "requires fake-gap-skill   expertise " + "z" * 200, "skill": "fake-gap-skill"},
        {"stage": "rerank", "rule": "RERANK_FIT", "detail": "fit=0.9", "evidence": "profile-derived text",
         "private": True, "strengths": ["x"]},
        {"stage": "semantic", "rule": "SEM_PASS", "detail": "semantic score 0.7", "score": 0.7},
        "junk", {"stage": 3, "rule": None},
    ])
    assert [r["rule"] for r in out] == ["KO_HARD_GAP_REQUIRED", "SEM_PASS"]   # private reasons are dropped
    assert out[0]["snippet"].endswith("...") and len(out[0]["snippet"]) <= shards.SNIPPET_CHARS
    for r in out:
        assert set(r) <= {"stage", "rule", "snippet"}
    assert "detail" not in json.dumps(out) and "profile-derived" not in json.dumps(out)


def test_privacy_terms_drop_matching_snippets():
    reasons = [{"stage": "knockouts_desc", "rule": "KO_X", "evidence": "we need Example-Gap-Skill daily"},
               {"stage": "knockouts_desc", "rule": "KO_Y", "evidence": "we need something else"}]
    out = shards.public_reasons(reasons, privacy_terms=["example-gap-skill"])
    assert "snippet" not in out[0] and out[1]["snippet"] == "we need something else"


def test_public_role_exposes_no_candidate_or_internal_columns(tmp_db):
    add_role(tmp_db, "https://x.test/1", verdict="PASS", score=0.71234, reasons=[{"stage": "s", "rule": "r"}])
    tmp_db.execute("UPDATE roles SET claimed_by = 'some-agent', embedding = x'00', description = 'full text' "
                   "WHERE url = 'https://x.test/1'")
    rows, total = shards.query_roles(tmp_db)
    role = shards.public_role(rows[0])
    assert total == 1 and role["score"] == 0.712
    assert set(role) == set(shards.PUBLIC_COLUMNS)
    text = json.dumps(role)
    assert "some-agent" not in text and "full text" not in text


def test_privacy_terms_loader_is_tolerant(monkeypatch):
    import direct.config as config

    def boom(*a, **k):
        raise RuntimeError("no profile")

    monkeypatch.setattr(config, "load_candidate", boom)
    assert shards.privacy_terms_from_candidate() == []


DEDUPE_REASONS = [
    {"stage": "dedupe", "rule": "DUP_APPLIED", "detail": "already handled", "private": True},
    {"stage": "dedupe", "rule": "DUP_SOURCE", "detail": "same posting elsewhere"},
    {"stage": "semantic", "rule": "SEM_PASS", "detail": "ok"},
]


def test_dedupe_and_private_reasons_are_never_public():
    out = shards.public_reasons(DEDUPE_REASONS)
    assert out == [{"stage": "semantic", "rule": "SEM_PASS"}]
    assert "DUP_" not in json.dumps(out)


def test_skipped_duplicates_are_not_exported_to_shards_or_queries(tmp_db, tmp_path):
    add_role(tmp_db, "https://x.test/keep", verdict="PASS", score=0.8, reasons=DEDUPE_REASONS[2:])
    add_role(tmp_db, "https://x.test/applied", verdict="PASS", score=0.8, reasons=DEDUPE_REASONS, status="skipped")
    add_role(tmp_db, "https://x.test/dupsrc", verdict="MAYBE", score=0.5, reasons=DEDUPE_REASONS, status="skipped")
    index = shards.write_role_shards(tmp_db, tmp_path / "out", now=NOW)
    page = read(tmp_path / "out" / "page-1.json")
    assert index["total"] == 1 and [r["url"] for r in page["roles"]] == ["https://x.test/keep"]
    assert "DUP_" not in (tmp_path / "out" / "page-1.json").read_text("utf-8")
    rows, total = shards.query_roles(tmp_db)
    assert total == 1 and rows[0]["url"] == "https://x.test/keep"
