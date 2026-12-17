"""knockouts_title (stage order 10): every rule has a positive, a benign and a boundary case."""

import pytest

from direct.stages.knockouts import KnockoutsTitleStage
from direct.testing import make_candidate

from .test_scoring_support import make_ctx, make_pr


def run(tmp_db, fake_client, cand, *prs):
    ctx = make_ctx(tmp_db, fake_client, cand)
    out = KnockoutsTitleStage().apply(ctx, list(prs))
    return out, ctx


def rules(pr):
    return [r["rule"] for r in pr.reasons]


# ---- reject terms ------------------------------------------------------------
def test_reject_term_positive(tmp_db, fake_client, synthetic_candidate):
    (pr,), ctx = run(tmp_db, fake_client, synthetic_candidate, make_pr("Senior Data Engineer Intern"))
    assert pr.verdict == "KNOCKOUT" and pr.score == 0.0
    assert rules(pr) == ["KO_TITLE_REJECT_TERM"]
    assert pr.reasons[0]["stage"] == "knockouts_title" and pr.reasons[0]["evidence"] == "intern"
    assert ctx.cut_counts["knockouts_title.KO_TITLE_REJECT_TERM"] == 1
    assert pr.reasons[0]["lane_title"] is True
    assert ctx.cut_counts["knockouts_title.lane_title_knocked_out"] == 1


def test_reject_term_benign_substring(tmp_db, fake_client, synthetic_candidate):
    # "internal" / "international" contain "intern" but are different words
    prs = [make_pr("Senior Data Engineer, Internal Tools"), make_pr("Senior Data Engineer, International")]
    out, _ = run(tmp_db, fake_client, synthetic_candidate, *prs)
    assert [p.verdict for p in out] == ["UNSCORED", "UNSCORED"]


def test_reject_term_boundary_plural_and_punctuation(tmp_db, fake_client, synthetic_candidate):
    prs = [make_pr("Senior Data Engineer (Interns)"), make_pr("Recruiter-Senior Data Engineer")]
    out, _ = run(tmp_db, fake_client, synthetic_candidate, *prs)
    assert [p.verdict for p in out] == ["KNOCKOUT", "KNOCKOUT"]


# ---- junior / manager -----------------------------------------------------------
def test_junior_positive_benign_boundary(tmp_db, fake_client, synthetic_candidate):
    out, _ = run(
        tmp_db, fake_client, synthetic_candidate,
        make_pr("Junior Data Engineer"),
        make_pr("Senior Data Engineer, Junior Mentoring Program"),   # contains the word: rule is about words, documented
        make_pr("Senior Data Engineer"),
        make_pr("Entry-Level Data Engineer"),                         # hyphenated multi-word term
    )
    assert out[0].verdict == "KNOCKOUT" and rules(out[0]) == ["KO_SENIORITY_JUNIOR"]
    assert out[2].verdict == "UNSCORED"
    assert out[3].verdict == "KNOCKOUT"


def test_manager_positive_benign_boundary(tmp_db, fake_client, synthetic_candidate):
    out, _ = run(
        tmp_db, fake_client, synthetic_candidate,
        make_pr("Data Engineering Manager"),
        make_pr("Senior Data Engineer, Directory Services"),          # "directory" is not "director"
        make_pr("Director of Data"),
    )
    assert out[0].verdict == "KNOCKOUT" and rules(out[0]) == ["KO_SENIORITY_MANAGER"]
    assert out[1].verdict == "UNSCORED"
    assert out[2].verdict == "KNOCKOUT"


# ---- seniority band ----------------------------------------------------------------
@pytest.mark.parametrize(
    "title,expected",
    [
        ("Mid-Level Data Engineer", "KO_SENIORITY_BELOW_MIN"),
        ("Data Engineer II", "KO_SENIORITY_BELOW_MIN"),
        ("Principal Data Engineer", "KO_SENIORITY_ABOVE_MAX"),
        ("Distinguished Data Engineer", "KO_SENIORITY_ABOVE_MAX"),
    ],
)
def test_band_positive(tmp_db, fake_client, synthetic_candidate, title, expected):
    (pr,), _ = run(tmp_db, fake_client, synthetic_candidate, make_pr(title))
    assert rules(pr) == [expected] and pr.verdict == "KNOCKOUT"


@pytest.mark.parametrize(
    "title",
    ["Senior Data Engineer", "Sr. Data Engineer", "Staff Data Engineer", "Data Engineer III",
     "Senior/Staff Data Engineer", "Staff/Principal Data Engineer",   # spans levels: in band when any level is
     "Data Engineer"],                                                  # announces no level: never knocked out
)
def test_band_benign_and_boundary(tmp_db, fake_client, synthetic_candidate, title):
    (pr,), _ = run(tmp_db, fake_client, synthetic_candidate, make_pr(title))
    assert pr.verdict == "UNSCORED"


def test_band_is_config_driven(tmp_db, fake_client):
    wide = make_candidate(seniority={"min": "mid", "max": "principal"})
    out, _ = run(tmp_db, fake_client, wide, make_pr("Data Engineer II"), make_pr("Principal Data Engineer"))
    assert [p.verdict for p in out] == ["UNSCORED", "UNSCORED"]


# ---- non-lane -> LOW, never deleted --------------------------------------------------
def test_non_lane_title_is_low_not_deleted(tmp_db, fake_client, synthetic_candidate):
    out, ctx = run(tmp_db, fake_client, synthetic_candidate, make_pr("Senior Accountant"), make_pr("Senior Data Engineer"))
    assert len(out) == 2
    assert out[0].verdict == "LOW" and rules(out[0]) == ["TITLE_NOT_LANE"]
    assert out[1].verdict == "UNSCORED" and out[1].reasons == []
    assert ctx.cut_counts["knockouts_title.TITLE_NOT_LANE"] == 1


