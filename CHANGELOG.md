# Changelog

All notable changes to JobScout will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed - Dashboard works without configuration

- The dashboard no longer needs any `VITE_*` variable. Sign-in is optional and turns on only when both `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` are set; the API base defaults to the page's own origin (`VITE_API_URL`, or the saved setting, points elsewhere). `RENDER_API` and the built-in Render URL are gone; `apiBase()`, `apiUrl()` and `apiAvailable()` in `frontend/src/lib/api.js` replace them. `VITE_STATIC_MODE=1` turns the API off.
- The server settings panel is no longer a blocking first-run screen. It opens from the header Settings button and a blank URL means "this site".
- With no data from any source the page keeps its header and shows an empty state instead of setup instructions.
- The 30-day recency window is measured from the data's `exported_at`, so a saved data file still shows its postings.
- No third-party requests on page load: web fonts are not downloaded (installed Playfair Display and Source Sans 3 are used when present, system fonts otherwise) and company logos are letter tiles unless `VITE_REMOTE_LOGOS=1`.
- The Monitor tab's GitHub Actions card appears only when `VITE_REPO_URL` is set.
- `vite.config.js`: `base` comes from `VITE_BASE` (default `/`), and `npm run dev` proxies `/api` to `VITE_DEV_API` (default `http://127.0.0.1:8000`). The Pages deploy step sets `VITE_BASE=/job-scout/`.
- Frontend tests now run on vitest (`npm test`); the existing score-weights tests moved over unchanged.

### Fixed - The live server and dashboard report what is true

