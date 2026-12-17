"""knockouts_desc (stage order 20): positive, negated/benign and boundary case per rule."""

import pytest

from direct.stages.knockouts import KnockoutsDescStage
from direct.testing import make_candidate

from .test_scoring_support import make_ctx, make_pr

# Realistic generic posting language; the phrase LISTS are supplied by the test candidate.
REFUSAL = ["unable to sponsor", "will not sponsor", "no sponsorship", "does not sponsor"]
CLEARANCE = ["security clearance", "ts/sci"]
CITIZEN = ["us citizen only", "citizenship required"]


def cand(**kw):
    base = dict(work_authorization={"needs_sponsorship": True, "refusal_phrases": REFUSAL,
                                    "clearance_terms": CLEARANCE, "citizenship_terms": CITIZEN})
    base.update(kw)
    return make_candidate(**base)


def run(tmp_db, fake_client, candidate, *prs):
    ctx = make_ctx(tmp_db, fake_client, candidate)
    out = KnockoutsDescStage().apply(ctx, list(prs))
    return out, ctx


def verdicts(out):
    return [p.verdict for p in out]


# ---- sponsorship ------------------------------------------------------------------
def test_sponsorship_refused_positive_records_reason_evidence_and_cut(tmp_db, fake_client):
    pr = make_pr(description="<p>Great team. Unfortunately we are unable to sponsor work authorization for this role.</p>")
    out, ctx = run(tmp_db, fake_client, cand(), pr)
    assert out[0].verdict == "KNOCKOUT" and out[0].score == 0.0
    (reason,) = out[0].reasons
    assert reason["stage"] == "knockouts_desc" and reason["rule"] == "KO_SPONSORSHIP_REFUSED"
    assert "unable to sponsor" in reason["evidence"].lower()
    assert ctx.cut_counts["knockouts_desc.KO_SPONSORSHIP_REFUSED"] == 1


@pytest.mark.parametrize(
    "text",
    [
        "Sponsorship is available for this role.",
        "We do sponsor and support relocation.",
        "There are no visa restrictions for this position.",
        "We are not unable to sponsor candidates.",                      # double negation
        "No sponsorship restrictions apply to this role.",              # phrase followed by a qualifier
        "We welcome applicants who need support. We do sponsor work authorization.",
        "Applicants never need to worry: we will sponsor.",
    ],
)
def test_sponsorship_negated_or_benign_phrasings_do_not_knock_out(tmp_db, fake_client, text):
    out, _ = run(tmp_db, fake_client, cand(), make_pr(description=f"<p>{text}</p>"))
    assert out[0].verdict == "UNSCORED" and out[0].reasons == []


@pytest.mark.parametrize(
    "text",
    [
        "Note: no sponsorship.",                       # phrase at the very end, no trailing period handling needed
        "NO SPONSORSHIP is available.",                # case-insensitive
        "We cannot hire remotely and will not sponsor candidates.",
        "This employer does not sponsor.",
    ],
)
def test_sponsorship_real_refusals_are_caught(tmp_db, fake_client, text):
    out, _ = run(tmp_db, fake_client, cand(), make_pr(description=text))
    assert out[0].verdict == "KNOCKOUT"


def test_sponsorship_boundary_whole_word_and_clause(tmp_db, fake_client):
    prs = [
        make_pr(description="no sponsorships considered"),                       # "sponsorships" is a different word
        make_pr(description="We do not discriminate; we are unable to sponsor."),  # 'not' is in an earlier clause
        make_pr(description=""),                                                  # nothing to inspect
    ]
    out, _ = run(tmp_db, fake_client, cand(), *prs)
    assert verdicts(out) == ["UNSCORED", "KNOCKOUT", "UNSCORED"]


def test_sponsorship_rule_only_when_candidate_needs_it(tmp_db, fake_client):
    no_need = cand(work_authorization={"needs_sponsorship": False, "refusal_phrases": REFUSAL})
    out, _ = run(tmp_db, fake_client, no_need, make_pr(description="We are unable to sponsor."))
    assert out[0].verdict == "UNSCORED"


def test_phrase_wildcard_from_config(tmp_db, fake_client):
    wa = {"needs_sponsorship": True, "refusal_phrases": ["sponsorship * not available"]}
    out, _ = run(tmp_db, fake_client, make_candidate(work_authorization=wa),
                 make_pr(description="Employer sponsorship is not available."),
                 make_pr(description="Employer sponsorship is available."))
    assert verdicts(out) == ["KNOCKOUT", "UNSCORED"]


