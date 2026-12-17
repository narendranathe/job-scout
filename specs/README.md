# Engineering Memory

This file is the persistent project context for agents and maintainers.


## Repo Context Index

<!-- AUTO:REPO_CONTEXT_START -->
### Canonical Context Sources

- User-facing overview: `README.md`
- Engineering memory: `specs/README.md`
- Glossary: `UBIQUITOUS_LANGUAGE.md`
- Branch snapshot: `main`
- Last commit: `data: 170 jobs Â· Mar 05 23:24 UTC [skip ci]`

### Repo Summary

- Zero-cost, real-time job scraper + intelligent React dashboard built for data engineers and ML professionals. Monitors 130+ companies across 6 ATS platforms, sends dream-job alerts via Discord and Telegram (free forever), and builds a semantic memory of every resume version and company you've ever applied to. ┌─────────────────────────────────────────────────────┐
<!-- AUTO:REPO_CONTEXT_END -->

## Architecture and Design Constraints

- **Render free tier**: single gunicorn worker, no persistent disk beyond ephemeral container, sleeps after 15 min idle (mitigated by 14-min GitHub Actions keepalive).
- **SQLite WAL mode** for the jobs/applications DB — single-writer assumption holds. Background scrape thread + manual trigger share one DB via the orchestrator; concurrency guard prevents double-writers.
- **Zero new runtime deps** for the Manual Triggers sprint — `threading.RLock`, stdlib `shutil.disk_usage`, no SSE/WebSocket libraries.
- **All admin operations honor `API_SECRET` Bearer auth** — same pattern as `/api/scrape`. No new auth surface.
- **Non-goals**: mode picker in dashboard (always-fast), real `gh workflow run` integration (stays as external link), SSE streaming (polling at 1.5s is sufficient), splitting `server.py` into per-concern modules.

## Built So Far

**Discovery layer (live):**
- 130+ companies scraped across 6 ATS platforms (Greenhouse, Lever, Ashby, SmartRecruiters, BambooHR, Workday) every 5 min on Render + every 2 hr on GitHub Actions.
- Multi-signal relevance engine + TF-IDF resume booster + per-tier alert thresholds + Playwright extension for locked APIs.
- Discord + Telegram dream-job alerts (free forever).

