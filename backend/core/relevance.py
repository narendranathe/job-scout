"""
Relevance engine — scores every scraped job against your profile.
No ML dependencies. Pure keyword + heuristic scoring, with an optional
TF-IDF refinement when a resume is loaded (uses helpers from
storage.resume_vault).
"""

import re
import logging
from config.profile import PROFILE
from config.companies import RELEVANT_TITLE_KEYWORDS, EXCLUDE_TITLE_KEYWORDS

log = logging.getLogger(__name__)

# ── Component weights (sum to 1.00) ─────────────────────────────────
# Rebalanced in the v2 scoring overhaul:
#   - core 40 → 36, secondary 20 → 17 to free 7 points
#   - sponsorship 5 → 8 (issue #11: needs_sponsorship users now lose more
#     ground on explicit no-sponsor signals and gain more on positive ones)
#   - salary 0 → 4 (issue #10: posted salary tier nudges the score)
CORE_WEIGHT = 0.36
SECONDARY_WEIGHT = 0.17
TITLE_WEIGHT = 0.15
LOCATION_WEIGHT = 0.10
EXPERIENCE_WEIGHT = 0.10
SPONSORSHIP_WEIGHT = 0.08
SALARY_WEIGHT = 0.04

PLATINUM_BOOST = 0.08

# Points for the title, first rule that matches wins. Each rule lists the words
# it looks for in the lower-cased title; the word found is reported with the
# score.
TITLE_RULES = (
    (TITLE_WEIGHT, ("data engineer", "data platform", "data infrastructure")),
    (0.14, ("ml engineer", "machine learning", "mlops", "ai engineer")),
    (0.12, ("analytics engineer", "data scientist")),
    (0.13, (  # quant research/engineering — highly relevant
        "quantitative researcher", "quant researcher", "quant developer",
        "quant analyst", "quant engineer", "quant strat", "trading engineer",
        "systematic researcher", "research engineer", "financial engineer",
    )),
    (0.08, ("platform engineer", "backend engineer")),
    (0.07, ("quantitative", "quant", "algorithmic", "systematic")),  # broad quant signal
    (0.05, ("data", "engineer")),
)

# The rules a score is made of, in the order they are shown:
# (key, label, most points it can add, slider group).
RULES = (
    ("core", "Core skills", CORE_WEIGHT, "skills"),
    ("secondary", "Secondary skills", SECONDARY_WEIGHT, "skills"),
    ("title", "Title relevance", TITLE_WEIGHT, "role_fit"),
    ("location", "Location", LOCATION_WEIGHT, "logistics"),
    ("experience", "Experience level", EXPERIENCE_WEIGHT, "role_fit"),
    ("sponsorship", "Sponsorship", SPONSORSHIP_WEIGHT, "logistics"),
    ("salary", "Salary tier", SALARY_WEIGHT, "logistics"),
    ("platinum", "Platinum boost", PLATINUM_BOOST, "company_tier"),
)

# Salary tier rubric (USD/yr). Reads salary_max if present, else salary_min.
# Aligned with the dashboard's $220K+ filter (commit 9198112).
SALARY_TIERS = (
    (300_000, 1.00),
    (220_000, 0.75),
    (160_000, 0.50),
    (100_000, 0.25),
)

# TF-IDF booster bounds: cosine sim ∈ [0,1] maps to a multiplier on the core
# component. A loaded resume can shave up to 15% off core when the job
# description has no contextual overlap, but never adds above the budget.
TFIDF_MIN_FACTOR = 0.85
TFIDF_MAX_FACTOR = 1.00


def salary_score(job: dict) -> float:
    """
    Return a fraction in [0.0, 1.0] reflecting how high the posted salary is.
    Uses salary_max if available, otherwise salary_min. Missing → 0.0 (no
    boost, no penalty — many ATSes don't publish salary).
    """
    sal = job.get("salary_max") or job.get("salary_min") or 0
    try:
        sal = int(sal)
    except (TypeError, ValueError):
        return 0.0
    if sal <= 0:
        return 0.0
    for threshold, fraction in SALARY_TIERS:
        if sal >= threshold:
            return fraction
    return 0.0


