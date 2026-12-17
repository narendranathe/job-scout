"""Stream 06: the dedupe stage (order 5): hide never delete, name the matching record,
no false merges, self-healing (offline)."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from direct import store
from direct.dedupe import index as applied_index
from direct.dedupe.loaders import AppliedEntry
from direct.evalkit import simulate as S
from direct.models import NormalizedRole
from direct.stages.base import Stage, discover_stages
from direct.stages.dedupe import DedupeStage
from direct.testing import make_candidate

FIX = Path(__file__).parent / "fixtures" / "dedupe"


class _Verdict(Stage):
    """Gives every role a verdict (reasons are only persisted with one)."""

    name, order = "test_verdict", 50

    def apply(self, ctx, roles):
        for pr in roles:
            if pr.verdict == "UNSCORED":
                pr.set_verdict("LOW", 0.1)
        return roles


def role(slug, title="Senior Data Engineer", location="Remote", company="Acme Pay", url=None, **kw):
    return NormalizedRole(url=url or f"https://jobs.example.test/{slug}", company=company, title=title, location=location,
                          ats=S.ATS, description="Build data pipelines.", **kw)


@pytest.fixture
def env(tmp_db, fake_client, tmp_path):
    class Env:
        conn, client, cand = tmp_db, fake_client, make_candidate()
        day = 0

        def sweep(self, roles, day=None, cand=None, stages=None, **kw):
            when = S.at(self.day if day is None else day)
            return S.sweep(self.conn, roles, when, cand or self.cand, self.client,
                           stages or [DedupeStage(), _Verdict()], **kw)

        def row(self, r):
            return store.get_role(self.conn, r.url if hasattr(r, "url") else r)

    return Env()


def dup_reason(row):
    return next((r for r in row["reasons"] if r["stage"] == "dedupe"), None)


# ------------------------------------------------------------------ registry / Notion matches


def test_registry_url_match_hides_but_never_deletes(env):
    applied_index.replace_source(env.conn, "registry", [AppliedEntry(
        "registry", "row 7", url="https://boards.greenhouse.io/acmepay/jobs/1234567", company="Acme Pay",
        title="Senior Data Engineer", status="applied")])
    r = role("x", url="https://boards.greenhouse.io/acmepay/jobs/1234567?gh_src=abc&utm_source=n")
    res = env.sweep([r])
    row = env.row(r)
    assert row is not None  # never deleted
    assert row["status"] == "skipped"
    assert row["verdict"] == "LOW"  # dedupe left the verdict alone; later stages still ran
    assert row["first_seen_at"] == "2026-12-01T12:00:00Z"
    reason = dup_reason(row)
    assert reason["rule"] == "DUP_APPLIED" and reason["match_kind"] == "url"
    assert reason["matched"]["source"] == "registry" and reason["matched"]["ref"] == "row 7"
    assert reason["matched"]["url"].endswith("/jobs/1234567")
    assert reason["private"] is True  # application history: exporters must drop it
    assert res.cut_counts["dedupe.DUP_APPLIED"] == 1


def test_id_match_across_hosts(env):
    applied_index.replace_source(env.conn, "notion", [AppliedEntry(
        "notion", "row 2", url="https://boards.greenhouse.io/acmepay/jobs/777", company="Acme Pay", title="Senior Data Engineer")])
    r = role("c", url="https://careers.acmepay.example.test/open?gh_jid=777")
    env.sweep([r])
    reason = dup_reason(env.row(r))
    assert env.row(r)["status"] == "skipped" and reason["match_kind"] == "id" and reason["matched"]["source"] == "notion"


def test_workday_requisition_survives_a_tenant_host_move(env):
    applied_index.replace_source(env.conn, "registry", [AppliedEntry(
        "registry", "row 1", url="https://acme.wd1.myworkdayjobs.com/en-US/jobs/job/Austin/Senior-Data-Engineer_R-100001-1")])
    r = role("w", url="https://acme.wd504.myworkdayjobs.com/jobs/job/Austin-TX/Sr-Data-Eng_R-100001")
    env.sweep([r])
    assert env.row(r)["status"] == "skipped" and dup_reason(env.row(r))["match_kind"] == "id"


def test_registry_row_with_only_a_job_id_and_company_matches_by_id(env):
    applied_index.replace_source(env.conn, "registry", [AppliedEntry(
        "registry", "row 5", company="No Url Co", title="Totally Different Words", external_id="REQ-9000005")])
    hit = role("h", company="No Url Co", title="Staff Data Engineer, Platform",
               url="https://nourl.wd1.myworkdayjobs.com/jobs/job/Remote/Staff-Data-Engineer_REQ-9000005")
    other_employer = role("o", company="Someone Else", title="Staff Data Engineer, Platform",
                          url="https://someone.wd1.myworkdayjobs.com/jobs/job/Remote/Staff-Data-Engineer_REQ-9000005")
    env.sweep([hit, other_employer])
    assert env.row(hit)["status"] == "skipped" and dup_reason(env.row(hit))["match_kind"] == "id"
    assert env.row(other_employer)["status"] == "new"  # same id string, different employer


def test_registry_row_with_a_bare_number_matches_a_greenhouse_id_without_a_company(env):
    applied_index.replace_source(env.conn, "registry", [
        AppliedEntry("registry", "row 1", external_id="5550001"),  # long numeric id: platform-wide unique
        AppliedEntry("registry", "row 2", external_id="R-5550002"),  # req ids are per tenant: needs a company
    ])
    gh = role("g", url="https://boards.greenhouse.io/acmepay/jobs/5550001")
    wd = role("w", title="Senior Analytics Engineer", url="https://acme.wd1.myworkdayjobs.com/jobs/job/x/Role_R-5550002")
    env.sweep([gh, wd])
    assert env.row(gh)["status"] == "skipped" and env.row(wd)["status"] == "new"


def test_notion_row_without_url_matches_fuzzily_and_says_so(env):
    applied_index.replace_source(env.conn, "notion", [AppliedEntry(
        "notion", "row 3", company="Acme Pay, Inc.", title="Sr. Data Engineer")])
    r = role("f", location="Austin, TX")
    env.sweep([r])
    reason = dup_reason(env.row(r))
    assert reason["rule"] == "DUP_APPLIED" and reason["match_kind"] == "fuzzy_no_location"


def test_registry_entry_for_another_team_does_not_hide_the_role(env):
    applied_index.replace_source(env.conn, "registry", [AppliedEntry(
        "registry", "row 1", company="Acme Pay", title="Senior Data Engineer, Risk")])
    r = role("p", title="Senior Data Engineer, Payments")
    env.sweep([r])
    assert env.row(r)["status"] == "new" and dup_reason(env.row(r)) is None


def test_bookmarked_rows_do_not_hide_anything(env):
    applied_index.replace_source(env.conn, "notion", [AppliedEntry(
        "notion", "row 1", url="https://jobs.example.test/s", company="Acme Pay", title="Senior Data Engineer", status="Saved")])
    r = role("s")
    env.sweep([r])
    assert env.row(r)["status"] == "new"


def test_a_role_this_system_already_applied_to_is_left_alone(env):
    r = role("a")
    env.sweep([r], day=0)
    store.set_status(env.conn, r.url, "applied")
    applied_index.replace_source(env.conn, "registry", [AppliedEntry("registry", "row 1", url=r.url)])
    res = env.sweep([r], day=1)
    assert env.row(r)["status"] == "applied" and not res.cut_counts.get("dedupe.DUP_APPLIED")


# ------------------------------------------------------------------ in-DB duplicates


def test_second_url_of_the_same_posting_is_hidden_and_names_the_earlier_one(env):
    a = role("a", url="https://boards.greenhouse.io/acmepay/jobs/55")
    env.sweep([a], day=0)
    b = role("b", title="Sr. Data Engineer - Remote", url="https://careers.acmepay.example.test/o?gh_jid=55&utm_source=x")
    res = env.sweep([a, b], day=1)
    assert env.row(a)["status"] == "new" and dup_reason(env.row(a)) is None
    rb = env.row(b)
    assert rb["status"] == "skipped" and rb["verdict"] == "LOW"
    reason = dup_reason(rb)
    assert reason["rule"] == "DUP_SOURCE" and reason["matched"]["source"] == "db" and reason["matched"]["url"] == a.url
    assert "private" not in reason
    assert res.cut_counts["dedupe.DUP_SOURCE"] == 1
    assert env.conn.execute("SELECT COUNT(*) AS n FROM roles").fetchone()["n"] == 2  # nothing deleted


def test_same_sweep_pair_hides_exactly_one(env):
    a, b = role("a", url="https://jobs.example.test/zz-1?ref=a"), role("b", url="https://jobs.example.test/zz-1?ref=b")
    env.sweep([a, b])
    assert sorted(env.row(x)["status"] for x in (a, b)) == ["new", "skipped"]


def test_ids_survive_a_company_hosted_page_with_a_different_company_string(env):
    a = role("a", company="Acme Pay", url="https://boards.greenhouse.io/acmepay/jobs/99")
    b = role("b", company="Acme Pay Inc", url="https://acmepay.example.test/careers?gh_jid=99")
    env.sweep([a], day=0)
    env.sweep([a, b], day=1)
    assert env.row(b)["status"] == "skipped"


def test_external_id_scoped_by_company(env):
    a = role("a", company="One Co", external_id="77")
    b = role("b", company="Two Co", external_id="77")
    c = role("c", company="One Co", title="Senior Data Engineer", external_id="77", location="Seattle, WA")
    env.sweep([a, b], day=0)
    env.sweep([a, b, c], day=1)
    assert env.row(b)["status"] == "new"  # same id, different employer: never a duplicate
    assert env.row(c)["status"] == "skipped"  # same employer and external id


@pytest.mark.parametrize("t1,l1,t2,l2", [
    ("Senior Data Engineer, Payments", "Remote", "Senior Data Engineer, Risk", "Remote"),
    ("Senior Data Engineer", "Austin, TX", "Senior Data Engineer", "Seattle, WA"),
    ("Senior Data Engineer", "Remote", "Senior Data Engineer", "New York, NY"),
    ("Senior Data Engineer", "Remote", "Staff Data Engineer", "Remote"),
    ("Data Engineer II", "Remote", "Data Engineer III", "Remote"),
    ("Senior Data Engineer", "Remote", "Senior Analytics Engineer", "Remote"),
    ("Senior Data Engineer", "Remote", "Senior Data Engineer, Platform", "Remote"),
])
def test_near_identical_roles_at_one_employer_are_not_merged(env, t1, l1, t2, l2):
    a = role("a", title=t1, location=l1)
    b = role("b", title=t2, location=l2)
    env.sweep([a], day=0)
    res = env.sweep([a, b], day=1)
    assert env.row(a)["status"] == env.row(b)["status"] == "new"
    assert not res.cut_counts.get("dedupe.DUP_SOURCE")


def test_two_distinct_requisitions_with_the_same_text_stay_separate(env):
    a = role("a", url="https://boards.greenhouse.io/acmepay/jobs/3000001")
    b = role("b", url="https://boards.greenhouse.io/acmepay/jobs/3000002")
    env.sweep([a], day=0)
    env.sweep([a, b], day=1)
    assert env.row(b)["status"] == "new"


def test_aggregator_copy_merges_by_company_title_and_city(env):
    a = role("a", company="Fuzzy Systems, Inc.", location="Austin, TX")
    b = role("b", company="Fuzzy Systems", title="Sr. Data Engineer", location="Austin, Texas, United States",
             url="https://aggregator.example.test/view/1")
    env.sweep([a], day=0)
    env.sweep([a, b], day=1)
    assert env.row(b)["status"] == "skipped" and dup_reason(env.row(b))["match_kind"] == "fuzzy"


def test_handled_roles_hide_newer_copies_regardless_of_age(env):
    old = role("old", url="https://boards.greenhouse.io/acmepay/jobs/11")
    env.sweep([old], day=0)
    store.set_status(env.conn, old.url, "applied")
    newer = role("new", url="https://acmepay.example.test/c?gh_jid=11")
    env.sweep([old, newer], day=1)
    reason = dup_reason(env.row(newer))
    assert env.row(newer)["status"] == "skipped" and reason["rule"] == "DUP_APPLIED" and reason["matched"]["status"] == "applied"


def test_applying_through_a_hidden_copy_hides_the_earlier_one_too(env):
    early = role("early", url="https://acmepay.example.test/c?gh_jid=12")
    env.sweep([early], day=0)
    other = role("other", url="https://boards.greenhouse.io/acmepay/jobs/12")
    env.sweep([early, other], day=1)
    assert env.row(early)["status"] == "new" and env.row(other)["status"] == "skipped"
    store.set_status(env.conn, other.url, "applied")  # the person applied via the other URL
    env.sweep([early, other], day=2)
    reason = dup_reason(env.row(early))
    assert env.row(early)["status"] == "skipped" and reason["rule"] == "DUP_APPLIED"


def test_human_skipped_roles_count_as_handled_but_dedupe_hidden_ones_do_not(env):
    a = role("a", url="https://boards.greenhouse.io/acmepay/jobs/31")
    b = role("b", url="https://acmepay.example.test/c?gh_jid=31")
    c = role("c", url="https://other.example.test/c?gh_jid=31")
    env.sweep([a], day=0)
    env.sweep([a, b], day=1)  # b hidden by dedupe
    assert env.row(b)["status"] == "skipped"
    env.sweep([a, b, c], day=2)
    assert dup_reason(env.row(c))["matched"]["url"] == a.url  # canonical is a, not the dedupe-hidden b
    store.set_status(env.conn, a.url, "skipped")  # the person skipped a on purpose (no dedupe reason on a)
    env.sweep([a, b, c], day=3)
    assert dup_reason(env.row(c))["rule"] == "DUP_APPLIED"


def test_a_closed_original_does_not_hide_a_new_role(env):
    a = role("a", title="Senior Analytics Engineer", location="Austin, TX")
    other = role("o", company="Acme Pay")
    for d in (0, 1, 2):
        env.sweep([other] if d else [a, other], day=d)
    assert env.row(a)["closed_at"] is not None
    b = role("b", title="Sr. Analytics Engineer", location="Austin, TX")
    env.sweep([other, b], day=3)
    assert env.row(b)["status"] == "new"


# ------------------------------------------------------------------ self-healing


def test_hidden_role_resurfaces_when_the_registry_row_disappears(env):
    applied_index.replace_source(env.conn, "registry", [AppliedEntry("registry", "row 1", url="https://jobs.example.test/r")])
    r = role("r")
    env.sweep([r], day=0)
    assert env.row(r)["status"] == "skipped"
    applied_index.replace_source(env.conn, "registry", [])
    res = env.sweep([r], day=1)
    assert env.row(r)["status"] == "new" and res.cut_counts["dedupe.restored"] == 1
    assert dup_reason(env.row(r)) is None


def test_a_human_skip_is_never_undone(env):
    r = role("h")
    env.sweep([r], day=0)
    store.set_status(env.conn, r.url, "skipped")
    env.sweep([r], day=1)
    assert env.row(r)["status"] == "skipped"


def test_first_seen_never_changes_when_hidden_or_restored(env):
    applied_index.replace_source(env.conn, "registry", [AppliedEntry("registry", "row 1", url="https://jobs.example.test/r")])
    r = role("r")
    env.sweep([r], day=0)
    applied_index.replace_source(env.conn, "registry", [])
    env.sweep([r], day=5)
    assert env.row(r)["first_seen_at"] == "2026-12-01T12:00:00Z"


def test_empty_sweep_and_missing_index_table_are_fine(env):
    assert env.sweep([role("a")]).errors == []
    from direct.stages.base import StageContext

    ctx = StageContext(conn=env.conn, candidate=env.cand, client=env.client, now=S.at(0))
    assert DedupeStage().apply(ctx, []) == []


# ------------------------------------------------------------------ configured files


def _cfg(tmp_path, registry=None, notion=None):
    return make_candidate(registry_path=str(registry) if registry else None,
                          notion_snapshot_path=str(notion) if notion else None)


def test_configured_registry_is_imported_once_and_reimported_on_change(env, tmp_path, monkeypatch):
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps([{"url": "https://jobs.example.test/r1", "company": "Other Employer", "title": "Staff Platform Engineer"}]))
    cand = _cfg(tmp_path, registry=reg)
    r1, r2 = role("r1"), role("r2", title="Senior Analytics Engineer")
    import direct.stages.dedupe as D

    calls = []
    real = D.load_file
    monkeypatch.setattr(D, "load_file", lambda p, s: calls.append(s) or real(p, s))
    env.sweep([r1, r2], cand=cand)
    assert env.row(r1)["status"] == "skipped" and env.row(r2)["status"] == "new"
    env.sweep([r1, r2], cand=cand, day=1)
    assert calls == ["registry"]  # unchanged file: not parsed again
    reg.write_text(json.dumps([{"url": "https://jobs.example.test/r2", "company": "Other Employer", "title": "Staff Platform Engineer"}]))
    env.sweep([r1, r2], cand=cand, day=2)
    assert calls == ["registry", "registry"]
    assert env.row(r2)["status"] == "skipped"


def test_unreadable_configured_file_is_a_visible_degradation_not_an_error(env, tmp_path):
    res = env.sweep([role("a")], cand=_cfg(tmp_path, registry=tmp_path / "missing.json"))
    assert res.errors == []
    assert any(d.startswith("dedupe:") and "not readable" in d for d in res.coverage["flags"]["degraded"])


def test_unparseable_configured_file_degrades_and_keeps_the_old_index(env, tmp_path):
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps([{"url": "https://jobs.example.test/r1"}]))
    cand = _cfg(tmp_path, registry=reg)
    env.sweep([role("r1")], cand=cand, day=0)
    reg.write_text("{ truncated")
    res = env.sweep([role("r1")], cand=cand, day=1)
    assert any("could not be parsed" in d for d in res.coverage["flags"]["degraded"])
    assert applied_index.count_entries(env.conn) == {"registry": 1}
    assert "registry.json" not in json.dumps(res.coverage["flags"])  # no path in the coverage


def test_degradation_text_never_contains_the_path_or_contents(env, tmp_path):
    secret = tmp_path / "very-private.json"
    res = env.sweep([role("a")], cand=_cfg(tmp_path, registry=secret))
    assert "very-private" not in json.dumps(res.coverage)


# ------------------------------------------------------------------ wiring


def test_stage_is_registered_with_the_reserved_order():
    stage = next(s for s in discover_stages() if s.name == "dedupe")
    assert stage.order == 5 and isinstance(stage, DedupeStage)


def test_stage_never_returns_a_different_role_set(env):
    r = [role("a"), role("b", url="https://jobs.example.test/a?ref=x")]
    res = env.sweep(r)
    assert res.errors == [] and len(res.roles) == 2


def test_verdict_is_untouched_by_dedupe_alone(env):
    from direct.stages.base import StageContext
    from direct.models import PipelineRole

    applied_index.replace_source(env.conn, "registry", [AppliedEntry("registry", "row 1", url="https://jobs.example.test/r")])
    r = role("r")
    store.upsert_role(env.conn, r, S.at(0))
    pr = PipelineRole(r, is_new=True)
    ctx = StageContext(conn=env.conn, candidate=env.cand, client=env.client, now=S.at(0))
    out = DedupeStage().apply(ctx, [pr])
    assert out[0].verdict == "UNSCORED" and out[0].score is None and out[0].status == "skipped"
    assert out[0].reasons[0]["rule"] == "DUP_APPLIED"


def test_deeply_nested_configured_file_degrades_instead_of_crashing(env, tmp_path):
    reg = tmp_path / "registry.json"
    reg.write_text("[" * 100000)
    res = env.sweep([role("a")], cand=_cfg(tmp_path, registry=reg))
    assert res.errors == []
    assert any(d.startswith("dedupe:") and "could not be parsed" in d for d in res.coverage["flags"]["degraded"])
