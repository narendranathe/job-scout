"""The synthetic candidate every eval run uses (R5: obviously fake, built in code).

Nothing here describes a real person: the numbers are arbitrary (a "floor" of
77777), the skills are ``fakeskill-*`` and the profile text is invented.  The
phrase lists are generic English that appears in any job posting.
"""

from __future__ import annotations

from typing import Any, Optional

from direct.evalkit import PROFILE_PATH

LANE_TITLES = [
    "data engineer", "analytics engineer", "ml engineer", "ai engineer",
    "forward deployed engineer", "data platform engineer",
]
REFUSAL_PHRASES = ["unable to sponsor", "will not sponsor", "cannot sponsor", "no visa sponsorship"]
CLEARANCE_TERMS = ["security clearance", "ts/sci", "top secret"]
CITIZENSHIP_TERMS = ["citizenship is required", "must be a u.s. citizen", "u.s. citizenship required"]


def eval_candidate(profile_path: Optional[str] = None, **overrides: Any):
    """A synthetic :class:`direct.config.Candidate` for the eval run.

    ``profile_path`` defaults to the packaged synthetic profile text;
    ``overrides`` are passed to :func:`direct.testing.make_candidate` (so a test
    can, for example, widen the seniority band).
    """
    from direct.testing import make_candidate

    base: dict[str, Any] = dict(
        lane_titles=list(LANE_TITLES),
        title_reject_terms=["intern", "recruiter", "sales"],
        seniority={
            "min": "senior", "max": "staff",
            "junior_terms": ["junior", "entry level", "graduate"],
            "manager_terms": ["manager", "director", "head of", "vice president"],
        },
        locations={"allow_countries": ["United States"], "allow_remote": True, "relocate": False,
                   "reject_terms": ["onsite-only-fakeville"]},
        work_authorization={
            "needs_sponsorship": True,
            "refusal_phrases": list(REFUSAL_PHRASES),
            "clearance_terms": list(CLEARANCE_TERMS),
            "citizenship_terms": list(CITIZENSHIP_TERMS),
        },
        comp={"target": 88888, "relaxed_floor": 77777, "currency": "USD",
              "knockout_when_disclosed_below_floor": True},
        skills={"claimed": ["fakeskill-a", "fakeskill-b"], "in_progress": ["fakeskill-c"],
                "never_claim": ["fakeskill-never"], "hard_gaps": ["fakeskill-gap"],
                "hard_gap_required_threshold": 1},
        thresholds={"pass": 0.45, "lane_floor": 0.25},
        models={"embedder": "none", "embedder_name": "fake-embedder", "rerank_model": "fake-rerank",
                "ollama_host": "http://127.0.0.1:1"},
        profile_text_path=str(profile_path or PROFILE_PATH),
    )
    base.update(overrides)
    return make_candidate(**base)
