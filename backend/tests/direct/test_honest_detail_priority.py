"""PRD #158 slice 2: under the cap, lane-title roles are fetched first (then tier, then age)."""

from direct.models import NormalizedRole, PipelineRole, Target
from direct.stages.detail_fetch import DetailFetchStage, fetch_priority
from direct.testing import make_candidate

from .test_ats_detail_fetch import DETAIL, HOST, detail_calls, fx, jr, stage_ctx

NOW_TS = "2026-12-16T12:00:00Z"


def wd_role(n, title, company="Acme", posted_at=None, is_new=True, first_seen=None):
    role = NormalizedRole(
        url=f"https://{HOST}/en-US/ext/job/Remote/{title.replace(' ', '-')}-{n}_R{n:04d}", company=company,
        title=title, location="Remote", ats="workday", posted_at=posted_at,
        extra={"wd_host": HOST, "wd_slug": "acme", "wd_board": "ext", "wd_path": f"/job/Remote/Role-{n}_R{n:04d}",
               "wd_instance": "wd5"},
    )
    prior = None if is_new else {"first_seen_at": first_seen or "2026-12-01T00:00:00Z", "content_hash": "x"}
    return PipelineRole(role, is_new=is_new, prior=prior)


def run(conn, client, roles, cap, targets=(), candidate=None):
    ctx = stage_ctx(conn, client, candidate or make_candidate(), detail_fetch_cap=cap)
    ctx.targets = list(targets)
    DetailFetchStage().apply(ctx, roles)
    return ctx


def fetched_urls(client):
    return [c.path for c in detail_calls(client)]


def test_lane_title_roles_are_fetched_before_non_lane_roles(tmp_db, fake_client):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    other = [wd_role(i, "Warehouse Associate") for i in range(1, 4)]
    lane = [wd_role(10 + i, "Senior Data Engineer") for i in range(2)]
    # non-lane roles listed first on purpose: input order must not decide
    ctx = run(tmp_db, fake_client, other + lane, cap=2)
    assert len(detail_calls(fake_client)) == 2
    assert all(p.description for p in lane) and not any(p.description for p in other)
    assert ctx.cut_counts["detail_fetch.skipped_cap"] == 3
    assert ctx.cut_counts["detail_fetch.skipped_cap_lane"] == 0
    assert ctx.run_flags["detail_fetch.skipped_cap_lane"] == 0


def test_lane_roles_left_unfetched_are_reported(tmp_db, fake_client):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    lane = [wd_role(i, "Data Engineer") for i in range(1, 5)]
    other = [wd_role(20, "Warehouse Associate")]
    ctx = run(tmp_db, fake_client, other + lane, cap=2)
    assert ctx.cut_counts["detail_fetch.skipped_cap"] == 3
    assert ctx.cut_counts["detail_fetch.skipped_cap_lane"] == 2
    assert ctx.run_flags["detail_fetch.skipped_cap_lane"] == 2
    assert any("2 lane-title role(s) left unfetched" in d for d in ctx.degraded)


def test_company_tier_orders_within_the_lane_group_and_unknown_tier_is_last(tmp_db, fake_client):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    targets = [Target("TierOneCo", "workday", tier=1), Target("TierZeroCo", "workday", tier=0)]
    roles = [wd_role(1, "Data Engineer", company="UnlistedCo"), wd_role(2, "Data Engineer", company="TierOneCo"),
             wd_role(3, "Data Engineer", company="TierZeroCo")]
    run(tmp_db, fake_client, roles, cap=2, targets=targets)
    assert [p.company for p in roles if p.description] == ["TierOneCo", "TierZeroCo"]
    assert not roles[0].description


def test_age_breaks_ties_newest_first_and_is_deterministic(tmp_db, fake_client):
    older = wd_role(1, "Data Engineer", posted_at="2026-12-10T00:00:00Z")
    newer = wd_role(2, "Data Engineer", posted_at="2026-12-15T00:00:00Z")
    just_seen = wd_role(3, "Data Engineer")  # new, no employer date: first seen "now" (the injected clock)
    known_old = wd_role(4, "Data Engineer", is_new=False, first_seen="2026-12-01T00:00:00Z")
    no_age = wd_role(5, "Data Engineer", is_new=False, first_seen="not-a-date")
    no_age.prior = {"content_hash": "x"}
    ctx = stage_ctx(tmp_db, fake_client, make_candidate())
    expected = [just_seen.url, newer.url, older.url, known_old.url, no_age.url]
    for shuffled in ([no_age, older, just_seen, known_old, newer], [known_old, newer, no_age, just_seen, older]):
        order = sorted(shuffled, key=lambda p: fetch_priority(ctx, p))
        assert [p.url for p in order] == expected


def test_without_a_cap_hit_everything_is_fetched_and_no_lane_count_is_reported(tmp_db, fake_client):
    fake_client.transport.add("GET", DETAIL, jr(fx("workday_detail_synthetic.json")))
    roles = [wd_role(1, "Data Engineer"), wd_role(2, "Warehouse Associate")]
    ctx = run(tmp_db, fake_client, roles, cap=10)
    assert len(detail_calls(fake_client)) == 2
    assert "detail_fetch.skipped_cap_lane" not in ctx.cut_counts
    assert "detail_fetch.skipped_cap_lane" not in ctx.run_flags