- Container start: gunicorn no longer runs with `--preload`. The scrape thread starts when `server.py` is imported, so under `--preload` it lived in the master process and never ran in the worker that serves requests (`/api/health` showed `total_cycles` 0). `backend/tests/test_dockerfile.py` pins this.
- `POST /api/applications` no longer returns 500 when it edits an existing row (it read a column it had not selected). `applied_at` is set when a row first becomes applied and kept after that. A POST without `status` keeps the stored status.
- `POST /api/vault/job-fit` now returns `combined_score` (60% skill match, 40% TF-IDF), so the per-card Resume Match chip no longer reads 0%. One function, `combined_fit_score`, owns the formula for both the chip and best-match ranking. The tokenizer trims a trailing `.` or `-`, so a sentence-final word such as `aws.` matches `aws`. The chip bands are now 60 and 40 percent (strong, moderate) because real scores rarely pass about 71 percent, and the tooltip says how many job skills the resume covers.
- CORS preflight answers allow `PATCH` and the `X-CSRF-Token` header on app, vault and admin routes (shared constants in `core/config.py`).
- The data export reports the real application status for each job (offer, interview, applied, saved, rejected, strongest first) instead of only applied and saved. The Jobs tab dims and sorts applied, interview and offer alike and shows a pill with the status.
- The dashboard keeps the static snapshot unless the live feed is newer and not smaller. The header badge shows Live or Static with the data age, a tooltip that says why, and a warning style when the data is older than three hours.
- The Pages dashboard can reach the API again, and data commits no longer wipe the free Render database. The Pages build now passes the repository variable `VITE_API_URL` to the dashboard (set it to the Render URL; empty means the page's own origin). Render redeployed on every push to main, including the bot's data commits, and each redeploy reset the SQLite database. `render.yaml` now has a build filter (`backend/**`, `Dockerfile`, `render.yaml`), the data commit message carries `[skip render]`, and `API_SECRET`, `OWNER_EMAIL` and `ALLOWED_ORIGINS` are declared without values so they are set in the Render dashboard. `backend/tests/test_render_config.py` pins this.

### Added — Direct Sourcing (2026-12-17)

A pipeline that pulls roles straight from employer ATS endpoints so new postings show up before aggregators list them: direct ATS APIs -> normalize -> dedupe -> knockout rules -> semantic score -> LLM rerank (top 30) -> new-PASS digest -> agent claim over MCP -> human approval. The human submits; nothing in it submits, auto-fills or posts an application. Overview: `docs/direct-sourcing.md`.

- `backend/direct/` (new package, `python -m direct <command>`): SQLite store (`roles`, `runs`; `first_seen_at` set once and enforced by a trigger), polite HTTP client (robots.txt, `Retry-After`, 1 req/s/host, 3 attempts, on-disk cache with conditional requests, generic user agent), per-target coverage statuses, offline test doubles. Contract: `backend/direct/CONTRACT.md`.
- Collectors: Greenhouse, Lever, Ashby, BambooHR, SmartRecruiters (disabled, blocked by its robots.txt), Workday (tenant-migration detection, per-run detail-fetch cap), Eightfold, Oracle HCM, sitemap + JSON-LD, and explicit `portal_unsupported` markers for nine employers that cannot be collected. Decisions and evidence: `backend/direct/docs/portals.md`.
- Stages: dedupe (apply `registry.json` and Notion snapshot), title and description knockouts (seniority band, location, sponsorship, clearance, hard-gap and never-claim skills, compensation floor only when disclosed), semantic score (bge-small-en-v1.5 via fastembed, sqlite-vec), rerank (Qwen2.5 / Llama3.1 on Ollama). Every model-dependent part degrades with a visible flag in run coverage.
- Scheduler and alerts: `python -m direct digest` (new-PASS digest, heartbeat once per UTC day, marked digested only after delivery), `python -m direct alarms` (new / reminder / resolved), `.github/workflows/direct-sweep.yml` (4 runs a day, state kept with `actions/cache` plus an artifact fallback, offline eval gate, coverage export).
- MCP server (`python -m direct mcp`) and human approval gate (`python -m direct approve`): only the human CLI can mint a one-time approval code.
- Eval kit (`python -m direct eval`): synthetic golden set, per-rule precision/recall, invariants (first_seen_at immutable, lane-title roles never dropped silently, thin re-collect keeps verdicts, dedupe hides but never deletes).
- Dashboard: new Coverage tab (`frontend/src/tabs/CoverageTab.jsx`), `python -m direct export-coverage`, `GET /api/direct/coverage` and `GET /api/direct/roles`.
- `api-data.json` gains a top-level `total_active` (count of all active jobs). The 500-row feed cap and every existing field are unchanged.
- Candidate facts live only in the gitignored `backend/direct/candidate.local.json` (placeholder: `candidate.example.json`). Optional dependencies are in `backend/requirements-direct.txt` and imported lazily; `backend/requirements.txt` is unchanged.

### Fixed
- Company registry (`backend/config/companies.py`): 33 dead Greenhouse board tokens (404) corrected, moved to the right ATS (Notion, Zapier, Cohere, Vanta, Amplitude and others to Ashby; CrowdStrike, Snap to Workday) or disabled with a comment; Capital One Workday instance `wd12`; Walmart Workday instance `wd504` (the old host answers 422); CoreWeave and Adyen added.
- `roles.comp_currency` is now persisted with the compensation figures, so a list endpoint that omits comp can no longer make a foreign-currency role look like it is below the candidate's floor.

### Added — Direct Sourcing follow-ups (2026-12-17)

Four follow-up PRDs to the Direct Sourcing pipeline, each built test first and independently audited before merging (PRs #162 to #165). Overview and open items: `docs/direct-sourcing.md` and `specs/README.md`.

- **Honest scoring (#158):** a role scored without a description carries `SEM_TITLE_ONLY` through the digest, MCP tools and export; detail fetch spends its per-run cap on lane-title roles first; `python -m direct check-models` exercises the real embedder and rerank paths; `label` and `calibrate` fit `pass` and `lane_floor` from the owner's labels (kept in the gitignored `labels.local.jsonl`). `backend/pytest.ini` registers the `real_models` marker.
- **Safe real-profile mode (#159):** a public export mode and a publication guard; the candidate profile can come from the `DIRECT_CANDIDATE_JSON_B64` secret; persisted state is encrypted with `DIRECT_STATE_PASSPHRASE` or switched off with a `state_unprotected` alarm; `python -m direct doctor`, `init` and `import-registry --dry-run`; `direct-sweep.yml` wired to all of it. `.gitignore` ignores `backend/direct/*.local.*`, `.direct-staging/` and `.direct-state/`.
- **Coverage breadth (#160):** a `partial` coverage status and an empty-board alarm; `python -m direct verify-targets --budget N` with dated results in `backend/direct/targets/verified.json`; the 28 Playwright targets triaged (12 now collectable, 16 listed as unsupported with reasons); robots.txt drift and terms-review alarms; dated decisions for five ATS vendors, no new collectors.
- **Foundation and MCP hardening (#161):** the candidate in `CollectContext`; per-call `max_attempts` and a public `robots_allows`; `roles.claim_ttl_minutes` (schema version 2, migration tested); reasons stored for every verdict; each pipeline stage runs in a savepoint; a read-only database opener and a split MCP deployment (`DIRECT_MCP_READ_ONLY`).

`direct-sweep.yml` is still disabled and has never run on GitHub. Run it once with the `bootstrap` input before enabling the schedule.

### Added — Multi-User Auth + Company Priority + Search Autocomplete (2026-06-24)

**Multi-user Supabase auth:**
- `backend/middleware/supabase_auth.py` — `require_auth` Flask decorator: HS256 JWT verification against `SUPABASE_JWT_SECRET`; existing `API_SECRET` scraper bearer path preserved and checked first; sets `flask.g.user_id` and `flask.g.email`.
- `backend/storage/migrate_add_user_id.py` — idempotent SQLite migration: `user_id TEXT NOT NULL DEFAULT 'legacy'` added to `user_profile`, `applications`, `resume_versions`; `priority_companies`, `priority_mode`, `score_weights` columns added to `user_profile`; UNIQUE INDEX on `user_profile(user_id)`. Auto-runs on server startup.
- `backend/storage/profile_manager.py` — all 6 functions now accept `user_id: str = "legacy"`; auto-creates row for new users; priority fields serialized/deserialized as JSON.
- `backend/routes/profile_routes.py` — `_profile_auth()` hybrid helper (JWT first, legacy cookie/PIN fallback); both GET and POST scope by `user_id`.
- `backend/routes/company_request_routes.py` — `POST /api/companies/request` files GitHub Issues via `GITHUB_TOKEN` for unknown company additions.
- `frontend/src/lib/supabase.js` — Supabase client singleton with `currentAccessToken` module-level var.
- `frontend/src/lib/api.js` — `authHeaders()` prefers Supabase JWT Bearer, falls back to legacy `vault_token`.
- `frontend/src/components/LoginPage.jsx` — GitHub + Google OAuth + email magic link; redirects to `/job-scout/` on success.
- App.jsx auth gate: shows spinner during session load, renders LoginPage when `!user`.

**Company priority panel:**
- `frontend/src/components/ScoreWeightDials.jsx` — 4 labeled range sliders (Skills, Role Fit, Logistics, Company Tier); live % share display; persisted to profile.
- `frontend/src/components/CompanyPriorityPanel.jsx` — @dnd-kit drag-to-reorder list; Score Boost / Hard Sort mode toggle; GitHub Issue auto-filing for unknown companies; embeds ScoreWeightDials; 300ms debounced save.
- App.jsx priority scoring: `_boosted_score` (rank multipliers ×1.5→×1.05) and `_priority_group` (0=first, 999=none) injected into `enriched` useMemo; both `fj` sort blocks use `_priority_group` first, then `_boosted_score`.

**Search autocomplete:**
- `frontend/src/components/CompanyAutocomplete.jsx` — prefix+substring ranked suggestions (max 8), avatar bubbles, tier badges, "+ Add to priority list" last row, keyboard nav (Arrow/Enter/Escape), outside-click close.
- `frontend/src/tabs/JobsTab.jsx` — raw `<input>` replaced with CompanyAutocomplete; CompanyPriorityPanel added as first child of expanded filters section.

### Fixed
- `getSession()` missing `.catch()` — permanent spinner on missing Supabase env vars. Added `.catch(() => setAuthLoading(false))`.
- `GET /api/profile` always returned the `'legacy'` row regardless of logged-in user. GET handler now calls `_profile_auth()` and passes `user_id` to `get_profile()`.

### Added — Manual Triggers Reliability Sprint (2026-05-15)
- POST /api/admin/purge-stale and POST /api/admin/clear-cache destructive admin endpoints with scrape-in-progress guard (#23).
- POST /api/admin/reextract-skills and POST /api/admin/vault-reindex non-destructive admin endpoints (#24).
- Concurrency guard on POST /api/scrape (returns 409 when scrape active) + progress-bar UI + background scrape thread reports via shared broker (#20).
- Admin Blueprint scaffold (routes/admin_routes.py) + GET /api/admin/doctor health-check endpoint with 6 probes (#22).
- Thread-safe scrape status broker (`core/scrape_status.py`) and `GET /api/scrape/status` endpoint for live progress polling (#19).
- Dashboard Monitor tab now shows live per-company scrape progress (current company, completed/total, jobs found, ETA) while a scrape is running (#19).

### Changed
- Consolidated `run_scrape()` from main.py + server.py into single `core/scrape_orchestrator.py` (#21). `delay` is now read from `SCRAPE_DELAY` env var; `--delay` CLI flag preserved as alias.

### Fixed
- `run_scrape()` TypeError on `POST /api/scrape` — caller signature aligned (#19).