# ---- clearance / citizenship ---------------------------------------------------------
@pytest.mark.parametrize(
    "text,expected",
    [
        ("An active security clearance is mandatory.", "KNOCKOUT"),
        ("Must be able to obtain a TS/SCI.", "KNOCKOUT"),
        ("Security clearance is not required.", "UNSCORED"),
        ("No security clearance needed.", "UNSCORED"),
        ("Security clearance is a plus.", "UNSCORED"),
        ("Without a security clearance you can still apply.", "UNSCORED"),
        ("security clearances are discussed at offer", "UNSCORED"),   # boundary: different word
    ],
)
def test_clearance(tmp_db, fake_client, text, expected):
    out, ctx = run(tmp_db, fake_client, cand(), make_pr(description=text))
    assert out[0].verdict == expected
    if expected == "KNOCKOUT":
        assert out[0].reasons[0]["rule"] == "KO_CLEARANCE_REQUIRED"
        assert ctx.cut_counts["knockouts_desc.KO_CLEARANCE_REQUIRED"] == 1


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Applicants must be US citizen only.", "KNOCKOUT"),
        ("Citizenship required for this role.", "KNOCKOUT"),
        ("No citizenship required.", "UNSCORED"),
        ("Not US citizen only roles: all are welcome.", "UNSCORED"),
        ("citizenship required.", "KNOCKOUT"),                         # boundary: whole text is the phrase
    ],
)
def test_citizenship(tmp_db, fake_client, text, expected):
    out, _ = run(tmp_db, fake_client, cand(), make_pr(description=text))
    assert out[0].verdict == expected
    if expected == "KNOCKOUT":
        assert out[0].reasons[0]["rule"] == "KO_CITIZENSHIP_REQUIRED"


def test_empty_phrase_lists_disable_the_rules(tmp_db, fake_client):
    off = make_candidate(work_authorization={"needs_sponsorship": True, "refusal_phrases": [],
                                             "clearance_terms": [], "citizenship_terms": []})
    out, _ = run(tmp_db, fake_client, off, make_pr(description="Security clearance. Citizenship required. Unable to sponsor."))
    assert out[0].verdict == "UNSCORED"


# ---- compensation -------------------------------------------------------------------------
def comp_cand(floor=1000.0, **kw):
    return make_candidate(comp={"target": floor * 2, "relaxed_floor": floor, "currency": "FKE", **kw})


def test_comp_below_floor_positive(tmp_db, fake_client):
    pr = make_pr(comp_min=500, comp_max=900, extra={"comp_currency": "FKE"})
    out, ctx = run(tmp_db, fake_client, comp_cand(), pr)
    assert out[0].verdict == "KNOCKOUT" and out[0].reasons[0]["rule"] == "KO_COMP_BELOW_FLOOR"
    assert ctx.cut_counts["knockouts_desc.KO_COMP_BELOW_FLOOR"] == 1
    assert "1000" not in str(out[0].reasons)         # the configured floor never leaks into reasons


def test_comp_boundary_and_benign_cases(tmp_db, fake_client):
    prs = [
        make_pr(comp_min=500, comp_max=1000),                                  # ceiling == floor: stays
        make_pr(comp_min=500, comp_max=999),                                   # one under: knocked out
        make_pr(),                                                             # undisclosed comp never knocks out
        make_pr(comp_min=900),                                                 # single figure is the ceiling
        make_pr(comp_min=100, comp_max=900, extra={"comp_currency": "OTHER"}),  # other currency: cannot compare
        make_pr(comp_min=10, comp_max=20),                                     # implausible unit (hourly figure): ignored
        make_pr(comp_min=500, comp_max=5000),                                  # ceiling above the floor
    ]
    out, _ = run(tmp_db, fake_client, comp_cand(), *prs)
    assert verdicts(out) == ["UNSCORED", "KNOCKOUT", "UNSCORED", "KNOCKOUT", "UNSCORED", "UNSCORED", "UNSCORED"]


def test_comp_rule_can_be_switched_off(tmp_db, fake_client):
    out, _ = run(tmp_db, fake_client, comp_cand(knockout_when_disclosed_below_floor=False), make_pr(comp_min=1, comp_max=900))
    assert out[0].verdict == "UNSCORED"
    none_floor = make_candidate(comp={"target": None, "relaxed_floor": None})
    out, _ = run(tmp_db, fake_client, none_floor, make_pr(comp_min=1, comp_max=2))
    assert out[0].verdict == "UNSCORED"


