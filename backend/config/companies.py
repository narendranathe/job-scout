"""
Company registry — 120+ companies with verified ATS slugs.

ATS URL patterns (all PUBLIC, no auth needed):
  Greenhouse:      boards-api.greenhouse.io/v1/boards/{SLUG}/jobs
  Lever:           api.lever.co/v0/postings/{SLUG}
  Ashby:           api.ashbyhq.com/posting-api/job-board/{SLUG}
  SmartRecruiters: api.smartrecruiters.com/v1/companies/{SLUG}/postings
  BambooHR:        {SLUG}.bamboohr.com/careers/list
  Workday:         POST {slug}.{wd_instance}.myworkdayjobs.com/wday/cxs/{slug}/{wd_board}/jobs

Priority tiers:
  0 = Platinum — Check every cycle ($220K+ verified comp, dream targets)
  1 = Check every cycle (top targets)
  2 = Check every 2nd cycle
  3 = Check every 4th cycle

"private": True marks a company whose site allows its job list to be read but
restricts republishing it. It is read only for the owner and never published
(core/private.py). Sites that bar automated access or refuse the scraper are
not made private: privacy is no reason to ask them. See direct/docs/portals.md.
"""

COMPANIES = [
    # ═══════════════════════════════════════
    #  PLATINUM — $220K+ verified comp, scraped every cycle
    #  Based on Levels.fyi senior data/ML engineer total comp as of 2026.
    #  Review quarterly.
    # ═══════════════════════════════════════

    # ── Quant/HFT ──
    # Firms with a public job-board API are read through it. careers_page firms
    # are read from their own public pages (scrapers/career_pages.py). The rest
    # are marked playwright, which the API loop skips (scrapers/playwright_scraper.py).
    # former_names: names that rows were stored under before, by the browser
    # scraper or by a company that has since joined this one. A full read of the
    # board lets those rows close as well.
    {"name": "Jane Street",          "ats": "greenhouse", "slug": "janestreet",    "tier": 0},
    {"name": "Two Sigma",            "ats": "playwright", "slug": "twosigma",      "tier": 0},
    {"name": "Hudson River Trading", "ats": "playwright", "slug": "hrt",           "tier": 0},
    {"name": "AQR Capital",          "ats": "greenhouse", "slug": "aqr",           "tier": 0, "former_names": ["AQR"]},
    {"name": "D.E. Shaw",            "ats": "careers_page", "slug": "deshaw",    "tier": 0, "private": True},
    {"name": "Jump Trading",         "ats": "greenhouse", "slug": "jumptrading",   "tier": 0},
    # Expanded quant/HFT/market-maker coverage
    {"name": "Citadel Securities",   "ats": "playwright", "slug": "citadelsec",    "tier": 0},
    {"name": "SIG",                  "ats": "playwright", "slug": "sig",           "tier": 0},
    {"name": "IMC Trading",          "ats": "greenhouse", "slug": "imc",           "tier": 0},
    {"name": "Bridgewater Associates","ats": "greenhouse", "slug": "bridgewater89", "tier": 0},
    {"name": "Flow Traders",         "ats": "greenhouse", "slug": "flowtraders",   "tier": 0},
    {"name": "Tower Research Capital","ats": "playwright", "slug": "towerresearch","tier": 0},
    {"name": "Millennium Management","ats": "playwright", "slug": "millennium",    "tier": 0},

    # ═══════════════════════════════════════
    #  TIER 1 — Dream targets (every cycle)
    #  These are your highest-priority companies.
    #  Scraped most frequently — new roles appear here first.
    # ═══════════════════════════════════════

    # ── Greenhouse — Dream companies (Platinum / Tier 0) ──
    {"name": "Anthropic",          "ats": "greenhouse", "slug": "anthropic",             "tier": 0},
    # OpenAI's public board is on Ashby
    {"name": "OpenAI",             "ats": "ashby",      "slug": "openai",                "tier": 0},
    {"name": "Stripe",             "ats": "greenhouse", "slug": "stripe",                "tier": 0},
    {"name": "Databricks",         "ats": "greenhouse", "slug": "databricks",            "tier": 0},
    {"name": "Point72",            "ats": "greenhouse", "slug": "point72",               "tier": 0},
    # Snowflake's public board is on Ashby. Private: its current website terms
    # could not be read.
    {"name": "Snowflake",          "ats": "ashby",      "slug": "snowflake",             "tier": 1, "private": True},
    # Palantir moved from Greenhouse → Lever (confirmed 231 jobs)
    {"name": "Palantir",           "ats": "lever",      "slug": "palantir",              "tier": 1},
    {"name": "Scale AI",           "ats": "greenhouse", "slug": "scaleai",               "tier": 1},
    {"name": "Coinbase",           "ats": "greenhouse", "slug": "coinbase",              "tier": 1},
    {"name": "Datadog",            "ats": "greenhouse", "slug": "datadog",               "tier": 1},
    {"name": "Reddit",             "ats": "greenhouse", "slug": "reddit",                "tier": 1},
    # Ramp's public board is on Ashby
    {"name": "Ramp",               "ats": "ashby",      "slug": "ramp",                  "tier": 1},
    # Plaid moved from Greenhouse → Lever (confirmed 94 jobs)
    {"name": "Plaid", "ats": "ashby", "slug": "plaid", "tier": 1},
    {"name": "Anduril",            "ats": "greenhouse", "slug": "andurilindustries",     "tier": 1},
    # Wiz's public board is on Greenhouse
    {"name": "Wiz",                "ats": "greenhouse", "slug": "wizinc",                "tier": 1},
    # Rippling moved to proprietary portal
    {"name": "Rippling",           "ats": "playwright", "slug": "rippling",              "tier": 1},
    # dbt Labs joined Fivetran; its postings are on Fivetran's board
    {"name": "Fivetran",           "ats": "greenhouse", "slug": "fivetran",              "tier": 1, "former_names": ["dbt Labs"]},
    # Confluent moved to proprietary portal
    {"name": "Confluent",          "ats": "playwright", "slug": "confluent",             "tier": 1},
    {"name": "Discord",            "ats": "greenhouse", "slug": "discord",               "tier": 1},
    # Niche quant/finance firms
    {"name": "Optiver",            "ats": "careers_page", "slug": "optiver",             "tier": 1},
    {"name": "Virtu Financial",    "ats": "greenhouse", "slug": "virtu",                 "tier": 1},
    {"name": "PIMCO",              "ats": "workday",    "slug": "pimco",     "wd_instance": "wd1", "wd_board": "pimco-careers",  "tier": 1},

    # ── Lever — Dream companies (Tier 1) ──
    # disabled 2026-12-16 (own Eightfold portal, collected by the direct pipeline (portals.json)): {"name": "Netflix",            "ats": "lever",      "slug": "netflix",               "tier": 1},
    {"name": "Spotify",            "ats": "lever",      "slug": "spotify",               "tier": 1},

    # ── Ashby — Dream companies (Tier 1) ──
    {"name": "Vercel", "ats": "greenhouse", "slug": "vercel", "tier": 1},
    {"name": "Linear",             "ats": "ashby",      "slug": "linear",                "tier": 1},
    {"name": "Supabase",           "ats": "ashby",      "slug": "supabase",              "tier": 1},

    # Salesforce is on Workday and DoorDash on Greenhouse; Uber / Grubhub are not read through an API
    {"name": "Salesforce",         "ats": "workday",    "slug": "salesforce", "wd_instance": "wd12", "wd_board": "External_Career_Site", "tier": 1, "private": True},
    {"name": "Uber",               "ats": "playwright", "slug": "uber",                  "tier": 1},
    {"name": "DoorDash",           "ats": "greenhouse", "slug": "doordashusa",           "tier": 1},
    {"name": "Grubhub",            "ats": "playwright", "slug": "grubhub",               "tier": 2},

    # ═══════════════════════════════════════
    #  TIER 2 — Strong targets (every 2nd)
    # ═══════════════════════════════════════

    # ── Greenhouse ──
    {"name": "Figma",              "ats": "greenhouse", "slug": "figma",                 "tier": 2},
    {"name": "Notion", "ats": "ashby", "slug": "notion", "tier": 2},
    {"name": "Brex",               "ats": "greenhouse", "slug": "brex",                  "tier": 2},
    {"name": "Airtable",           "ats": "greenhouse", "slug": "airtable",              "tier": 2},
    {"name": "MongoDB",            "ats": "greenhouse", "slug": "mongodb",               "tier": 2},
    {"name": "Elastic",            "ats": "greenhouse", "slug": "elastic",               "tier": 2},
    {"name": "Cloudflare",         "ats": "greenhouse", "slug": "cloudflare",            "tier": 2},
    {"name": "GitLab",             "ats": "greenhouse", "slug": "gitlab",                "tier": 2},
    # disabled 2026-12-16 (no public board found (now part of IBM)): {"name": "HashiCorp",          "ats": "greenhouse", "slug": "hashicorp",             "tier": 2},
    {"name": "CrowdStrike", "ats": "workday", "slug": "crowdstrike", "wd_instance": "wd5", "wd_board": "crowdstrikecareers", "tier": 2},
    {"name": "Block (Square)",     "ats": "greenhouse", "slug": "block",                 "tier": 2},
    {"name": "Twilio",             "ats": "greenhouse", "slug": "twilio",                "tier": 2},
    {"name": "Affirm",             "ats": "greenhouse", "slug": "affirm",                "tier": 2},
    {"name": "Gusto",              "ats": "greenhouse", "slug": "gusto",                 "tier": 2},
    {"name": "Toast",              "ats": "greenhouse", "slug": "toast",                 "tier": 2},
    {"name": "Samsara",            "ats": "greenhouse", "slug": "samsara",               "tier": 2},
    {"name": "Miro", "ats": "greenhouse", "slug": "realtimeboardglobal", "tier": 2},
    # disabled 2026-12-16 (no public board found): {"name": "Navan",              "ats": "greenhouse", "slug": "navan",                 "tier": 2},
    {"name": "Grammarly", "ats": "ashby", "slug": "Superhuman%20Platform%20Inc", "tier": 2},
    # disabled 2026-12-16 (no public board found): {"name": "Canva",              "ats": "greenhouse", "slug": "canva",                 "tier": 2},
    {"name": "Zapier", "ats": "ashby", "slug": "zapier", "tier": 2},
    {"name": "Webflow",            "ats": "greenhouse", "slug": "webflow",               "tier": 2},
    {"name": "Grafana Labs",       "ats": "greenhouse", "slug": "grafanalabs",           "tier": 2},
    {"name": "Temporal", "ats": "ashby", "slug": "temporal", "tier": 2},
    {"name": "Cockroach Labs",     "ats": "greenhouse", "slug": "cockroachlabs",         "tier": 2},
    {"name": "PlanetScale",        "ats": "greenhouse", "slug": "planetscale",           "tier": 2},
    {"name": "Vanta", "ats": "ashby", "slug": "vanta", "tier": 2},
    # disabled 2026-12-16 (acquired by CoreWeave, which is listed below): {"name": "Weights & Biases",   "ats": "greenhouse", "slug": "wandb",                 "tier": 2},
    {"name": "CoreWeave", "ats": "greenhouse", "slug": "coreweave", "tier": 2},
    {"name": "Adyen", "ats": "greenhouse", "slug": "adyen", "tier": 2},
    {"name": "Cohere", "ats": "ashby", "slug": "cohere", "tier": 2},
    {"name": "Mistral AI", "ats": "ashby", "slug": "mistral.ai", "tier": 2},
    # disabled 2026-12-16 (board moved to Workable (no collector)): {"name": "Hugging Face",       "ats": "greenhouse", "slug": "huggingface",           "tier": 2},
    {"name": "Perplexity", "ats": "ashby", "slug": "perplexity", "tier": 2},
    {"name": "Instacart",          "ats": "greenhouse", "slug": "instacart",             "tier": 2},
    {"name": "Lyft",               "ats": "greenhouse", "slug": "lyft",                  "tier": 2},
    {"name": "Airbnb",             "ats": "greenhouse", "slug": "airbnb",                "tier": 2},
    {"name": "Pinterest",          "ats": "greenhouse", "slug": "pinterest",             "tier": 2},
    {"name": "Snap", "ats": "workday", "slug": "snapchat", "wd_instance": "wd1", "wd_board": "snap", "tier": 2},
    {"name": "Robinhood",          "ats": "greenhouse", "slug": "robinhood",             "tier": 2},
    {"name": "Chime",              "ats": "greenhouse", "slug": "chime",                 "tier": 2},
    {"name": "Faire",              "ats": "greenhouse", "slug": "faire",                 "tier": 2},
    {"name": "Flexport",           "ats": "greenhouse", "slug": "flexport",              "tier": 2},
    {"name": "Pagerduty",          "ats": "greenhouse", "slug": "pagerduty",             "tier": 2},
    {"name": "Okta",               "ats": "greenhouse", "slug": "okta",                  "tier": 2},
    {"name": "SentinelOne", "ats": "greenhouse", "slug": "sentinellabs", "tier": 2},

    # ── Ashby Tier 2 ──
    # disabled 2026-12-16 (no public board found): {"name": "Retool",             "ats": "ashby",      "slug": "retool",                "tier": 2},
    # disabled 2026-12-16 (no public board found): {"name": "Neon",               "ats": "ashby",      "slug": "neondatabase",          "tier": 2},
    {"name": "PostHog",            "ats": "ashby",      "slug": "posthog",               "tier": 2},
    {"name": "Railway",            "ats": "ashby",      "slug": "railway",               "tier": 2},
    {"name": "Resend",             "ats": "ashby",      "slug": "resend",                "tier": 2},
    {"name": "Tinybird", "ats": "lever", "slug": "tinybird", "tier": 2},
    {"name": "MotherDuck",         "ats": "ashby",      "slug": "motherduck",            "tier": 2},
    {"name": "Hex",                "ats": "ashby",      "slug": "hex",                   "tier": 2},

    # ═══════════════════════════════════════
    #  TIER 3 — Extended pipeline (every 4th)
    # ═══════════════════════════════════════

    # ── SmartRecruiters ──
    {"name": "Visa",               "ats": "smartrecruiters", "slug": "Visa",             "tier": 3},
    {"name": "KPMG",               "ats": "smartrecruiters", "slug": "KPMG",             "tier": 3},
    {"name": "Bosch",              "ats": "smartrecruiters", "slug": "BoschGroup",        "tier": 3},
    {"name": "McDonald's",         "ats": "smartrecruiters", "slug": "McDonalds",         "tier": 3},

    # ── Greenhouse Tier 3 ──
    # disabled 2026-12-16 (no public board found): {"name": "Loom",               "ats": "greenhouse", "slug": "loom",                  "tier": 3},
    {"name": "CircleCI",           "ats": "greenhouse", "slug": "circleci",              "tier": 3},
    {"name": "LaunchDarkly",       "ats": "greenhouse", "slug": "launchdarkly",          "tier": 3},
    {"name": "Amplitude", "ats": "ashby", "slug": "amplitude", "tier": 3},
    {"name": "Calendly",           "ats": "greenhouse", "slug": "calendly",              "tier": 3},
    # disabled 2026-12-16 (no public board found): {"name": "ClickUp",            "ats": "greenhouse", "slug": "clickup",               "tier": 3},
    {"name": "HubSpot", "ats": "greenhouse", "slug": "hubspotjobs", "tier": 3},
    {"name": "Asana",              "ats": "greenhouse", "slug": "asana",                 "tier": 3},
    {"name": "Dropbox",            "ats": "greenhouse", "slug": "dropbox",               "tier": 3},
    # disabled 2026-12-16 (own portal, no public board): {"name": "Atlassian",          "ats": "greenhouse", "slug": "atlassian",             "tier": 3},
    # disabled 2026-12-16 (no public board found): {"name": "Zoom",               "ats": "greenhouse", "slug": "zoomvideocommunications","tier": 3},
    {"name": "Rubrik",             "ats": "greenhouse", "slug": "rubrik",                "tier": 3},
    {"name": "Zscaler",            "ats": "greenhouse", "slug": "zscaler",               "tier": 3},
    {"name": "Verkada",            "ats": "greenhouse", "slug": "verkada",               "tier": 3},
    # disabled 2026-12-16 (no public board found): {"name": "Nutanix",            "ats": "greenhouse", "slug": "nutanix",               "tier": 3},
    {"name": "Pure Storage",       "ats": "greenhouse", "slug": "purestorage",           "tier": 3},
    {"name": "Starburst",          "ats": "greenhouse", "slug": "starburst",             "tier": 3},
    {"name": "Materialize", "ats": "ashby", "slug": "materialize", "tier": 3},
    {"name": "StarTree",           "ats": "greenhouse", "slug": "startree",              "tier": 3},
    {"name": "ClickHouse", "ats": "ashby", "slug": "clickhouse", "tier": 3},
    {"name": "Cribl", "ats": "ashby", "slug": "cribl", "tier": 3},

    # ── Lever Tier 3 ──
    {"name": "Handshake", "ats": "ashby", "slug": "handshake", "tier": 3},
    # disabled 2026-12-16 (no public board found): {"name": "Calm",               "ats": "lever",      "slug": "calm",                  "tier": 3},

    # ── BambooHR ──
    # Dagster joined Prefect
    {"name": "Prefect", "ats": "ashby", "slug": "prefect", "tier": 2, "former_names": ["Dagster"]},
    # disabled 2026-12-16 (BambooHR tenant retired, no public board found): {"name": "Great Expectations", "ats": "bamboohr",   "slug": "greatexpectations",     "tier": 3},

    # ═══════════════════════════════════════
    #  WORKDAY — Finance & Enterprise (Tier 1/2 if dream, Tier 3 otherwise)
    #  These companies post less frequently but are high-priority targets.
    #  Verify/update board names at: company.wd1.myworkdayjobs.com
    # ═══════════════════════════════════════

    # ── Finance on Workday (confirmed working) ──
    # Goldman/JPMorgan/Fidelity/Citadel/Bloomberg return HTTP 422 — Workday API locked, use Playwright
    {"name": "Goldman Sachs",   "ats": "playwright", "slug": "goldmansachs",                                                    "tier": 0},
    {"name": "Morgan Stanley",  "ats": "eightfold", "slug": "morganstanley",                                 "tier": 0,
     "host": "morganstanley.eightfold.ai",    "domain": "morganstanley.com",    "private": True},
    {"name": "JP Morgan Chase", "ats": "playwright", "slug": "jpmc",                                                            "tier": 1},
    {"name": "Fidelity",        "ats": "playwright", "slug": "fidelity",                                                        "tier": 1},
    {"name": "Citadel",         "ats": "playwright", "slug": "citadel",                                                         "tier": 0},
    {"name": "Bloomberg",       "ats": "playwright", "slug": "bloomberg",                                                       "tier": 0},

    # ── Big Tech ──
    # NVIDIA and Walmart confirmed working via Workday
    {"name": "NVIDIA",          "ats": "workday", "slug": "nvidia",        "wd_instance": "wd5", "wd_board": "NVIDIAExternalCareerSite","tier": 0},
    {"name": "Walmart",         "ats": "workday", "slug": "walmart",       "wd_instance": "wd504", "wd_board": "WalmartExternal", "tier": 1},
    # Apple/Amazon/Meta/Google use proprietary portals, block API access — Playwright.
    # Microsoft's Eightfold search is read (scrapers/eightfold.py).
    {"name": "Apple",           "ats": "playwright", "slug": "apple",                                                           "tier": 0},
    {"name": "Microsoft",       "ats": "eightfold", "slug": "microsoft",                                     "tier": 0,
     "host": "apply.careers.microsoft.com",   "domain": "microsoft.com",        "private": True},
    {"name": "Amazon",          "ats": "playwright", "slug": "amazon",                                                          "tier": 0},
    {"name": "Meta",            "ats": "playwright", "slug": "meta",                                                            "tier": 0},
    # Private, and read by the browser only: its terms restrict distribution.
    {"name": "Google",          "ats": "playwright", "slug": "google",                                                          "tier": 0, "private": True},

    # ── Other dream companies on Workday (Tier 2) ──
    # BlackRock uses a custom portal (careers.blackrock.com), not standard Workday
    {"name": "BlackRock",       "ats": "playwright", "slug": "blackrock",                                                       "tier": 1},
    {"name": "Bank of America", "ats": "workday", "slug": "bankofamerica", "wd_instance": "wd5", "wd_board": "BofA_External",   "tier": 2},
    {"name": "Disney",          "ats": "workday", "slug": "disney",        "wd_instance": "wd5", "wd_board": "disneycareer",    "tier": 2},
    {"name": "Capital One",     "ats": "workday", "slug": "capitalone",    "wd_instance": "wd12", "wd_board": "Capital_One",     "tier": 2, "private": True},
    {"name": "Amex",            "ats": "workday", "slug": "aexp",          "wd_instance": "wd5", "wd_board": "amex-careers",    "tier": 2},
    {"name": "Target",          "ats": "workday", "slug": "target",        "wd_instance": "wd1", "wd_board": "TGT_External",    "tier": 3},
    {"name": "Deloitte",        "ats": "workday", "slug": "deloitte",      "wd_instance": "wd5", "wd_board": "DeloitteCareers", "tier": 3},

    # ── Workday expansion: coverage bumped from 9 to 15 companies ──
    # Picked Fortune 500 employers with active Data Engineering / ML hiring
    # that aren't already on the list under another ATS. URL format triples
    # below were sourced from each company's public careers portal. The
    # scraper handles 404s gracefully (logs a warning, moves on), so if any
    # of these slugs drift in the future the scrape run isn't impacted.
    {"name": "Adobe",           "ats": "workday", "slug": "adobe",         "wd_instance": "wd5", "wd_board": "external_experienced",       "tier": 2},
    {"name": "Cisco",           "ats": "workday", "slug": "cisco",         "wd_instance": "wd1", "wd_board": "Cisco_Career_Site",          "tier": 2},
    {"name": "Mastercard",      "ats": "workday", "slug": "mastercard",    "wd_instance": "wd1", "wd_board": "CorporateCareers",           "tier": 2},
    # disabled 2026-12-16 (Workday CXS answers HTTP 422): {"name": "Charles Schwab",  "ats": "workday", "slug": "schwab",        "wd_instance": "wd1", "wd_board": "myschwabcareerportal",       "tier": 2},
    {"name": "BNY Mellon",      "ats": "workday", "slug": "bnymellon",     "wd_instance": "wd1", "wd_board": "BNYM_Careers",               "tier": 3},
    # State Street's Workday board refuses this scraper, so it is not asked.
    # Its own careers site is read instead (the owner's decision, portals.md).
    {"name": "State Street",    "ats": "careers_page", "slug": "statestreet",                                                              "tier": 3, "private": True},

    # ── Quant firms not read through an API (listed for reference) ──
    # HRT:  https://www.hudsonrivertrading.com/careers/ — API read switched off pending a terms review
    # Two Sigma: https://careers.twosigma.com — no standard public API
    # NOTE: Monitor these manually or check LinkedIn for new postings
]

