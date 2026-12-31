# JobScout project context

Last updated: 2026-12-31. Read this first in any new working session. It is the saved memory of the project: what it is, how it runs, what changed, what is still open, and the rules for changing it. Facts here were checked against the code and the live services on the date above; check the code before relying on a detail that may have moved.

## What JobScout is

A free, one-owner job hunt tool for a data or machine learning engineer. Goals, in order:

1. **Discover**: scrape about 150 company career pages (Greenhouse, Lever, Ashby, SmartRecruiters, BambooHR, Workday, plus browser targets) and keep postings fresh.
2. **Score**: rate each job against the owner's profile and resume. The dashboard has four sliders (Skills, Role Fit, Logistics, Company Tier) that re-weight the stored score.
3. **Match**: pick the best of about 95 tailored resume PDFs for a job (the resume vault, TF-IDF plus skill match).
4. **Alert**: Discord or Telegram message when a dream company posts a matching role.
5. **Track**: application status and history per company.
6. **Apply**: a separate project (AutoApply) is planned; nothing in this repo does it yet.

Success looks like this: open the dashboard, see fresh relevant jobs in under a minute, know which resume to send, apply, and never lose track. It must stay free, reliable and private. A larger "v4" rewrite (type a career, search every stored posting) is planned in the open issues #133 to #155 and is mostly not built.

## How it runs

| Part | Where | Notes |
| --- | --- | --- |
| Dashboard | GitHub Pages, https://narendranathe.github.io/job-scout/ | React and Vite, built by the "Full Sweep & Deploy" workflow. Shows jobs from a static snapshot (`frontend/public/api-data.json`) and from the API when it is newer and not smaller. |
| API | Render free web service `jobscout-api`, https://jobscout-api-lasz.onrender.com | Flask and gunicorn, one worker, SQLite. Blueprint managed from `render.yaml`. Auto-deploys on commit, filtered to `backend/`, `Dockerfile` and `render.yaml`. |
| Scheduled scrape | GitHub Actions, `scrape-and-deploy.yml` | Runs every two hours except quiet hours, on push to backend or frontend, and by hand. Restores the database from the newest earlier run, scrapes, checks the feed (`check_feed_health.sh`), saves state, commits the feed, deploys Pages. |
| Other workflows | `ci.yml` (tests on every PR), `direct-sweep.yml` (Direct Sourcing), `role-radar*.yml`, `prefix-cache.yml` | The last three are the owner's side projects. |
| Direct Sourcing | `backend/direct/`, `docs/direct-sourcing.md` | A newer, stricter collector with per-target coverage status. Experimental. |

Free-tier limits that matter: the Render instance spins down after about 15 minutes idle and keeps its database only until the next restart or deploy. Treat the API's data as a cache. The browser's own storage and the committed feed are the safe copies. Supabase free projects pause after a week of inactivity.

## Who can call the API

One owner gate (`require_owner` in `backend/routes/_auth.py`) guards every route that touches personal data: applications, resume versions, the resume vault, profile and PIN, scrape, admin, company requests. It accepts `Authorization: Bearer <API_SECRET>`, a signed session cookie with a CSRF header, or a Supabase login whose email is in `OWNER_EMAIL`. Public on purpose: `/ping`, `/`, `/api/health`, `/api/stats`, `/api/data`, `/api/direct/*`, the roster routes, `/api/login`, `/api/logout`, `/api/vault/parse-filename`. `backend/tests/test_route_inventory.py` fails if any other route answers an anonymous request.

`ALLOWED_ORIGINS` is enforced inside the gate for Bearer requests that carry a browser origin. The plain `Access-Control-Allow-Origin: *` header on the response is not the protection.

The dashboard sends the saved API token (browser storage key `vault_token`, set in the Settings panel) or the Supabase login token on every gated call.

## Settings by name (never write values in the repo)