class RelevanceEngine:
    def __init__(self, resume_text: str | None = None):
        self.core = [s.lower() for s in PROFILE["core_skills"]]
        self.secondary = [s.lower() for s in PROFILE["secondary_skills"]]
        self.locations = [s.lower() for s in PROFILE["preferred_locations"]]
        self.exp_kw = [s.lower() for s in PROFILE["experience_keywords"]]
        self.needs_sponsor = PROFILE.get("needs_sponsorship", False)

        # When a resume is supplied, pre-tokenize once. Each scored job then
        # runs a 2-doc TF-IDF + cosine against this cached token list to
        # refine the core component (see score()).
        self._resume_tokens: list[str] | None = None
        if resume_text:
            try:
                from storage.resume_vault import _tokenize
                self._resume_tokens = _tokenize(resume_text)
            except Exception as e:
                log.warning("TF-IDF booster disabled — resume tokenize failed: %s", e)

    def is_relevant_title(self, title: str) -> bool:
        """
        Pre-filter: only keep titles relevant to data/ML/AI/analytics engineering.

        Three-gate logic:
          1. Hard-exclude — immediately reject irrelevant roles (field operator,
             HR, medical, data entry, etc.)
          2. Hard-include — immediately accept known target roles
          3. Context filter — broad terms (data, AI) only pass if paired with an
             engineering/technical context word, preventing "Field Data Collector"
             or "Data Entry Specialist" from leaking through.
        """
        t = title.lower()

        # Gate 1: hard exclude — rejects before anything else
        if any(kw in t for kw in EXCLUDE_TITLE_KEYWORDS):
            return False

        # Gate 2: hard include — explicit target role match
        if any(kw in t for kw in RELEVANT_TITLE_KEYWORDS):
            return True

        # Gate 3: contextual match — broad signal must pair with engineering context
        has_data_ctx = any(w in t for w in [
            "data", "database", "dba", "dataops",
        ])
        has_ml_ai = any(w in t for w in [
            "ml ", " ml", "machine learning", "artificial intelligence",
            "ai ", " ai", "llm", "nlp", "deep learning", "neural",
            "computer vision", "generative",
        ])
        has_eng_ctx = any(w in t for w in [
            "engineer", "engineering", "developer", "dev ", "architect",
            "scientist", "analyst", "specialist",
        ])
        has_infra_ctx = any(w in t for w in [
            "pipeline", "etl", "warehouse", "lakehouse", "dbt",
            "kafka", "spark", "airflow", "streaming",
        ])

        technical = has_eng_ctx or has_infra_ctx
        return (has_data_ctx or has_ml_ai) and technical

    def rubric(self) -> list[dict]:
        """The rules that are switched on for this engine, as the feed lists them."""
        off = set()
        if not self.core:
            off.add("core")
        if not self.secondary:
            off.add("secondary")
        if not self.exp_kw:
            off.add("experience")
        if not self.needs_sponsor:
            off.add("sponsorship")
        return [{"key": key, "label": label, "max": points, "group": group}
                for key, label, points, group in RULES if key not in off]

    def score(self, job: dict) -> tuple[float, list[str]]:
        """
        Score a job 0.0 → 1.0 and return matched skills.

        Component weights (sum = 1.00):
          - Core skill matches:     36%   (modulated by TF-IDF if resume loaded)
          - Secondary skill matches: 17%
          - Title relevance:        15%
          - Location preference:    10%
          - Experience level match: 10%
          - Sponsorship signal:      8%   (issue #11)
          - Salary tier:             4%   (issue #10)

        Plus an additive +8% boost for jobs at Platinum-tier companies
        (capped at 1.0). When the engine is constructed with resume text,
        the core component is multiplied by a TF-IDF cosine factor in
        [0.85, 1.0] (issue #7) — a contextual quality check on top of
        the keyword-only core match.
        """
        score, matched_skills, _ = self.score_detailed(job)
        return score, matched_skills

    def score_detailed(self, job: dict) -> tuple[float, list[str], dict]:
        """score(), plus what each rule added to it.

        The detail holds:
          p       points per switched-on rule (see rubric()), negative for a penalty
          cap     what the 0 to 1 limit changed, only when it changed the total
          core_n  how many of the matched skills are core skills; they come first
          why     the words that matched: title, location (or "remote"), experience
        """
        title = (job.get("title") or "").lower()
        desc = (job.get("description") or "").lower()
        location = (job.get("location") or "").lower()
        text = f"{title} {desc}"

        matched_skills = []
        score = 0.0
        points = {rule["key"]: 0.0 for rule in self.rubric()}
        why = {}

        # ── Core skills (36%) ──
        core_weight = CORE_WEIGHT / max(len(self.core), 1)
        core_hits = 0
        for skill in self.core:
            if _skill_match(skill, text):
                core_hits += 1
                matched_skills.append(skill)
        core_component = core_hits * core_weight

        # TF-IDF resume refinement: only meaningful when both the resume and
        # a non-trivial job description are present.
        if self._resume_tokens and desc:
            core_component *= _tfidf_factor(self._resume_tokens, text)

        score += core_component
        core_n = len(set(matched_skills))
        if "core" in points:
            points["core"] = core_component

        # ── Secondary skills (17%) ──
        sec_weight = SECONDARY_WEIGHT / max(len(self.secondary), 1)
        for skill in self.secondary:
            if _skill_match(skill, text):
                score += sec_weight
                points["secondary"] += sec_weight
                matched_skills.append(skill)

        # ── Title relevance (15%) ──
        title_score, word = next(
            ((value, kw) for value, words in TITLE_RULES for kw in words if kw in title),
            (0.0, None),
        )
        score += title_score
        points["title"] = title_score
        if word:
            why["title"] = word

        # ── Location (10%) ──
        place = next((loc for loc in self.locations if loc in location), None)
        if place is None and job.get("is_remote"):
            place = "remote"  # Remote is always a match
        if place is not None:
            score += LOCATION_WEIGHT
            points["location"] = LOCATION_WEIGHT
            why["location"] = place

        # ── Experience level (10%) ──
        word = next((kw for kw in self.exp_kw if kw in text), None)
        if word is not None:
            score += EXPERIENCE_WEIGHT
            points["experience"] = EXPERIENCE_WEIGHT
            why["experience"] = word

        # ── Sponsorship (8%) — symmetric reward / penalty per issue #11 ──
        if self.needs_sponsor:
            if _detects_sponsorship(text):
                score += SPONSORSHIP_WEIGHT
                points["sponsorship"] = SPONSORSHIP_WEIGHT
            elif _detects_no_sponsorship(text):
                score -= SPONSORSHIP_WEIGHT
                points["sponsorship"] = -SPONSORSHIP_WEIGHT

        # ── Salary tier (4%) — issue #10 ──
        salary_points = salary_score(job) * SALARY_WEIGHT
        score += salary_points
        points["salary"] = salary_points

        # Clamp to [0.0, 1.0]
        unclamped = score
        score = max(0.0, min(1.0, score))

        # ── Platinum company boost (+8% additive) ──
        if job.get("tier") == "platinum":
            unclamped += PLATINUM_BOOST
            score = min(1.0, score + PLATINUM_BOOST)
            points["platinum"] = PLATINUM_BOOST

        # Five places keep the parts within 0.0001 of the four-place score.
        detail = {"p": {key: round(value, 5) or 0 for key, value in points.items()}}
        cap = round(score - unclamped, 5)
        if cap:
            detail["cap"] = cap
        detail["core_n"] = core_n
        detail["why"] = why

        # Deduplicate while preserving insertion order (a skill could appear in both
        # core and secondary lists if profile.py was misconfigured)
        return round(score, 4), list(dict.fromkeys(matched_skills)), detail


