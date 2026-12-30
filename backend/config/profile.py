"""
Defaults for the legacy keyword scorer and the dream-job alerts.

This file is a neutral template. Search ranking uses the profile graph built by
``python backend/cli.py profile import``; the values here only feed
``core/relevance.py`` (the legacy keyword scorer) and the alerts.

Edit them to match your own skills and preferences. Skills are extracted from
your resume when you POST to /api/resume, but the values here act as permanent
defaults that always apply.
"""

# Niche AI/LLM-tooling terms. Surfaced as a separate UI lane (not a score boost)
# so the signal stays interpretable on a small job corpus where IDF is unstable.
RARE_SKILLS_WATCH = [
    "llamaindex",
    "model context protocol",
    "mcp",
    "vllm",
    "agentic eval",
    "rag eval",
    "langgraph",
    "anthropic sdk",
    "claude api",
    "fine-tuning",
    "prompt caching",
]

PROFILE = {
    # Skills are matched as whole words. Other spellings of a skill are listed in
    # core/skill_match.py.

    # ── Core skills (40% of score) ─────────────────────────────────────
    # Your strongest, most used skills — weight these the highest
    "core_skills": [
        "python", "sql", "spark", "pyspark", "kafka",
        "airflow", "etl", "data pipeline", "data lake", "data warehouse",
        "azure", "aws", "databricks", "delta lake", "microsoft fabric",
    ],

    # ── Secondary skills (20% of score) ────────────────────────────────
    # Skills you know well but aren't your primary focus
    "secondary_skills": [
        "docker", "kubernetes", "terraform", "ci/cd",
        "dbt", "snowflake", "redshift", "bigquery",
        "postgresql", "sql server", "mongodb",
        "fastapi", "flask", "rest api",
        "git", "linux", "bash",
        "mlflow", "mlops", "machine learning",
        "pytorch", "tensorflow", "scikit-learn",
        "tableau", "powerbi", "looker",
        "flink", "kinesis", "data mesh",
        # Quant and low-latency trading skills
        "numpy", "pandas", "scipy", "quantitative", "statistical modeling",
        "backtesting", "systematic", "low latency", "c++", "java",
        "distributed systems", "high performance", "real-time",
        "financial modeling", "time series", "algorithm",
    ],

    # ── Preferred locations (10% of score) ─────────────────────────────
    # Substrings matched against a job's location. Remote jobs always match.
    # Add the cities or states you would work in, e.g. "new york", "chicago".
    "preferred_locations": ["Remote"],

    # ── Experience level keywords (10% of score) ────────────────────────
    # You're targeting senior+ roles — these boost the score
    "experience_keywords": [
        "senior", "sr.", "staff", "lead", "principal", "distinguished",
        "4+ years", "5+ years", "6+ years", "7+ years", "8+ years",
    ],

    # ── H1B / visa sponsorship ──────────────────────────────────────────
    # True = sponsorship signal boosts score; "no sponsorship" penalizes.
    # Off by default; turn it on if you need visa sponsorship.
    "needs_sponsorship": False,

    # ── Minimum relevance score to store ────────────────────────────────
    # Jobs below this are filtered out entirely (saves DB space)
    "min_score_threshold": 0.30,

    # ── Dream job alert threshold ────────────────────────────────────────
    # Only send notifications when score >= this AND company + role match
    # Set in env var ALERT_MIN_SCORE (default 0.65) or change here
    "alert_min_score": 0.65,

    # ── Dream companies ──────────────────────────────────────────────────
    # These are set via DREAM_COMPANIES env var on Render.
    # The names below are examples only; the notifier reads the env var.
    "_dream_companies_reference": [
        "Anthropic", "OpenAI", "Stripe", "Databricks", "Snowflake",
    ],

    # ── Dream role keywords ──────────────────────────────────────────────
    # Examples only; the notifier reads the DREAM_ROLE_KEYWORDS env var
    "_dream_roles_reference": [
        "data engineer", "senior data engineer", "sr data engineer",
        "ml engineer", "ai engineer", "analytics engineer", "analytical engineer",
        "data platform engineer", "staff data engineer", "principal data engineer",
        "lead data engineer",
        # Quant/HFT roles
        "quantitative researcher", "quant researcher", "quant developer",
        "quant analyst", "trading engineer", "quant engineer",
        "research engineer", "systematic researcher",
    ],
}