@pytest.mark.parametrize("title", ["Senior Data Engineering Lead", "Senior Data Engineers", "Sr Analytics-Engineer"])
def test_lane_matching_is_normalised(tmp_db, fake_client, synthetic_candidate, title):
    (pr,), _ = run(tmp_db, fake_client, synthetic_candidate, make_pr(title))
    assert pr.verdict == "UNSCORED" and pr.flags["lane_title"] is True


def test_lane_boundary_is_whole_words(tmp_db, fake_client, synthetic_candidate):
    # "ml engineer" must not match inside a longer token
    (pr,), _ = run(tmp_db, fake_client, synthetic_candidate, make_pr("Senior HTML Engineer"))
    assert pr.verdict == "LOW"


# ---- location -------------------------------------------------------------------------
def test_location_reject_term(tmp_db, fake_client, synthetic_candidate):
    out, _ = run(
        tmp_db, fake_client, synthetic_candidate,
        make_pr("Senior Data Engineer", "Onsite-Only-Fakeville"),                 # positive
        make_pr("Senior Data Engineer", "Onsite-Only-Fakeville; Testville"),      # another location is fine
        make_pr("Senior Data Engineer", "Remote - Onsite-Only-Fakeville"),         # remote allowed: benign
        make_pr("Senior Data Engineer", "Onsite-Only-Fakevillexyz"),               # boundary: different word
    )
    assert out[0].verdict == "KNOCKOUT" and rules(out[0]) == ["KO_LOCATION_REJECT_TERM"]
    assert [p.verdict for p in out[1:]] == ["UNSCORED"] * 3


def test_location_reject_applies_to_remote_when_remote_not_allowed(tmp_db, fake_client):
    cand = make_candidate(locations={"allow_remote": False})
    out, _ = run(tmp_db, fake_client, cand,
                 make_pr("Senior Data Engineer", "Remote"),
                 make_pr("Senior Data Engineer", "Remote or Testville"),
                 make_pr("Senior Data Engineer", "Testville", remote=False))
    assert out[0].verdict == "KNOCKOUT" and rules(out[0]) == ["KO_LOCATION_REMOTE_EXCLUDED"]
    assert [p.verdict for p in out[1:]] == ["UNSCORED", "UNSCORED"]


def test_location_country(tmp_db, fake_client, synthetic_candidate):
    out, ctx = run(
        tmp_db, fake_client, synthetic_candidate,
        make_pr("Senior Data Engineer", "Berlin, Germany"),                       # positive: only a foreign country
        make_pr("Senior Data Engineer", "Berlin, Germany; Testville, Testland"),  # one allowed location
        make_pr("Senior Data Engineer", "Remote"),                                # no country named: unknown, never knocked out
        make_pr("Senior Data Engineer", "Remote - Testland"),                     # allowed (non-lexicon) country
        make_pr("Senior Data Engineer", "Remote - UK"),                           # remote but restricted to a foreign country
        make_pr("Senior Data Engineer", "Santa Fe, New Mexico"),                  # "new mexico" is not the country
    )
    got = [p.verdict for p in out]
    assert got == ["KNOCKOUT", "UNSCORED", "UNSCORED", "UNSCORED", "KNOCKOUT", "UNSCORED"]
    assert rules(out[0]) == ["KO_LOCATION_COUNTRY"]
    assert ctx.cut_counts["knockouts_title.KO_LOCATION_COUNTRY"] == 2


def test_location_country_alias_codes_and_relocate(tmp_db, fake_client):
    cand = make_candidate(locations={"allow_countries": ["US"]})
    out, _ = run(tmp_db, fake_client, cand,
                 make_pr("Senior Data Engineer", "Austin, TX, USA"),
                 make_pr("Senior Data Engineer", "London, United Kingdom"))
    assert [p.verdict for p in out] == ["UNSCORED", "KNOCKOUT"]
    reloc = make_candidate(locations={"allow_countries": ["US"], "relocate": True})
    out, _ = run(tmp_db, fake_client, reloc, make_pr("Senior Data Engineer", "London, United Kingdom"))
    assert out[0].verdict == "UNSCORED"


# ---- stage-level guarantees --------------------------------------------------------------
def test_returns_the_same_roles_and_multiple_rules_are_all_recorded(tmp_db, fake_client, synthetic_candidate):
    pr = make_pr("Junior Data Engineering Manager Intern")
    out, _ = run(tmp_db, fake_client, synthetic_candidate, pr)
    assert out == [pr]
    assert set(rules(pr)) == {"KO_TITLE_REJECT_TERM", "KO_SENIORITY_JUNIOR", "KO_SENIORITY_MANAGER"}
    assert pr.verdict == "KNOCKOUT" and len(pr.reasons) >= 1


def test_all_lists_come_from_the_candidate(tmp_db, fake_client):
    # same title, two profiles: the rule only exists when the config says so
    pr1, pr2 = make_pr("Senior Data Engineer, Widget Sales"), make_pr("Senior Data Engineer, Widget Sales")
    run(tmp_db, fake_client, make_candidate(title_reject_terms=["widget"]), pr1)
    run(tmp_db, fake_client, make_candidate(title_reject_terms=["gadget"]), pr2)
    assert (pr1.verdict, pr2.verdict) == ("KNOCKOUT", "UNSCORED")
