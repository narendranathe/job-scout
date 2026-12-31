# JobScout

[![CI status](https://github.com/narendranathe/job-scout/actions/workflows/scrape-and-deploy.yml/badge.svg)](https://github.com/narendranathe/job-scout/actions/workflows/scrape-and-deploy.yml)

**[View the live dashboard](https://narendranathe.github.io/job-scout/)**

I built JobScout to bring job listings from six different applicant tracking systems into one searchable view. The hard part is keeping the data meaningful when each source can change its format or fail on its own.

[Case study](https://narendranathe.github.io/jobscout.html) · [Ingestion loop](backend/core/scrape_orchestrator.py) · [Parser tests](backend/tests/test_utils.py) · [Run locally](#run-it)

## [Can a job search reuse prompt work?](projects/prefix-cache/)

Nine archived listings, 27 requests and two dispatch orders. Grouping similar tasks reduced K/V projections by 44.14% in a small offline attention model. All 27 outputs matched the uncached run.

Run `node projects/prefix-cache/replay.mjs` from the repository root with Node 20+.

[Project and tests](projects/prefix-cache/) · [Example output](projects/prefix-cache/example.json) · [Portfolio case study](https://narendranathe.github.io/case-studies/#kv) · [Interactive demo](https://narendranathe.github.io/lab/#kv) · [Watch MP4](https://narendranathe.github.io/static/demos/kv.mp4)

## Two ways a feed can mislead you

**A valid number in the wrong field.** One test listing offers a $300,000 to $500,000 equity grant and a $180,000 to $220,000 base salary. The parser looks at the words around each amount and skips the grant. It also handles hourly pay, short forms such as $180K and listings without base pay.

**A failed request that looks like an empty feed.** Each adapter gets up to three attempts and waits as long as a rate-limited server asks (the `Retry-After` header, up to 10 seconds). If every attempt fails, or the adapter could read only part of the board, the run counts the company as an error and leaves its existing jobs alone: they are not counted as missing, and the 96 hour rule does not close them. Only a board read in full can retire a posting. Jobs that a partial read did see are still saved.

The scheduled workflow adds two checks before it commits the feed. It warns when more than 10 companies failed in a run, and it stops, before the commit and the deploy, when active jobs or companies fell by more than 25% against the committed feed. On a manual run, tick `force_commit` to accept a drop that is real. The checks live in [check_feed_health.sh](.github/scripts/check_feed_health.sh). The Pages deploy is tried a second time after 45 seconds when GitHub's own API fails the first try, and the feed commit is rebased onto main before it is pushed.

## How the system runs

| Decision | Benefit | Limit |
| --- | --- | --- |
| One [ingestion function](backend/core/scrape_orchestrator.py) for the CLI and Flask | Scheduled runs and manual requests share normalization and persistence logic. | Progress reporting depends on whether the caller supplies a broker. |
| SQLite with write-ahead logging | Keeps local setup small and lets readers work during a write. | Only one writer can commit at a time. |
| One [progress broker](backend/core/scrape_status.py) in the web process | Scheduled and manual work share status. Maintenance can defer conflicting writes. | Multiple workers would need shared coordination. |
| Scheduled [GitHub Actions export](.github/workflows/scrape-and-deploy.yml) | The React dashboard can display a snapshot when the API is unavailable. | Its freshness depends on the last completed export. |

The Flask scheduler prioritizes selected companies for more frequent checks. The GitHub Actions workflow runs on its own schedule. A company in the [configuration](backend/config/companies.py) tells you which sources the service can attempt. Live coverage varies by run.

## What changed after review

- A profile update could save correctly and still look lost on refresh because the read path returned a shared default. The lesson was to test a write followed by a fresh read under the same user.
- I moved the CLI and server onto one ingestion function so their delay settings could no longer drift apart.
- The dashboard can store score weights, but the ranking code still uses fixed multipliers. Treat the controls as saved preferences until the scorer reads them.

## Adding a source

Adapters cover Greenhouse, Ashby, Workday, Lever, SmartRecruiters, BambooHR and Eightfold. Start with an existing entry for the same platform. Workday also requires the instance and board path. Check the [normalization utilities](backend/scrapers/utils.py) and [orchestration tests](backend/tests/test_scrape_orchestrator.py) before adding a source-specific rule.

Optiver has no job-board API, so the full sweep reads its public career pages, within the rules recorded in [portals.md](backend/direct/docs/portals.md). Their posting text is used for scoring but left out of the public feed, so the dashboard shows the title and a link without a description.

**Private companies.** Some career sites allow their job lists to be read but restrict republishing them. Those companies are marked `"private": True` in the [configuration](backend/config/companies.py): Microsoft, Morgan Stanley, D.E. Shaw, State Street, Salesforce, Capital One, Snowflake and Google. They are read only where `COLLECT_PRIVATE=1` is set, which `render.yaml` does for the API and the scheduled GitHub workflow never does. The API reads them on a slow loop of its own (every `PRIVATE_INTERVAL` seconds, 6 hours by default). Their postings are in no public feed, count or snapshot. Only `GET /api/private/jobs` serves them, to the owner, so the dashboard shows them, marked "Private", once your API token is saved in its settings. They are listed by job title, whatever their score. Locally, run `COLLECT_PRIVATE=1 python main.py`. Google is read from a browser page, so it also needs `SCRAPE_BROWSER=1` and Chromium, which the Render image does not have. Sites that bar automated access are not made private; see [portals.md](backend/direct/docs/portals.md).

## Direct sourcing

Alongside the aggregator-style scraper there is a second pipeline, `backend/direct/`, that reads roles straight from employer ATS endpoints so new postings show up before aggregators list them. It keeps every role in its own SQLite store, scores them against a private candidate profile (knockout rules first, then embeddings, then an optional local LLM rerank), sends a new-PASS digest four times a day and exposes an MCP server plus a human approval gate. It never submits an application: the human does. Candidate-specific facts live only in the gitignored `backend/direct/candidate.local.json`.

```bash
cd backend
pip install -r requirements.txt -r requirements-direct.txt   # optional dependencies
python -m direct --help
python -m direct sweep --dry-run --mode fast
python -m direct eval
```

Setup, the stage order, coverage statuses and the GitHub Actions workflow are in [docs/direct-sourcing.md](docs/direct-sourcing.md).

## Run it

```bash
cd backend
pip install -r requirements.txt
python main.py --fast    # Priority companies
python main.py           # Full configured roster
python main.py --stats   # Check results
```

**Search from the terminal.** `backend/cli.py` searches every stored posting, not only the ones the dashboard shows. From the repository root:

```bash
python backend/cli.py --db /tmp/demo.db demo                    # made-up postings to try it on
python backend/cli.py --db /tmp/demo.db search "data engineer"
python backend/cli.py scrape --company Figma                    # your own database
python backend/cli.py search "data engineer" --remote --posted-within 14
python backend/cli.py feedback hide <id>                        # --undo takes it back
```

`--db` goes before the command; without it the database is `DB_PATH`, else `backend/jobscout.db`. `--json` on `search` and `scrape` prints output another program can read. `corpus export --out DIR` writes a snapshot without descriptions or personal data, `sync --from-file FILE` merges one, and `corpus check` warns when a board type suddenly lists far fewer jobs. `--help` after any command lists its options.

The `render.yaml` file defines the Render deployment. The dashboard deploys to GitHub Pages from the Actions workflow. Point it at your Render URL from the dashboard settings panel (stored in localStorage, no rebuild).

**Postings that rule out sponsorship.** The Jobs tab has a switch, "Hide no-sponsorship jobs", which also applies to the Rare list. It is off by default and remembered in the browser only. It hides a posting only when its own text says visa sponsorship is not provided, and says how many it hid. Silent, hedged, conditional and partial wording stays visible, citizenship and clearance requirements are not part of it, and a source that gives only a title has nothing to check. The "H1B" badge and filter mean the posting says sponsorship is offered.

**Dream-job alerts.** After each run on main, the scheduled scrape can post one Discord message that lists newly seen matching jobs: at most 10, highest match first, then a count of the rest. A job matches when its title contains one of `DREAM_ROLE_KEYWORDS` (a built-in list of data and ML titles when unset), its match score reaches the bar for the company's tier (40% platinum, 55% tier 1, 70% tier 2, 80% tier 3) and, only when `DREAM_COMPANIES` is set, the company is on that list. The first message only says that alerts are on. A new company's existing jobs and re-posts are not sent. To turn alerts on, create a webhook in Discord (Server Settings, Integrations) and save its address as the repository secret `DISCORD_WEBHOOK_URL` (Settings, Secrets and variables, Actions); Render does not need it. `DREAM_COMPANIES` and `DREAM_ROLE_KEYWORDS` are optional repository variables, each a comma-separated list. The optional repository secret `ALERT_OPTIONS` turns on extra filters; the value `skip-no-sponsorship` leaves out postings that say visa sponsorship is not provided.

Set three variables for the API in the Render dashboard (Environment tab). `render.yaml` lists them without values, so a Blueprint sync never overwrites what you typed: `API_SECRET` (the Bearer token that guards the write endpoints), `OWNER_EMAIL` (the owner's email address) and `ALLOWED_ORIGINS` (a comma-separated list of the dashboard origins allowed to call the API, for example `https://example.github.io`). The GitHub Pages build reads the repository variable `VITE_API_URL` (Settings, Secrets and variables, Actions, Variables tab) as the API address; if it is empty the dashboard calls its own origin, so set it to your Render URL. The free Render instance keeps its database only until the next restart or deploy. To avoid needless deploys, `render.yaml` has a build filter (only `backend/`, the `Dockerfile` and `render.yaml` redeploy the service) and the bot's data commits carry `[skip render]`.

**Where your saved jobs live.** The free Render API holds a cache, not the master copy: its database is wiped on every restart or deploy. The safe copies are your browser (the Tracker keeps its jobs in local storage) and the committed job feed. The feed, both the file and `/api/data`, holds scraped postings only, nothing from your tracker: the dashboard marks each job from your browser's copy and, when your token is accepted, the server's list. When the dashboard loads and the API answers, the Tracker sends back any saved or applied jobs the server has lost or holds in an older state, and the newer copy of each job wins. The Tracker tab also has Export backup (a JSON file), Export CSV (for a spreadsheet) and Import backup (load a backup file) buttons. The resume vault PDFs are not in your browser, so upload them again after the API resets.

The maintenance endpoints (`/api/admin/*`, Bearer auth) include `doctor` (6-probe health check), `purge-stale`, `clear-cache` (VACUUM), `reextract-skills`, `vault-reindex`. Destructive ones return 409 while a scrape is running.

**Who can call the API.** JobScout is a one-owner tool. Every route that touches your data (applications, resume versions, the resume vault, profile and PIN, scrape, `/api/admin/*`) goes through one check and accepts only the owner:

- `Authorization: Bearer <API_SECRET>` (scripts and the scrape workflow),
- a session cookie from `POST /api/login` plus the `X-CSRF-Token` header, or
- a Supabase sign-in token (`SUPABASE_JWT_SECRET`) whose email is listed in `OWNER_EMAIL` (comma separated, not case sensitive). Anyone else who signs up gets 403.

With neither `API_SECRET` nor `SUPABASE_JWT_SECRET` set, the API is open, for local development only. If `SUPABASE_JWT_SECRET` is set and `OWNER_EMAIL` is not, every signed-in user passes and `/api/admin/doctor` shows an `owner_email` warning. The public routes are the job feed (`/api/data`), health and stats, the wizard picker lists, the two read-only `/api/direct/*` routes, `/api/login` and `/api/vault/parse-filename`. The private postings route is stricter than the rest: it refuses when no credential is set up, and a Supabase sign-in must be listed in `OWNER_EMAIL`; `backend/tests/test_route_inventory.py` lists them and fails if any other route answers an anonymous request.

---

## Layout

```
backend/
├── config/          companies.py (configured sources), profile.py (skills/locations)
├── scrapers/        one module per ATS + utils.py (dates, salaries, retry)
├── core/            relevance.py, scrape_orchestrator.py, scrape_status.py (broker)
├── routes/          vault_routes.py, admin_routes.py, profile_routes.py
├── storage/         db.py (SQLite WAL), profile_manager.py, resume_vault.py (TF-IDF)
├── alerts/          scheduled.py (the Discord alert), notifier.py (matching rules, other channels)
├── server.py        Flask API + background scraper + night skip
└── main.py          CLI used by Actions and local runs
frontend/src/        React dashboard on GitHub Pages
.github/workflows/   scheduled export and Pages deployment
```

---

## License

MIT. See [LICENSE](LICENSE).