# Total companies
TOTAL_COMPANIES = len(COMPANIES)

# ── Title filters ──
RELEVANT_TITLE_KEYWORDS = [
    "data engineer", "data platform", "data infrastructure",
    "ml engineer", "machine learning engineer", "mlops",
    "analytics engineer", "ai engineer", "ai platform",
    "etl", "data pipeline", "data scientist",
    "software engineer, data", "backend engineer, data",
    "platform engineer", "infrastructure engineer",
    "devops", "sre", "site reliability",
    "big data", "data architect", "data ops",
    # Quant / HFT / systematic finance roles
    "quantitative researcher", "quant researcher", "quant developer",
    "quant analyst", "quant engineer", "quant strat", "quant strategist",
    "trading engineer", "systematic researcher", "research engineer",
    "financial engineer", "algorithmic trader", "electronic trading",
    "low latency engineer", "execution engineer",
]

EXCLUDE_TITLE_KEYWORDS = [
    # ── Non-technical / business roles ───────────────────────────────────────
    "recruiter", "talent acquisition", "sourcer",
    "sales", "account executive", "account manager", "business development",
    "marketing", "brand manager", "social media", "content writer", "copywriter",
    "legal", "counsel", "paralegal", "compliance officer",
    "customer success", "customer support", "customer service", "call center",
    "product manager", "product owner", "scrum master", "agile coach",
    "designer", "ux ", " ux", "ui ", " ui", "graphic design", "visual design",
    "office manager", "executive assistant", "administrative assistant",
    "receptionist", "coordinator",

    # ── Operations / field / trades ──────────────────────────────────────────
    "field operator", "field technician", "field service", "field inspector",
    "field representative", "field engineer",   # "field engineer" ≠ data
    "store manager", "general manager", "district manager",
    "operations manager",                        # kept "data operations" via RELEVANT
    "warehouse", "logistics", "supply chain", "procurement", "purchasing",
    "truck driver", "delivery driver", "driver",
    "electrician", "plumber", "carpenter", "hvac", "mechanic",
    "maintenance technician", "janitorial", "custodian",

    # ── Healthcare / medical ─────────────────────────────────────────────────
    "nurse", "physician", "doctor", "therapist", "pharmacist",
    "clinical", "medical assistant", "dental", "veterinar",
    "health coach", "physical therapy", "occupational therapy",

    # ── Finance non-technical ────────────────────────────────────────────────
    "financial advisor", "loan officer", "mortgage", "underwriter",
    "insurance agent", "tax preparer", "wealth manager",

    # ── HR / people ops ─────────────────────────────────────────────────────
    "hr manager", "human resources", "benefits coordinator",
    "payroll specialist", "hr business partner", "people partner",

    # ── Manual data entry / collection (not engineering) ────────────────────
    "data entry", "data collector", "data transcription", "data annotation",
    "data labeling", "data tagger",

    # ── Customer-facing / retail ─────────────────────────────────────────────
    "barista", "cashier", "retail associate", "server ",
    "bartender", "front desk",
]


def get_batch(cycle_number: int, batch_size: int = 0) -> list[dict]:
    """
    Smart batching: returns companies to scrape THIS cycle.

    - Tier 0 (Platinum): every cycle ($220K+ dream companies)
    - Tier 1: every cycle
    - Tier 2: every 2nd cycle
    - Tier 3: every 4th cycle

    If batch_size > 0, also splits within tiers for round-robin.
    """
    eligible = []
    for co in COMPANIES:
        tier = co.get("tier", 3)
        if tier in (0, 1):          # Platinum + Tier 1 — every cycle
            eligible.append(co)
        elif tier == 2 and cycle_number % 2 == 0:
            eligible.append(co)
        elif tier == 3 and cycle_number % 4 == 0:
            eligible.append(co)

    if batch_size > 0 and len(eligible) > batch_size:
        # Round-robin within eligible companies
        start = (cycle_number * batch_size) % len(eligible)
        return eligible[start:start + batch_size] + eligible[:max(0, start + batch_size - len(eligible))]

    return eligible