**Manual Triggers Reliability Sprint — 2026-05-15 (PRD #18, all 6 children shipped):**
- **Thread-safe scrape status broker** (`core/scrape_status.py`) — singleton with `start/tick/finish/snapshot/is_running` + 10-min stale-run watchdog.
- **Consolidated `run_scrape()`** into `core/scrape_orchestrator.py` — single canonical signature `run_scrape(conn, *, mode='fast', status_broker=None)`. CLI and Flask server both import from here. `delay` moved from arg to `SCRAPE_DELAY` env var.
- **Live progress UI** — `GET /api/scrape/status` returns the broker snapshot; frontend polls every 1.5s; renders a progress bar with current company, X/Y companies, jobs found, ETA.
- **Concurrency guard** — `POST /api/scrape` returns `409` with snapshot if a scrape is already running. The 5-min cron thread also reports through the broker, so manual users see its progress in real time.
- **Admin Blueprint** (`routes/admin_routes.py`) with 5 endpoints, all under `/api/admin/`:
  - `GET /doctor` — 6-probe health-check (DB, scrapers, recent run, env, vault, disk).
  - `POST /purge-stale` — deletes inactive jobs older than N hours (default 96). 409 during active scrape.
  - `POST /clear-cache` — VACUUM the SQLite DB. 409 during active scrape.
  - `POST /reextract-skills` — re-runs skill extraction over `resume_versions` rows.
  - `POST /vault-reindex` — rebuilds the in-memory TF-IDF matrix from `resume_vault/text/`.
- **6-card Manual Triggers panel** in `frontend/src/App.jsx` Monitor tab — scrape + 5 admin ops + GitHub Actions link.
- **pytest coverage** — first real test suite in the repo: `test_scrape_status.py`, `test_scrape_orchestrator.py`, `test_admin_routes.py` (covering broker thread-safety, orchestrator regression, doctor aggregation, purge/clear-cache during scrape guard).

**Resume vault layer (live, ❌ no dashboard UI yet):**
- 95 PDF resume vault + filename parser (150+ naming patterns) + TF-IDF cosine-similarity engine.
- 8 vault endpoints under `/api/vault/`. Frontend integration deferred (see Open Issues).

**Direct Sourcing (2026-12-17, merged to `main` in PR #157):**
- `backend/direct/` pulls roles straight from employer ATS endpoints: collectors (Greenhouse, Lever, Ashby, BambooHR, Workday, Eightfold, Oracle HCM, sitemap + JSON-LD; SmartRecruiters is blocked by its robots.txt), stages (dedupe, knockouts, detail fetch, semantic, rerank), SQLite store (`roles`, `runs`), scheduler (digest, alarms, `.github/workflows/direct-sweep.yml`), MCP server plus human approval gate, eval kit, dashboard Coverage tab. Overview and runbook: `docs/direct-sourcing.md`; engineering contract: `backend/direct/CONTRACT.md`.
- Hard rules: the human submits (no submit/auto-fill code), no login-walled data and no bot-wall bypass, polite HTTP (robots, `Retry-After`, 1 req/s/host, honest generic user agent), open-source models only with visible degradation flags, candidate facts only in the gitignored `backend/direct/candidate.local.json`, lean Render runtime (optional deps in `backend/requirements-direct.txt`), offline tests.
- Verification at integration time: full backend suite green except the 4 known baseline failures, offline end-to-end smoke through every registered collector and all stages, `python -m direct eval` PASS, `npm run build` OK, `import direct` / `import server` work with `sqlite_vec`, `fastembed`, `mcp`, `ollama` blocked.

## Design Decisions

- **Broker as singleton, not request-scoped** — Render runs a single gunicorn worker; the background scrape thread and Flask handlers all share the same process. A module-level `broker = StatusBroker()` is the simplest correct shape. If we ever go multi-worker, we'd need to externalize state (Redis or DB column).
- **10-min watchdog inside `is_running()`** rather than a separate cleanup thread — keeps the broker fully synchronous and stdlib-only. Cost: an extra wall-clock check per `is_running()` call (negligible).
- **Polling over SSE** — 1.5s polling is cheap on Render's free tier and avoids the keepalive complexity of long-lived connections behind their proxy. Each `/api/scrape/status` call is <50ms.
- **`SCRAPE_DELAY` env var, not function arg** — eliminated the original bug (drift between CLI `delay` and server hardcoded `SCRAPE_DELAY`). One env var, one read path, one canonical signature.
- **Admin Blueprint mirrors `vault_routes.py`** — same pattern, same auth, same response JSON shape. New endpoints feel like the existing surface.
- **Destructive admin ops check `broker.is_running()` and return 409** — prevents `VACUUM`/`DELETE` lock contention with the scrape's `UPDATE` traffic. Non-destructive ops (re-extract, reindex) don't need the guard.
- **Self-critique gate on every PR** — 3 parallel Agent calls (Sanity / Production / Architecture) before commit. Caught real issues during the sprint (e.g., daemon thread leak, missing min() clamp). Repeated across all 6 children.

## What Worked

- **Vertical-slice decomposition** (PDD → `/prd-to-issues`) — 6 thin end-to-end slices on 2 parallel tracks beat 5 horizontal layers. Tracers (#19, #22) de-risked the architecture before fan-out (#20, #21, #23, #24) all merged with only additive `CHANGELOG.md` + `App.jsx` conflicts.
- **Parallel RemoteTrigger fleet** — two tracers fired simultaneously (#19 + #22), then four Wave-2 issues fanned out in parallel. Self-critique baked into each prompt prevented agents from shipping unreviewed code.
- **Conflict pattern was always additive** — every cross-PR conflict in this sprint was an "add a line to a Markdown list" or "add a new admin card to the same JSX panel". Resolving with `--force-with-lease` after each merge worked cleanly.
- **Test surface added per slice** — first pytest suite in the repo arrived as a side effect of the sprint, not as a separate "add tests" issue. Each child PR carried its own tests.

## What Failed or Was Reverted

- **PR #14 + #17 (relevance overhaul scoring + UI signals, 2026-05-15 earlier)** — auto-close trailers were missed, causing issues #7/#10/#11 to stay open after their PRs merged. **Lesson:** when bundling multiple issues in one PR, use the literal `Closes #N, Closes #M, Closes #O` syntax on separate lines in the PR body, not a single combined phrase. (Manually closed during cleanup.)
- **Force-push pre-action hook blocked the rebase workflow** initially during the Manual Triggers sprint. Resolved by user-authorized `--force-with-lease`. **Lesson:** for PR-branch rebases (own branches, no shared collaborators), `--force-with-lease` is the safe-force variant and should be allowlisted in the hook.

**Multi-User Auth + Company Priority + Search Autocomplete Sprint — 2026-06-24 (12 tasks, all shipped):**

- **Supabase hybrid auth** (`backend/middleware/supabase_auth.py`) — `require_auth` decorator: HS256 JWT verification against `SUPABASE_JWT_SECRET`. Existing `API_SECRET` Bearer path checked *first* so scrapers are unaffected. Sets `flask.g.user_id` (from JWT `sub` claim) and `flask.g.email`. `check_auth()` counterpart for `before_request` hooks.
- **Idempotent DB migration** (`backend/storage/migrate_add_user_id.py`) — adds `user_id TEXT NOT NULL DEFAULT 'legacy'` to `user_profile`, `applications`, `resume_versions`; adds `priority_companies`, `priority_mode`, `score_weights` TEXT columns to `user_profile`; creates `UNIQUE INDEX` on `user_profile(user_id)`. Each column addition guarded by `PRAGMA table_info` check — safe to re-run. Auto-runs at server startup via `server.py`.
- **Multi-user profile_manager** (`backend/storage/profile_manager.py`) — all 6 functions accept `user_id: str = "legacy"`; `get_profile` auto-creates row for new users; `priority_companies` and `score_weights` serialized as JSON strings in SQLite, deserialized on read.
- **Auth-scoped profile routes** (`backend/routes/profile_routes.py`) — `_profile_auth()` hybrid helper: tries JWT first (`flask.g.user_id`), falls back to legacy cookie/PIN for dev-mode. Both GET and POST handlers now scope by `user_id`.
- **Company request endpoint** (`backend/routes/company_request_routes.py`) — `POST /api/companies/request` files a GitHub Issue via `GITHUB_TOKEN` env var for unknown companies. Catches `HTTPError`, `URLError`, `OSError`.
- **Supabase frontend client** (`frontend/src/lib/supabase.js`) — singleton with `currentAccessToken` module-level var; updated on `onAuthStateChange`. `authHeaders()` in `api.js` now prefers JWT Bearer, falls back to legacy `vault_token`.
- **LoginPage** (`frontend/src/components/LoginPage.jsx`) — GitHub/Google OAuth + email magic link. `redirectTo = window.location.origin + '/job-scout/'`. Auth gate: App.jsx shows spinner during `authLoading`, renders LoginPage when `!user`.
- **ScoreWeightDials** (`frontend/src/components/ScoreWeightDials.jsx`) — 4 labeled range sliders (Skills 53%, Role Fit 25%, Logistics 22%, Company Tier 8%); live % display; stored and persisted but *not yet wired to scoring* (intentional deferral — see Open Issues).
- **CompanyPriorityPanel** (`frontend/src/components/CompanyPriorityPanel.jsx`) — @dnd-kit sortable list; Score Boost / Hard Sort mode toggle; "+ Add company" calls `POST /api/companies/request` for unknown companies; embeds ScoreWeightDials; debounced (300ms) save to `/api/profile`.
- **Priority scoring in App.jsx** — `getCompanyMultiplier` (rank1=×1.5 … rank6+=×1.05) and `getPriorityGroup` (0=first, 999=none) injected into `enriched` useMemo as `_boosted_score` and `_priority_group`. Both fj sort blocks check `_priority_group` before `_boosted_score`.
- **CompanyAutocomplete** (`frontend/src/components/CompanyAutocomplete.jsx`) — prefix matches first, then substring, sorted by `job_count` desc, max 8; avatar bubbles (deterministic color); tier badges; "+ Add to priority list" last row; ArrowDown/Up/Escape/Enter keyboard nav; outside-click close.
- **JobsTab integration** (`frontend/src/tabs/JobsTab.jsx`) — raw `<input>` replaced with `<CompanyAutocomplete>`; `<CompanyPriorityPanel>` added as first child of expanded filters section.

## Design Decisions

- **Broker as singleton, not request-scoped** — Render runs a single gunicorn worker; the background scrape thread and Flask handlers all share the same process. A module-level `broker = StatusBroker()` is the simplest correct shape. If we ever go multi-worker, we'd need to externalize state (Redis or DB column).
- **10-min watchdog inside `is_running()`** rather than a separate cleanup thread — keeps the broker fully synchronous and stdlib-only. Cost: an extra wall-clock check per `is_running()` call (negligible).
- **Polling over SSE** — 1.5s polling is cheap on Render's free tier and avoids the keepalive complexity of long-lived connections behind their proxy. Each `/api/scrape/status` call is <50ms.
- **`SCRAPE_DELAY` env var, not function arg** — eliminated the original bug (drift between CLI `delay` and server hardcoded `SCRAPE_DELAY`). One env var, one read path, one canonical signature.
- **Admin Blueprint mirrors `vault_routes.py`** — same pattern, same auth, same response JSON shape. New endpoints feel like the existing surface.
- **Destructive admin ops check `broker.is_running()` and return 409** — prevents `VACUUM`/`DELETE` lock contention with the scrape's `UPDATE` traffic. Non-destructive ops (re-extract, reindex) don't need the guard.
- **Self-critique gate on every PR** — 3 parallel Agent calls (Sanity / Production / Architecture) before commit. Caught real issues during the sprint (e.g., daemon thread leak, missing min() clamp). Repeated across all 6 children.
- **Supabase HS256 (not RS256/JWKS)** — Supabase supports both. HS256 with `SUPABASE_JWT_SECRET` is simpler (no HTTP call to Supabase on every request, no key rotation complexity). Acceptable for single-owner personal deploy; switch to JWKS if the app becomes multi-tenant with strict security requirements.
- **API_SECRET bearer path checked FIRST in require_auth** — scrapers call `/api/scrape` with `API_SECRET`. If JWT check ran first, scrapers would get 401 every time. Order: API_SECRET → JWT → 401.
- **user_id DEFAULT 'legacy' in SQLite** — backward-compat: existing rows (pre-migration) and any caller that doesn't provide auth gets `'legacy'`. Single-owner deployments work unchanged. Multi-user isolation is opt-in via Supabase login.
- **auth.js exports preserved, not replaced** — App.jsx imports `shouldShowLogin`, `deriveMode`, `setCsrf` from `auth.js`. If we had replaced the file, App.jsx would break. Solution: append `export { supabase } from './supabase'` at the end of the existing file without touching anything else.
- **Score weights deferred** — `scoreWeights` state is stored, displayed, and persisted to backend but has no effect on ranking. `getCompanyMultiplier` uses fixed rank-order multipliers (1.5→1.05). Wiring weights into a custom scoring formula is a future task once the UX is validated.
- **onOpenAddSearch stub** — the "+ Add company" button inside CompanyPriorityPanel fires `onOpenAddSearch(() => {})`. Companies can still be added via the autocomplete dropdown's "+ Add to priority list" row. The stub is intentional: the panel's internal add path includes the GitHub issue-filing flow; the autocomplete path is a quick-add that bypasses it. A proper modal connecting the two flows is deferred.

**Direct Sourcing design decisions (2026-12-17):**
- **Separate SQLite store (`direct.db`), not the legacy `jobscout.db`** — the legacy feed keeps its 500-row cap and schema; Direct Sourcing keeps every role. Only `api-data.json` gained an additive `total_active`.
- **`first_seen_at` is the freshness signal and is immutable** — enforced by a SQLite trigger, not application code, because aggregators' `posted_at` lags the employer. Because runner disks vanish, the DB is persisted with `actions/cache` plus an artifact fallback, and a missing restore raises a critical alarm rather than silently resetting freshness.
- **Knockouts run before any score threshold, and a knockout always has a reason** — a lane-title role is never dropped silently (an eval invariant), because thresholds tuned on aggregator text drop direct postings.
- **Refusals are statuses, not retries** — 401/403/429/challenge and robots refusals become `blocked` / `rate_limited` / `robots_disallowed` and the target is left alone (R2/R3). In-repo RFC 9309 robots matcher instead of `urllib.robotparser` (which ignores wildcards before Python 3.13).
- **Nine hard portals are documented, not scraped** — Amazon, Google, Meta, Apple, Uber, Tesla, Goldman Sachs, JPMorgan Chase and Citi report `restricted` / `unsupported` with the careers URL. Evidence: `backend/direct/docs/portals.md`.
- **Partial listings report `error`** — the foundation has no "ok but partial" status, and `reconcile_closed` only closes after `ok`, so a capped listing is reported as `error` to stop it closing roles beyond the cap (noisy but safe).
- **Human approval is code-enforced** — only `python -m direct approve` can mint a one-time code; the MCP server has no mint function (a test enforces it).
- **Private reasons** — `RERANK_*` and `DUP_APPLIED` reasons are marked `private: true` and dropped by every exporter.
- **`comp_currency` is an additive `roles` column** — added at integration so a thin re-collect cannot make a foreign-currency role look below the floor (golden case cmp-06; it had been an xfail).
- **Run flags in coverage** — `coverage.flags.run` exports scalar `ctx.run_flags` (`rerank=skipped`, `semantic_mode=lane_only`), so R4 degradation is visible in structured form.

## What Worked

- **Vertical-slice decomposition** (PDD → `/prd-to-issues`) — 6 thin end-to-end slices on 2 parallel tracks beat 5 horizontal layers. Tracers (#19, #22) de-risked the architecture before fan-out (#20, #21, #23, #24) all merged with only additive `CHANGELOG.md` + `App.jsx` conflicts.
- **Parallel RemoteTrigger fleet** — two tracers fired simultaneously (#19 + #22), then four Wave-2 issues fanned out in parallel. Self-critique baked into each prompt prevented agents from shipping unreviewed code.
- **Conflict pattern was always additive** — every cross-PR conflict in this sprint was an "add a line to a Markdown list" or "add a new admin card to the same JSX panel". Resolving with `--force-with-lease` after each merge worked cleanly.
- **Test surface added per slice** — first pytest suite in the repo arrived as a side effect of the sprint, not as a separate "add tests" issue. Each child PR carried its own tests.
- **Subagent-Driven Development for auth+priority sprint** — 12 tasks across 3 features, each dispatched as a fresh implementer subagent + task reviewer. The review loop caught 3 real issues before they reached the final review: missing `URLError/OSError` catch in company_request_routes, broad mock patch target in tests, and `priority_companies` return type mismatch (backend returns list; frontend must handle both list and JSON string).
- **Brief-file handoffs over context pasting** — each implementer got a self-contained brief file (exact code to write, exact line numbers to edit). No cross-task context pollution. The final 12-task branch had zero merge conflicts despite touching the same App.jsx and profile_routes.py across multiple tasks.

## What Failed or Was Reverted

- **PR #14 + #17 (relevance overhaul scoring + UI signals, 2026-05-15 earlier)** — auto-close trailers were missed, causing issues #7/#10/#11 to stay open after their PRs merged. **Lesson:** when bundling multiple issues in one PR, use the literal `Closes #N, Closes #M, Closes #O` syntax on separate lines in the PR body, not a single combined phrase. (Manually closed during cleanup.)
- **Force-push pre-action hook blocked the rebase workflow** initially during the Manual Triggers sprint. Resolved by user-authorized `--force-with-lease`. **Lesson:** for PR-branch rebases (own branches, no shared collaborators), `--force-with-lease` is the safe-force variant and should be allowlisted in the hook.
- **auth.js replace plan abandoned mid-task** — the original plan said to replace `auth.js` entirely with a Supabase-only version. Task 7 implementer caught that App.jsx imports `shouldShowLogin`, `deriveMode`, `setCsrf` from `auth.js` (line 28). Replacing the file would have silently broken App.jsx at runtime. **Lesson:** before replacing a module, always grep for all import sites across the codebase — not just the file being replaced.
- **GET /api/profile always returned "legacy" row** — the GET handler was calling `get_profile()` without extracting `user_id` from auth context. Writes went to the correct user row; reads always returned the shared `legacy` row. Every user who logged in would see the default state after every page refresh. Caught in the final whole-branch review (not in per-task review). Fixed in `ae57def`. **Lesson:** read paths need the same user-scoping audit as write paths — it's easy to add auth to POST but forget GET.
- **getSession() missing .catch()** — `supabase.auth.getSession().then(...)` had no `.catch()`. A missing `VITE_SUPABASE_URL` env var would cause the promise to reject and `setAuthLoading(false)` to never fire, showing a permanent spinner. Caught in final review. Fixed with `.catch(() => setAuthLoading(false))` in `ae57def`. **Lesson:** every `.then()` chain that gates UI state needs a `.catch()` to handle misconfiguration gracefully.

**Direct Sourcing: what failed or was reverted (2026-12-17):**
- **Run stopped for a usage limit mid-build** — the multi-agent run was paused, committed as a WIP checkpoint and resumed from its saved results rather than rebuilt. The temporary checkpoint files were removed once the build finished.
- **The reference implementation was unreachable** — the `apply-pipeline` repo (`target_companies.json`, `target_sweep.py`, `registry.json`) needs a GitHub Enterprise connection that the session lacked. Collectors were rebuilt from public ATS patterns, and the registry loader is tolerant and unverified.
- **Hard-coded endpoints rot silently** — the PRD listed 8 dead Greenhouse tokens; 33 were found, plus Walmart Workday (`wd1` -> `wd504`), Capital One (`wd1` -> `wd12`), Schwab (HTTP 422) and a PayPal Eightfold 403. They are fixed or disabled, and `tenant_migrated` / `token_404` alarms now exist.
- **SmartRecruiters collector shipped disabled** — `api.smartrecruiters.com/robots.txt` is `Disallow: /`, so its four targets report `robots_disallowed`.
- **Two stale tests assumed the old target set** — `test_foundation_config` expected every `playwright` company in `companies.py` to stay `playwright` (portals now override Microsoft, Morgan Stanley and the unsupported markers), and `tests/test_companies.py` had a closed list of Workday instances (`wd12`, `wd504` added).
- **`import server` side effect** — importing `server` creates `backend/jobscout.db` and logs "Background scraper enabled"; gitignored, but worth knowing when poisoning imports in a smoke test.

## Open Issues and Next Work

**Direct Sourcing (open, in priority order):**
- **Follow-up PRDs (filed 2026-12-17, built slice by slice on their own branches, audited by an independent reviewer, merged to `main`):**
  - **#158 honest scoring** — merged in PR #163. A title-only marker, a real-model check (`check-models`), `label` and `calibrate`. Open: tune the placeholder thresholds with 50 or more real labels, and run `check-models` where Ollama is installed.
  - **#159 safe real-profile mode** — merged in PR #165. Profile from a secret, private vs public export with a publication guard, encrypted state, `doctor`, `init`, `import-registry --dry-run`. Open: the first run on GitHub has not happened.
  - **#160 coverage breadth** — merged in PR #164. A `partial` status, an empty-board alarm, `verify-targets`, triage of the 28 Playwright targets, compliance drift, dated decisions for Taleo, iCIMS, SuccessFactors, Phenom and Radancy. Open: the owner reviews `access` and `tos` of the 12 new targets, and the Workday tenants still need a re-check.
  - **#161 foundation and MCP hardening** — merged in PR #162. `CollectContext` carries the candidate, per-call `max_attempts`, `delete_kv`, a stored lease length, reasons for every verdict, a savepoint per stage, a read-only database opener.
  - Owned elsewhere, do not duplicate: #134 (offline tests and PR CI), #135 (repo hygiene, including tracked `frontend/node_modules`), #156 (state restore for the legacy scraper).
  - Blocked on the owner, not on code: the real `candidate.local.json`, the real apply `registry.json` and Notion export, a review of the `access` / `tos` fields before enabling targets, and the first run of `direct-sweep.yml` on GitHub (the workflow has to exist on `main` before it can be dispatched).
- **Repo hygiene, not part of PR #157:** `frontend/node_modules` is tracked in git (5,024 files) and a Linux `npm install` rewrites 84 of them (Windows binaries deleted, `.bin` shims retyped). The PR does not include those changes. #135 covers untracking.
- **Create `backend/direct/candidate.local.json`** from `candidate.example.json`. Until then every sweep scores the placeholder profile, the digest withholds role listings and the `candidate_is_example` alarm is open. Nothing about the real profile has been exercised.
- **Workday roles are title-scored until detail fetch has run** — the Workday list endpoint has no description or compensation. `detail_fetch` fills them up to `DIRECT_DETAIL_FETCH_CAP` (150) per run and Workday often answers 429 from shared IPs, so many Workday roles get a title-only verdict first. Possible fix: persist `NormalizedRole.extra` (the CXS coordinates) so stored roles can be detail-fetched outside a sweep.
- **Hard portals that are unsupported** — Amazon, Google, Meta, Apple, Uber, Tesla, Goldman Sachs, JPMorgan Chase and Citi (see `backend/direct/docs/portals.md`). They need a human check of the careers page; flip a decision only in the gitignored `targets/local.json` after reading the terms. Oracle HCM has a collector but no enabled tenant. Seven enabled Workday tenants were carried over from `config/companies.py` and not live-verified (Workday answered 429).
- **The real apply `registry.json` format was unavailable** — the loader (`backend/direct/dedupe/loaders.py`) is tolerant (list, keyed, JSONL, several field spellings) but is verified only against synthetic fixtures. Run `python -m direct import-registry --registry <file>` on the real file and check the counts line.
- **Ollama rerank untested live** — Ollama is not installed in the build container and GitHub runners have none, so `rerank` has only run against a fake client. Pull `qwen2.5:7b`, run a sweep locally and check `flags.run.rerank == "ok"`.
- **Pages deploy does not consume the coverage export yet** — `direct-sweep.yml` uploads the `direct-coverage` artifact, but `scrape-and-deploy.yml` does not download it before `npm run build`, so the Coverage tab shows its "no coverage data" state in production until that is wired (the sample file is only used with `?coverage_sample=1`).
- **`scrape-and-deploy.yml` "Restore state" never restores** — being fixed for the legacy scraper by PR #156 (open). `direct-sweep.yml` has its own working pattern (`actions/cache/restore` plus `gh run download`).
- **Run the first Direct Sourcing workflow with the `bootstrap` input**, set `DIRECT_STATE_ARTIFACT=false` (and `DIRECT_COVERAGE_ARTIFACT=false`) before putting a real profile on the runner, and set the Discord/Telegram secrets if not already present.
- **Foundation follow-ups:** all but one were delivered by PR #162 and PR #164 (a `partial` status, a candidate in `CollectContext`, per-call `max_attempts`, a public `robots_allows()`, a stored lease length, `delete_kv`, reasons for UNSCORED roles, a savepoint per stage, a read-only opener). Still open: `NormalizedRole.extra` is not persisted; a stage that edits the shared role list in place and then crashes can drop roles from that run's counts; `python -m direct mcp` has no `--read-only` flag (the `DIRECT_MCP_READ_ONLY` environment variable switches it).
- **Pre-existing:** `backend/config/companies.py` still says "$220K+ verified comp" in its Platinum-tier comments (from before this work); consider rewording so a public file does not hint at a compensation target.

**Post-auth-priority-autocomplete sprint (open):**
- **Score weights not wired to scoring** — `scoreWeights` state is stored, persisted, and displayed via ScoreWeightDials but has no effect on `_boosted_score`. `getCompanyMultiplier` uses fixed rank multipliers. Wire `normalizeWeights` into a custom scoring formula or remove the sliders.
- **onOpenAddSearch stub** — the "+ Add company" button inside CompanyPriorityPanel fires `() => {}`. Build a modal/search overlay that opens CompanyAutocomplete in "add to priority" mode.
- **LinkedIn OAuth not configured** — LoginPage has a LinkedIn button but the Supabase provider is not enabled. Either enable it (requires LinkedIn Developer App) or remove the button.
- **No test coverage for SUPABASE_JWT_SECRET missing path** — `require_auth` returns 500 if `SUPABASE_JWT_SECRET` is not set. No test covers this branch.
- **vault_routes 500→401 masking** — when `SUPABASE_JWT_SECRET` is missing, `check_auth()` returns a 500 response but `vault_routes` before_request discards it and returns 401. Makes server misconfiguration invisible to the caller.

**Pre-existing open issues:**
- **#1** — `[Feature] Automatic application tracking via email parsing + extension events` (older backlog, separate sprint).
- **#2, #3, #4** — Older Relevance #1, #2, #3 issues (older work; verify if shipped, close if so).

**Recommended next priorities:**
1. **Wire score weights into scoring** — `normalizeWeights` is already defined; multiply each score component by the corresponding normalized weight before summing into `_display_score`.
2. **CompanyPriorityPanel add-company modal** — connect `onOpenAddSearch` to an overlay that uses CompanyAutocomplete; unify the two "add to priority" paths.
3. **AutoApply AI integration** — separate repo (`autoapply-ai`); see `CLAUDE.md` for the end-to-end vision.

## How To Work in This Repo

## How To Work in This Repo

- Read `README.md` first for user-facing behavior and contribution flow.
- Read this `specs/README.md` before implementation.
- Update this file before `compact` and at session end.

## Session Checkpoints

### 2026-12-13 · Documentation

The README now traces salary normalization and source retries to their implementations and tests. It distinguishes configured sources from live results and explains the single-worker constraint. No runtime behavior changed. The exported snapshot still needs an explicit distinction between failed and empty sources.

### 2026-12-17 · Direct Sourcing integrated

The foundation and all seven streams (ats-collectors, hard-portals, scoring, mcp-server, scheduler-alerts, eval-dedupe, dashboard-coverage) were built, audited and then integrated. Integrator work: shared-file requests applied (dead-slug fixes in `companies.py`, `total_active` in `export_data.py`, requirements, `CONTRACT.md`, CI steps), `comp_currency` persisted, coverage `flags.run` added, digest ordered by rerank fit, `docs/direct-sourcing.md`, this file, the CHANGELOG and a README pointer. Full backend suite, offline end-to-end smoke, `python -m direct eval`, frontend build and the blocked-optional-imports check were run (results in the integrator report, not repeated here). Not merged and no PR opened. The orchestrator commits. Open work is in `## Open Issues and Next Work` above; the checkpoint note in `docs/direct-sourcing/CHECKPOINT.md` and its restart script are build scaffolding and can be deleted once this is merged.

### 2026-12-17 · Direct Sourcing merged, follow-up builds paused

PR #157 (the finished Direct Sourcing build, one clean commit) was merged to `main`. Four follow-up PRDs were filed (#158 to #161) and are built slice by slice, test first, each on its own branch. The build was paused for a usage limit: #159 (`claude/direct-safe-profile-mode`, slices 1 to 3 of 6) and #158 (`claude/direct-honest-scoring`, slices 1 to 3 of 5 plus a work-in-progress slice 4) are pushed but not audited; #161 and #160 are not started; no follow-up PR exists yet. The restart note and a self-contained restart script are on the holder branch `claude/direct-followups-resume` (not a PR branch). The scheduled `direct-sweep.yml` has never run on GitHub: run it once with the `bootstrap` input before trusting it. The superseded working branch `claude/eloquent-carson-dotsu3` is deliberately kept; do not merge it. (The build was resumed and finished: see the next entry.)

### 2026-12-17 · Direct Sourcing follow-ups merged

All four follow-up PRDs are merged to `main`, in this order: #161 (PR #162), #158 (PR #163), #160 (PR #164), #159 (PR #165). Each was built test first, audited by a separate reviewer, repaired where the audit found a real bug, and rechecked before its PR was opened. Bugs found by audit and fixed: label undo could bring back an undone label and `lane_floor` was 0.0 on separable labels (#158); restoring state left a plain database in the staging directory (#159); `partial` was missing from the dashboard's failing set (#160, found by the recheck and fixed during the merge).

Checks on merged `main` (`799987a`): backend suite 2017 passed, 2 skipped, 4 failed. The same 4 fail on a clean checkout from before this work and are unrelated: `test_profile_default_resume.py::test_post_profile_correct_bearer_passes` and three in `test_roster_routes.py` (date and environment sensitive). `python -m direct doctor --ci` exits 0 and `python -m direct eval` passes on synthetic data. The frontend change since the last full build is one status-map entry; a full Vite build was not re-run because the tracked `node_modules` has no Linux rollup binary (see #135).

Not proven yet:
- `direct-sweep.yml` is disabled and has never run on GitHub. The cache and artifact restore with the new staging layout is tested only locally. To enable: set `DIRECT_STATE_PASSPHRASE` (and `DIRECT_CANDIDATE_JSON_B64` only if you want a real profile on the runner), run it once from the Actions tab with `bootstrap`, read the `doctor` step, then enable the schedule.
- No real candidate profile has been used anywhere. Thresholds (`pass 0.62`, `lane_floor 0.35`) are placeholders and the real bge-small cosines suggest they are misplaced: label 50 or more roles with `python -m direct label`, then run `calibrate`.
- Ollama rerank has only run against fakes (`check-models` reports it unusable here).
- The 12 targets added by #160 and 14 older ones are `enabled: true` with `tos: unreviewed`. Review `access` and `tos` and disable any you are not sure about. The 7 carried-over Workday tenants and 4 more answered 429 with a bot wall and are unverified; re-run `verify-targets --only workday` from another network or day.
- The first live probe sent 137 requests through the polite client during the build (budget 150).

Small follow-ups, none blocking: a `--read-only` flag on `mcp`; a `models.calibration` config key so a fitted cosine range can be applied; strip terminal escape codes in the label screen; a scheduled `verify-targets --robots-only` job; the 16-character passphrase minimum lives in `doctor` only; `doctor` prints the rerank model name into CI logs.

Branches: the four PR branches are kept on the remote, not deleted. `claude/direct-followups-resume` (restart scaffolding) and `claude/eloquent-carson-dotsu3` (the superseded working branch) are deliberately kept. Do not merge `claude/eloquent-carson-dotsu3`.