# ---- hard-gap skills ------------------------------------------------------------------------------
def gap_cand(threshold=1, gaps=("fakeskill-gap",)):
    return make_candidate(skills={"hard_gaps": list(gaps), "hard_gap_required_threshold": threshold})


def test_hard_gap_required_positive(tmp_db, fake_client):
    jd = "<h3>Requirements</h3><ul><li>5+ years with fakeskill-gap in production</li><li>fakeskill-a</li></ul>"
    out, ctx = run(tmp_db, fake_client, gap_cand(), make_pr(description=jd))
    r = out[0].reasons[0]
    assert out[0].verdict == "KNOCKOUT" and r["rule"] == "KO_HARD_GAP_REQUIRED" and r["required_count"] == 1
    assert "fakeskill-gap" in r["evidence"]
    assert ctx.cut_counts["knockouts_desc.KO_HARD_GAP_REQUIRED"] == 1


@pytest.mark.parametrize(
    "jd",
    [
        "<h3>Requirements</h3><ul><li>fakeskill-a</li></ul><h3>Nice to have</h3><ul><li>fakeskill-gap</li></ul>",  # preferred section
        "<h3>Requirements</h3><ul><li>Experience with fakeskill-gap is a plus</li></ul>",                         # optional marker
        "<h3>Requirements</h3><ul><li>fakeskill-a or fakeskill-gap</li></ul>",                                    # alternative
        "<h3>Requirements</h3><ul><li>fakeskill-gap/fakeskill-a</li></ul>",                                       # slash alternative
        "<h3>Requirements</h3><ul><li>No fakeskill-gap experience necessary</li></ul>",                           # negated
        "<h3>Responsibilities</h3><p>You will sometimes touch fakeskill-gap.</p>",                                # mention, not a requirement
        "<h3>Requirements</h3><ul><li>fakeskill-gapper experience</li></ul>",                                      # boundary: other word
        "<p>We use fakeskill-gap in some services.</p>",                                                           # unlabeled
    ],
)
def test_hard_gap_benign_mentions(tmp_db, fake_client, jd):
    out, _ = run(tmp_db, fake_client, gap_cand(), make_pr(description=jd))
    assert out[0].verdict == "UNSCORED", out[0].reasons


def test_hard_gap_threshold_boundary(tmp_db, fake_client):
    jd = "<h3>Requirements</h3><ul><li>fakeskill-gap</li><li>fakeskill-gap2</li><li>fakeskill-a</li></ul>"
    one = make_pr(description=jd)
    out, _ = run(tmp_db, fake_client, gap_cand(threshold=2, gaps=("fakeskill-gap", "fakeskill-gap2")), one)
    assert out[0].verdict == "KNOCKOUT" and out[0].reasons[0]["required_count"] == 2
    out, _ = run(tmp_db, fake_client, gap_cand(threshold=3, gaps=("fakeskill-gap", "fakeskill-gap2", "fakeskill-x")),
                 make_pr(description=jd))
    assert out[0].verdict == "UNSCORED"                                  # 2 < threshold 3


def test_hard_gap_marker_outside_a_section(tmp_db, fake_client):
    out, _ = run(tmp_db, fake_client, gap_cand(),
                 make_pr(description="<p>Candidates must have fakeskill-gap experience.</p>"),
                 make_pr(description="<p>Candidates should have heard of fakeskill-gap.</p>"))
    assert verdicts(out) == ["KNOCKOUT", "UNSCORED"]


# ---- shared behaviour -----------------------------------------------------------------------------
def test_stage_skips_already_knocked_out_and_keeps_all_roles(tmp_db, fake_client):
    pr = make_pr(description="Unable to sponsor.")
    pr.set_verdict("KNOCKOUT", 0.0, stage="knockouts_title", rule="KO_TITLE_REJECT_TERM", detail="x")
    out, ctx = run(tmp_db, fake_client, cand(), pr)
    assert out == [pr] and len(pr.reasons) == 1
    assert "knockouts_desc.KO_SPONSORSHIP_REFUSED" not in ctx.cut_counts


def test_html_and_entities_are_handled(tmp_db, fake_client):
    out, _ = run(tmp_db, fake_client, cand(),
                 make_pr(description="&lt;p&gt;We are &lt;b&gt;unable&lt;/b&gt; to sponsor&amp;nbsp;work.&lt;/p&gt;"))
    assert out[0].verdict == "KNOCKOUT"