- **Render, Environment tab:** `DB_PATH`, `FAST_INTERVAL`, `SCRAPE_DELAY`, `DREAM_COMPANIES`, `DREAM_ROLE_KEYWORDS`, `GITHUB_TOKEN` (files company-request issues; keep it limited to Issues on this repo), `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_JWT_SECRET`, `API_SECRET`, `OWNER_EMAIL`, `ALLOWED_ORIGINS`. Not set yet: `DISCORD_WEBHOOK_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `VAULT_OWNER_PREFIX`, `VAULT_NAME_PREFIXES`.
- **GitHub, repository variable:** `VITE_API_URL` (the Render URL; the Pages build reads it). Set on 2026-12-23. The published dashboard now knows where the API is.
- **GitHub, repository secrets:** `RENDER_URL` (unused). `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` were deleted on 2026-12-23, so the Pages build has no sign-in screen and opens straight to the jobs. Add them back only if Supabase sign-in is wanted again.
- **Supabase:** the project was paused and was restored on 2026-12-23. The backend uses it for the `resumes` storage bucket (PDF backup). Free projects pause again after about a week with no activity. Turn off new sign-ups in its Authentication settings.

## Rules for changing the code

- Backend: `cd backend && python -m pytest` (about 2,300 tests, under a minute, fully offline; `tests/conftest.py` blocks the network and scrubs secrets). Use a virtualenv; the system Python may lack packages.
- Frontend: `cd frontend && npm ci && npm test && npm run build`. `node_modules` is not tracked. CI uses Node 20.
- `backend/tests/test_repo_hygiene.py` fails on emoji, personal names in `backend/` or `frontend/src/`, references to local tool files, and issue-number process labels in source. `test_owner_neutral.py` keeps owner-specific names out of code; the vault filename prefix comes from `VAULT_OWNER_PREFIX` and `VAULT_NAME_PREFIXES`.
- Work in a branch, open a PR, wait for the CI jobs (backend 3.11, backend 3.13, frontend), merge with a merge commit, then check the next scheduled run. A failed or partial fetch must never count as an empty board (see `backend/core/scrape_orchestrator.py`).
- Writing style the owner wants in prose and docs: plain, simple words; no filler or stock phrases.
- A `data:` commit from the bot lands every few hours. It carries `[skip render]` so Render does not redeploy and wipe its database.

## What was done (newest first)

- 2026-12-31, PR #228 (PRD #227): private companies. `private: True` in `backend/config/companies.py`; read only where `COLLECT_PRIVATE` is on (Render, or a local run), never in GitHub Actions; served by the owner-only `GET /api/private/jobs`; left out of every public output, and purged from the public run's database. Sites that bar automated access or refuse the scraper are not to get new readers.
- 2026-12-30, PRs #221, #223, #225: processing per scrape cycle cut by about 80% (benchmark in `backend/tools/bench_cycle.py`; the live API cycle went from about 9.3 to 6.3 minutes); Snowflake, Salesforce, Fivetran (dbt Labs) and Prefect (Dagster) repointed; a career-page reader (`backend/scrapers/career_pages.py`, `TEXT_NOT_PUBLISHED` keeps its text out of the feed) collects Optiver, 50 new pages per run; first run 895 jobs from 72 companies.
- 2026-12-30, PRs #205 to #217: score panel now shows the scorer's own parts (schema version 4); scheduled Discord alerts (secret `DISCORD_WEBHOOK_URL`, optional `ALERT_OPTIONS`, optional variables `DREAM_COMPANIES` and `DREAM_ROLE_KEYWORDS`); "Hide no-sponsorship jobs" switch with one detector in `backend/core/sponsorship.py`; add-company button and priority list kept in the browser; corpus export and import library (`backend/storage/corpus.py`) and a command line (`backend/cli.py`); Clear DB Cache reports real sizes; Role Radar skips unapproved boards (both its host lists must agree); scrape job limit 25 minutes.
- 2026-12-29, PR #196: ten companies moved from browser pages to public job-board APIs (OpenAI, Ramp, DoorDash, Wiz, Jane Street, AQR, Jump, IMC, Bridgewater, Flow Traders); the feed cap went from 500 to 1000 (`FEED_LIMIT` in `backend/export_data.py`) by the owner's choice. First scheduled run: 682 to 876 active jobs, all listed, 70 companies, feed 6.6 MB. Jane Street and Bridgewater are read but nothing reaches the score threshold. Role Radar reads at most 15 MB of the feed.
- 2026-12-29, PR #195: the public feed (API and static file) carries no application data; the dashboard derives job status from the owner's own tracker rows, matching by id then content hash. Confirmed on the live API and site.
- 2026-12-29, PR #194 (another session): v4 groundwork for #139 to #141 (shared contracts, versioned migrations, taxonomy, safe search queries).
- 2026-12-23, PRs #188 and #189: the Pages deploy retries once after the transient "Fetching artifact metadata failed" error (it did so on its first real run and recovered), and the bot's data commit is rebased onto main before the push. The Jobs tab has a "New since last visit (N)" chip (a visit ends after 30 minutes of no activity; the baseline is the end of the previous visit; hidden on a first visit or when N is 0), and the theme (system default until toggled), sort order and last tab (URL hash) are remembered. Filters and search are deliberately not remembered. Checked live in a headless browser.
- 2026-12-23, PRs #181, #190 and #191: Direct Sourcing follow-ups. `calibrate --target-pass-count N` chooses the PASS cut-off without labels; `--write` refuses on warnings unless `--force`; sweep progress lines on stderr; `init` asks for the resume text path; `doctor` is clearer and never prints the rerank model name; saved state is always encrypted when a usable passphrase is set, and a real-profile run no longer uploads the state artifact by default; the direct tests ignore a developer's real profile. Each branch was built test first, audited independently and checked by CI before merging.
- 2026-12-23, PR #186: the tracker restores itself. `POST /api/applications/import` (owner gate, one transaction, newer `updated_at` wins, original dates kept); after a successful list the dashboard sends back local rows the server lacks, once per page load; the load-time merge now keeps the newer row; Tracker tab has Export backup, Export CSV and Import backup (the two exports show only when there is at least one job). Checked live in a headless browser. Pipeline board may show the pre-restore list until reload; a job removed on another device stays in a browser that still has it.
- 2026-12-23: Render API ran about 16 hours with no restart across several bot data commits, so the build filter and `[skip render]` work. `VITE_API_URL` created, Supabase build secrets removed, Supabase restored, Pages rebuilt by hand; live dashboard confirmed to open to 500 jobs with no login.
- 2026-12-22, PRs #182 and #183: owner gate on all personal-data routes; Pages build reads `VITE_API_URL`; Render build filter and `[skip render]` on data commits; dashboard sends credentials and shows save failures.
- 2026-12-18 to 12-21, PRs #177 to #181: removed `--preload` so the live scrape thread runs; fixed the 500 when editing an application; Resume Match chip returns real scores; CORS allows PATCH and the CSRF header; export carries real application status; the dashboard keeps the fuller, newer feed and shows its age; failed or partial fetches no longer close real postings; feed health check refuses a feed that shrank more than 25%.
- 2026-12-17 to 12-18, PRs #168 to #176: pagination fixes, JWT-secret tests, state restore across scheduled runs, offline test harness with CI, Tune sliders wired into ranking, platinum jobs ranked by score, repo hygiene and MIT license, scrapers that raise on failure, frontend without a login wall (vitest), owner-neutral defaults.
- Before that: Direct Sourcing foundation, honest scoring, safe real-profile mode and coverage breadth (PRs #162 to #166, #180, #181).

## Open work, in rough order

Not pursued on purpose: a limit on PIN tries (research found it not worth it alone). Do not set a PIN on the live server: the PIN screen would block the published dashboard.

0. Direct Sourcing, owner side (nothing in the repo blocks these): run a sweep, then `python -m direct calibrate --target-pass-count N` and `--write` once the report has no warnings, then re-sweep and look at a dry-run digest. Read the Terms pages of the 11 enabled targets that are still `unreviewed` (the record says which; unreadable pages were not stamped). The `direct-sweep.yml` workflow is disabled on purpose; turn it on only after the first-run steps in `docs/direct-sourcing.md`.
1. Waiting on the owner: PR #222 (match skills as whole words; 54 jobs drop off the list, 4 join; report in the PR). Whether to remove the readers that still try about 28 sites whose terms or refusals do not allow it (only 1 published job came from them; the evidence is in PR #228's review). Whether to add Rippling (needs a new reader and its terms were not read). Optional: search links in the dashboard for companies that are not collected.
2. The feed lists up to 1000 jobs. If active jobs pass that, or the file nears 15 MB, split descriptions out of the list. Companies still not collected are listed in `backend/scrapers/playwright_scraper.py` (`NOT_COLLECTED`), for example Uber, Snowflake, Microsoft and Salesforce.
3. Per-company coverage on the Companies tab and a "check manually" row for sites that cannot be scraped (most quant firm career pages return nothing).
4. One-click "apply with top resume" that records the resume used; merge the Tracker and Pipeline tabs.
5. A durable home for the vault PDFs: the Supabase `resumes` bucket has backup code and the project is restored, but nothing calls the backup on a schedule. Free Supabase projects pause after about a week idle.
6. Speed: most of the scheduled scrape is now browser pages that find nothing (some take about 100 seconds each on three timeouts). Dropping them or changing the retries needs the owner's decision.
7. Rest of #143 (publishing, lite file, sponsorship value in the snapshot) and #148 (`serve`, profile commands), then the other v4 issues (#142, #146, #149 to #155). #149, #152, #153 and #154 should be split first.
8. Open question for the owner: should the sponsorship switch also hide postings that require citizenship or a clearance (about 41 today)?

Known noise: the scrape step warns that many companies "could not be read in full" on most runs. About 20 of 24 browser targets find no postings, and Workday returns 429 from GitHub's shared addresses. It is only a warning.

## Loading this file in a Claude Code CLI session

Claude Code reads a project instructions file by name. The repo keeps that file out of git on purpose, so make a local one that points here:

```bash
NAME="CLAUDE"; printf '@docs/PROJECT_CONTEXT.md\n' > "$NAME.md"; echo "$NAME.md" >> .git/info/exclude
```

Cloud sessions and other tools that do not read that file should be told: "Read docs/PROJECT_CONTEXT.md first."