def engine_for(conn) -> RelevanceEngine:
    """The engine a scrape scores with.

    The profile, plus the text of the newest resume stored in `conn` when there
    is one. The export uses the same, so its numbers match the saved scores.
    """
    try:
        from storage.db import list_resume_versions
        versions = list_resume_versions(conn)
        resume_text = (versions[0].get("resume_text") or None) if versions else None
    except Exception as e:
        log.debug("Resume load skipped: %s", e)
        resume_text = None
    return RelevanceEngine(resume_text=resume_text)


def _tfidf_factor(resume_tokens: list[str], job_text: str) -> float:
    """
    Cosine similarity between a cached resume token list and a fresh job
    description, mapped into the [TFIDF_MIN_FACTOR, TFIDF_MAX_FACTOR] band.
    Falls back to TFIDF_MAX_FACTOR (no-op) if the TF-IDF helpers can't be
    imported, so scoring never breaks on a vault import error.
    """
    try:
        from storage.resume_vault import _tokenize, _build_tfidf, _cosine_sim
    except Exception:
        return TFIDF_MAX_FACTOR

    job_tokens = _tokenize(job_text)
    if not job_tokens:
        return TFIDF_MAX_FACTOR
    vecs = _build_tfidf([resume_tokens, job_tokens])
    sim = _cosine_sim(vecs[0], vecs[1])
    return TFIDF_MIN_FACTOR + (TFIDF_MAX_FACTOR - TFIDF_MIN_FACTOR) * sim


def _skill_match(skill: str, text: str) -> bool:
    """Match skill accounting for word boundaries and common variants."""
    # Direct match
    if skill in text:
        return True
    # Handle multi-word skills
    if " " in skill:
        return skill in text
    # Word boundary match to avoid false positives (e.g. 'r' matching 'programmer')
    pattern = rf'\b{re.escape(skill)}\b'
    return bool(re.search(pattern, text))


def _detects_sponsorship(text: str) -> bool:
    return any(kw in text for kw in [
        "visa sponsor", "h1b", "h-1b", "sponsorship available",
        "immigration support", "work visa",
    ])


def _detects_no_sponsorship(text: str) -> bool:
    return any(kw in text for kw in [
        "no sponsorship", "not sponsor", "unable to sponsor",
        "without sponsorship", "citizen only", "clearance required",
        "permanent resident", "us citizen",
    ])
