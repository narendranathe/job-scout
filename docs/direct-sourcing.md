# JobScout Direct Sourcing

Direct Sourcing pulls roles straight from employer applicant-tracking-system (ATS)
endpoints, so a new posting is visible here before aggregators such as LinkedIn
list it. It lives in `backend/direct/` and runs next to, not inside, the original
JobScout scraper (the original dashboard feed is untouched, apart from one
additive field described below).

```
direct ATS APIs -> normalize -> dedupe -> knockout rules -> semantic score
   -> LLM rerank (top 30) -> new-PASS digest (4x/day) -> agent claim (MCP)
   -> human approval -> the human submits
```

**The human submits. This system never does.** There is no code that submits,
auto-fills or posts an application, and none that scrapes behind a login or
works around a bot wall (see [Rules the code enforces](#rules-the-code-enforces)).

Engineering contract for contributors: `backend/direct/CONTRACT.md`. Per-stream
notes: `backend/direct/docs/portals.md`, `backend/direct/dedupe/README.md`,
`backend/direct/mcp_server/README.md`, `backend/direct/scoring/REASONS.md`.

## Why this exists (what it fixes)

| Problem | What changed |
|---------|--------------|
| The dashboard feed is capped at 1000 jobs (`export_data.py` `FEED_LIMIT`) | The cap is kept, and `api-data.json` now also carries a top-level `total_active` so the dashboard can say how many active jobs are outside the feed. Direct Sourcing keeps every role in its own SQLite store. |
| About 40 companies collected | `backend/config/companies.py` plus `backend/direct/targets/*.json` (see below) |
| Workday thin, Eightfold / Oracle HCM / sitemap portals absent | Collectors for Greenhouse, Lever, Ashby, BambooHR, SmartRecruiters (blocked by its robots.txt), Workday, Eightfold, Oracle HCM and sitemap + JSON-LD portals |
| Tenant migration silently rots endpoints (Walmart Workday `wd1` -> `wd504`) | Coverage status `tenant_migrated` and an alarm; Workday tries the configured instance, then a bounded set of probes, and caches the instance it discovered |
| Endpoint failures (403, 422, 404 tokens) | Every target reports a coverage status; failures alarm; nothing is retried around a refusal |
| `posted_at` from aggregators lags the employer | `first_seen_at` is stored once and never overwritten (enforced by a SQLite trigger); the digest shows age from it |
| Score thresholds tuned on aggregator text drop direct postings | Knockout rules run before any score threshold; a lane-title role is never dropped silently (an invariant in the eval) |

## Stage order

Collectors run per target, then the stages run over every collected role in
`order` (lower first). A stage that crashes is isolated: it is reported in
coverage and the sweep carries on.

| Order | Stage | Purpose |
|------:|-------|---------|
| 5 | `dedupe` | Hide roles already applied to (registry, Notion snapshot, database) and the second URL of a posting. Hides, never deletes. |
| 10 | `knockouts_title` | Title, location and seniority rules. Cheap, no description needed. |
| 15 | `detail_fetch` | Fills the Workday description and compensation (list endpoints omit them). Capped per run. |
| 20 | `knockouts_desc` | Work-authorization/sponsorship, clearance, citizenship, hard-gap skills, never-claim skills, compensation floor (only when comp is disclosed). |
| 30 | `semantic` | PASS / MAYBE / LOW from embedding similarity (bge-small-en-v1.5). Skips knockouts. |
| 40 | `rerank` | Top 30 PASS/MAYBE reranked by an Ollama model (Qwen2.5 or Llama3.1). Skips knockouts. |

Verdicts: `PASS`, `MAYBE`, `LOW`, `KNOCKOUT`, `UNSCORED`. A knockout always
carries a reason and is stored, never deleted, and re-evaluated every sweep.
Reason codes are listed in `backend/direct/scoring/REASONS.md`.

Ordering rule for consumers: within the reranked top group order by the
`RERANK_FIT` reason's `fit`, then `score`. The digest does exactly this. `RERANK_*`
reasons are marked `private: true` (they are derived from the candidate profile):
never put them in a public artifact. The dashboard exporter drops them.

## Coverage statuses

Each target in each run gets one status, stored in `runs.coverage`:

| Status | Meaning |
|--------|---------|
| `ok` | Collected. Roles absent for two consecutive `ok` runs are closed. |
| `empty` | Answered with zero roles. Never closes anything. |
| `not_found` | The board or token answered 404 (a dead slug; alarms as `token_404`). |
| `blocked` | 401/403 or a challenge page. Recorded and left alone (no bypass). |
| `rate_limited` | 429. `Retry-After` is honored; the target is left alone. |
| `robots_disallowed` | `robots.txt` forbids the path (an unreadable robots.txt counts as disallow). |
| `restricted` | A documented decision not to collect (terms or robots), with the careers URL for manual checking. |
| `unsupported` | No public feed exists or no collector is registered (for example `playwright` targets). |
| `tenant_migrated` | A Workday tenant moved; the old host answers 422 or redirects. |
| `timeout` / `error` | Transport failure or a collector error. A truncated listing is reported as `error` so roles beyond the cap are not closed. |

`python -m direct alarms` compares the latest sweep with the previous one:
`new_failure`, `count_drop` (more than 50 percent), `tenant_migrated`,
`token_404`, plus level alarms (`stale_sweep` after 14 h, `candidate_is_example`,
degraded components, collector import errors, `state_not_restored`,
`sweep_failed`). Each alarm sends one NEW notice, a reminder every 24 h while it
holds, and one RESOLVED notice.

Run coverage also records `flags.degraded` (a list of "component: reason") and
`flags.run` (scalar run flags such as `rerank=skipped`, `semantic_mode=lane_only`),
so a missing model or runtime is always visible, never silent.

## Targets

Targets are merged from `backend/direct/targets/` in this order (later wins):
`seed.json` (generated from `config/companies.py`; regenerate with
`python -m direct seed-targets`, never hand-edit), `ats.json`, `portals.json`,
`local.json` (gitignored, your overrides).

* `ats.json` is the live-verified ATS-API target list (Greenhouse, Lever, Ashby,
  BambooHR, Workday). Enabled entries marked "not re-verified" are carried over
  from `config/companies.py` (7 Workday tenants at the time of writing).
* `portals.json` holds Eightfold, Oracle HCM, sitemap + JSON-LD portals and the
  explicit `portal_unsupported` markers. See `backend/direct/docs/portals.md`.
* SmartRecruiters is blocked by its `robots.txt` (`User-agent: * Disallow: /`), so
  its four targets are disabled.

Target parameters: `max_pages`, `max_requests` (Workday), `max_roles`,
`detail_cap` (BambooHR), `region=eu` (Lever EU host) and `search_terms`
(Workday; defaults to the candidate lane titles). The Workday collector tries the
configured `wd_instance`, then at most four probes of other instances, and
remembers a discovered instance in `<cache_dir>/workday_tenants.json`.
`detail_fetch` is bounded by `DIRECT_DETAIL_FETCH_CAP` (default 150 requests per
run; also the run flag `detail_fetch_cap`).

Hard portals: 4 employers are collected (Microsoft, Morgan Stanley and Netflix via
Eightfold, Wells Fargo via sitemap + JSON-LD) and 9 are manual-only or unsupported
(Amazon, Google, Meta, Apple, Uber, Tesla, Goldman Sachs, JPMorgan Chase, Citi);
the evidence for each decision is in `backend/direct/docs/portals.md`.

Dead boards found while building (33 Greenhouse tokens answered 404) are fixed in
`config/companies.py` or disabled with a comment; the corrected mapping (for
example Notion, Zapier, Cohere moved to Ashby; Miro, SentinelOne, HubSpot renamed;
CrowdStrike and Snap moved to Workday; Capital One on `wd12`; Walmart on `wd504`)
is in `ats.json`.

## Configure the candidate profile (privacy)

The repository is public. Everything specific to you lives in one gitignored file,
`backend/direct/candidate.local.json`, read through `direct.config.load_candidate()`:

```
cd backend/direct
cp candidate.example.json candidate.local.json      # then edit candidate.local.json only
cd .. && python -m direct show-config               # shows which file loaded; prints no values
```

`candidate.example.json` holds placeholders only. Sections: `lane_titles`,
`title_reject_terms`, `seniority` (min/max band), `locations`,
`work_authorization` (sponsorship knockouts), `comp` (floor applied only when comp
is disclosed), `skills` (`claimed`, `in_progress`, `never_claim`, `hard_gaps`),
`thresholds`, `models`, and optional `profile_text_path`, `registry_path`,
`notion_snapshot_path` (paths to local files that are also gitignored).

Never put visa status, compensation numbers, skill gaps, claimed skills or resume
text in a tracked file, a log line or a test. Tests use synthetic profiles built
in code (`direct.testing.make_candidate()`).

Until `candidate.local.json` exists, sweeps score against the placeholder profile
and say so (`flags.candidate_is_example`, an alarm, and the digest withholds the
role listing).

## Run it locally

```
cd backend
pip install -r requirements.txt -r requirements-direct.txt   # optional deps; imported lazily
python -m direct --help
python -m direct sweep --dry-run --mode fast                 # in-memory copy, nothing persisted
python -m direct sweep                                       # full sweep, polite (<= 1 req/s/host)
python -m direct status
python -m direct digest --dry-run                            # print the digest, send nothing
python -m direct alarms --dry-run
python -m direct eval                                        # offline golden set (exit 1 = threshold failed)
```

`requirements-direct.txt` lists `requests>=2.31.0` (the same minimum as `requirements.txt`)
because a live sweep imports it for the real HTTP transport; installing only the direct
requirements therefore still gives a working sweep. The other packages there stay optional.

Offline demo with canned responses: `python -m direct sweep --fixtures-dir DIR`
(reads `DIR/routes.json`, no network).

While a sweep runs it prints progress to **stderr** (stdout and `--json` are unchanged):
`progress: collect 12/163 targets`, `progress: semantic embedded 3200/9800 passages (33%)`
and `progress: rerank 4/30`. The lines hold counts only (never a company, title or URL) and
are throttled by count, not by clock: at most about 20 lines per stage, the first one at
once and a last one when the stage ends or stops. Code that calls `run_sweep` without a
`progress` callback gets no output; a callback `progress(stage, done, total)` reaches the
slow stages through `StageContext.tick`.

Environment: `DIRECT_DB_PATH` (default `backend/direct/direct.db`), `DIRECT_CACHE_DIR`
(HTTP response cache keyed by content hash, with ETag / If-Modified-Since),
`DIRECT_CANDIDATE_PATH`, `DIRECT_DETAIL_FETCH_CAP`, `DISCORD_WEBHOOK_URL`,
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

### With Ollama (rerank)

Ollama is a separate runtime and is not installed by pip:

```
ollama pull qwen2.5:7b          # or llama3.1; set models.rerank_model in candidate.local.json
ollama serve                    # default http://localhost:11434 (models.ollama_host)
```

Embeddings default to `BAAI/bge-small-en-v1.5` through fastembed (ONNX, CPU) and a
sqlite-vec index (pgvector is an optional adapter, `DIRECT_VECTOR_BACKEND`).
Every model-dependent component degrades with a visible flag when its model or
runtime is missing: no embedder -> `semantic_mode=lane_only` (title/lane match
only), no Ollama -> `rerank=skipped` (semantic order kept). Tests pass without
either installed.

## GitHub Actions (degraded mode and state)

`.github/workflows/direct-sweep.yml` runs four times a day (02:43, 13:43 FULL, 17:43,
21:43 UTC; the others are `fast`, tier 0/1 only). Steps: restore state, offline
eval gate, sweep, coverage export, digest, alarms, save state.

* **Degraded mode.** GitHub-hosted runners have no Ollama, so rerank degrades by
  itself; the workflow lists `rerank` in `DIRECT_EXPECTED_DEGRADED` so that known
  degradation is not alarmed every run. Any other degraded component still alarms.
  The runner has no `candidate.local.json`, so scheduled runs score the
  placeholder profile and the digest withholds roles; run the sweep where your
  real profile lives for meaningful verdicts.
* **State persistence.** `direct.db` holds `first_seen_at`, the only trustworthy
  freshness signal, and runner disks vanish. The file is saved and restored with
  `actions/cache` (primary) and a 90-day artifact (fallback restored with
  `gh run download`). Artifacts of a public repository are downloadable by anyone,
  so the artifact is not uploaded by default for a real-profile run (see "State
  artifact default" in the safe real-profile section below). If nothing restores, the
  step "Verify restored state" exports `DIRECT_STATE_RESTORED=false` and the critical
  `state_not_restored` alarm fires. The very first run ever is started with the
  `bootstrap` dispatch input.
* **Alarm inputs.** `DIRECT_STATE_RESTORED`, `DIRECT_STATE_DETAIL`,
  `DIRECT_SWEEP_OUTCOME`, `DIRECT_EXPECTED_DEGRADED`.
* **Digest.** New PASS roles, grouped by company, with age from `first_seen_at`;
  at most one empty-queue heartbeat per UTC day; a role is marked digested only
  after a successful delivery. Set `DIRECT_ALLOW_EXAMPLE_DIGEST=1` to send
  placeholder-scored digests anyway.
* The existing `scrape-and-deploy.yml` "Restore state" step uses
  `actions/download-artifact@v4` with only `name:`, which only sees artifacts of the
  current run, so it never restores the previous run's `jobscout.db` (hidden by
  `continue-on-error`). `direct-sweep.yml` avoids that with the cache plus
  `gh run download`. Fixing the older workflow is a maintainer follow-up.

## MCP server and the approval gate

```
cd backend
pip install mcp                       # 1.x (FastMCP) and 2.x (MCPServer) are both supported
python -m direct mcp                  # stdio MCP server for Claude Code / Claude Desktop
python -m direct mcp --check          # list the tools and exit
python -m direct approve --list       # roles awaiting your approval
python -m direct approve <url>        # YOU mint a one-time code for that exact role
```

Agents can list the new-PASS queue, search, read a role, claim it with a lease,
heartbeat, release, ask for approval and report an outcome. A claim moves the role
to `claimed`; asking for approval moves it to `awaiting_approval`. Only the human
CLI can mint an approval code (there is no mint function in the server, enforced
by a test); the code is bound to one URL, one-time, expiring and locked after
repeated failures. Nothing in the server fetches a third-party page or submits
anything. Details: `backend/direct/mcp_server/README.md`. The `kv` keys
`approval:*`, `approval_fail:*`, `approval_req:*`, `claim_lease:*` belong to the
MCP stream.

## Dedupe: registry and Notion snapshot

The `dedupe` stage hides what you already applied to. Feed it with:

```
python -m direct import-registry --registry <registry.json> --notion <notion-export>
```

Each run replaces the rows of the sources it was given, so re-run it after every
new export of the apply `registry.json` or the Notion applications database (CSV or
JSON). Alternatively set `registry_path` / `notion_snapshot_path` in
`candidate.local.json` and the stage re-imports a changed file itself. The command
prints counts only, never a path, URL, company or title. Accepted formats and
matching rules (URL, ATS id, fuzzy company + title): `backend/direct/dedupe/README.md`.

## Dashboard Coverage tab

```
cd backend
python -m direct export-coverage          # flags: --out-dir DIR --per-page N --no-shards --no-targets --json
```

Writes `frontend/public/direct-coverage.json` plus paginated role shards
`frontend/public/direct-roles/page-N.json` and `index.json` (both gitignored build
inputs, never committed). Exit code 2 means there is no database yet. The backend
serves the same data at `GET /api/direct/coverage` and `GET /api/direct/roles`
(404 with a hint when nothing was exported; `import server` never imports
`direct`). The exporter drops private reasons and dedupe detail. The new tab needs
the `VITE_SUPABASE_*` variables at build time like the rest of the app, and shows a
feed-cap notice when `api-data.json` carries `total_active` above the 1000 rows
shown. `direct-sweep.yml` uploads the export as the `direct-coverage` artifact;
wiring that artifact into the Pages build is a maintainer follow-up (see
`specs/README.md`).

## Rules the code enforces

* **R1** No submission, auto-fill or posting code. Human approval first.
* **R2** No login-walled data, no CAPTCHA / Cloudflare / Akamai / DataDome bypass,
  no user-agent spoofing, no proxy rotation, no session cookies or tokens. On
  401/403/429/challenge the status is recorded and the target is left alone.
* **R3** Polite by default: robots.txt is checked per host before the first data
  request, `Retry-After` is honored, at most 1 request per second per host, at most
  3 attempts with exponential backoff, the honest generic user agent
  `JobScoutDirect/1.0 (personal job-search tool)` and nothing else identifying,
  an on-disk cache with conditional requests.
* **R4** Open-source models only; every model-dependent component degrades visibly.
* **R5** Candidate facts only in the gitignored `candidate.local.json`.
* **R6** The Render runtime stays lean: optional dependencies live in
  `backend/requirements-direct.txt` and are imported lazily; `import direct` works
  without them.
* **R7** Tests are offline (recorded, trimmed fixtures plus `FakeTransport`).

## Foundation and MCP hardening

Closes the known foundation gaps of the first release without changing existing
behaviour; the contract details are in `backend/direct/CONTRACT.md`, section 12.

* Collectors can read the candidate from `CollectContext.candidate` (Workday uses it
  for its lane-title searches).
* `PoliteClient` takes a per-call `max_attempts` (it can only lower the policy) and
  has a public `robots_allows(url)`.
* The store has `delete_kv`, and a claim carries its lease length in the additive
  column `roles.claim_ttl_minutes` (schema version 2; existing databases upgrade on
  open, nothing is lost).
* The pipeline stores the reasons of roles that stay `UNSCORED`, and runs every stage
  in a savepoint: a crashing stage leaves no partial writes, is recorded in coverage
  `errors` and does not stop the sweep.
* The MCP read tools use a connection that SQLite itself keeps read-only
  (`store.open_db_readonly`). To make the approval gate hold even against a process
  that can edit files, run the agent-facing server on a read-only copy or under another
  OS user and keep `python -m direct approve` where the human runs it:
  `backend/direct/mcp_server/README.md`, "Split deployment". A read-only WAL database
  needs a readable directory; a `snapshot_readonly_copy` file does not.

## Known gaps

See "Open Issues and Next Work" in `specs/README.md`. In short: Workday roles are
title-scored until detail fetch has run; nine hard portals are unsupported by
design; the real apply `registry.json` was not available, so its loader is
tolerant and unverified against the real file; Ollama rerank was never run live.

## Safe real-profile mode, publication stance and first-run doctor

The repository is public. This section is the stance and the tooling that keeps a real
candidate profile usable without leaking it (code in `backend/direct/safe/`).
The default is conservative: a scheduled run with no secrets scores a placeholder
profile and publishes nothing candidate-derived.

**Two export modes.** `private` (verdicts, scores, reasons, claim state) is local only.
`public` is metadata only and the only mode allowed to write under `frontend/public` or
into an uploaded artifact: per role `title`, `company`, `location`, `url`, `ats`,
`remote` and a coarse first-seen age bucket (`<1d`, `1-3d`, `3-7d`, `7-30d`, `>30d`),
built from explicit allow-lists (a field nobody named is dropped, so a new column is
private by default). It lists every open role regardless of verdict, because the
selection itself says what you look for. No description, snippet or evidence text is
ever read (consistent with #133). `DIRECT_EXPORT_MODE=public|private` or the destination
selects the mode (a public path means `public`); a `private` write to a public path
raises `PublicationError`. Extra public roots for unusual layouts: `DIRECT_PUBLIC_DIRS`,
`DIRECT_STAGING_DIR`.

**Profile from a secret.** Scheduled runs have no gitignored `candidate.local.json`.
Set the repository secret `DIRECT_CANDIDATE_JSON_B64` to `base64 -w0 candidate.local.json`.
The doctor step decodes it in memory; `python -m direct.safe.secret_profile materialize`
writes a runtime temp file (directory `0700`, file `0600`, never inside a public path)
and exports only its path as `DIRECT_CANDIDATE_PATH`. Precedence of `load_candidate`:
explicit path, then an existing `$DIRECT_CANDIDATE_PATH` file, then the secret, then
`candidate.local.json`, then the placeholder. A secret that is set but does not decode
or validate is an error, never a silent fallback. GitHub's masking does not cover
derived values (verdicts, skills), so nothing in the workflow prints any.

**Encrypted state or none.** `direct.db` carries `first_seen_at` and, with a real
profile, verdicts and claim state. What the cache and the artifact save is the staging
directory (`.direct-staging`), decided by `python -m direct.safe.state_cli`. A usable
passphrase decides first, because the state a run restores can hold a real profile's
verdicts even when that run loads the placeholder profile (for example after the
profile secret was removed but the passphrase was kept):

| `DIRECT_STATE_PASSPHRASE` | profile | staged and saved |
|---------------------------|---------|------------------|
| set, 16+ characters, `openssl` present | placeholder or real | `direct.db.enc` (ciphertext only), never a plain copy |
| set, 16+ characters, no `openssl` | placeholder or real | nothing; critical `state_unprotected` alarm; every run starts empty |
| unset or blank | placeholder | plain `direct.db` (nothing about you) |
| unset or blank | real | nothing; critical `state_unprotected` alarm; every run starts empty |
| shorter than 16 characters | placeholder | plain `direct.db`, as if none were set (the log notes that it was not used) |
| shorter than 16 characters | real | nothing; critical `state_unprotected` alarm that says the passphrase is too short |

A passphrase shorter than 16 characters is never used to encrypt or to decrypt: `state_cli`
enforces this when the state is saved and when it is restored, not only `doctor` (which
still fails with `passphrase_weak`). An encrypted state found next to such a passphrase is
treated like one found with no passphrase at all (`encrypted_no_passphrase`: it stays
unopened and the run starts from a fresh database), so a real profile's verdicts can never
be opened by a run that would then save them plain.
Neither the log, the alarm nor `doctor` ever prints the value; the workflow passes the reason
to the alarms step as a fixed code in `DIRECT_STATE_UNPROTECTED_REASON` (`no_passphrase`,
`passphrase_too_short`, `no_openssl`).

Restore handles both an encrypted file and a plain one. With a real profile, or with a
usable passphrase, a plain `direct.db` found in staging (left by an older placeholder run)
is used if nothing better exists and then removed, so a plain copy never stays staged
next to a passphrase. Design choice: a passphrase set without `openssl` saves nothing
for either profile rather than falling back to plain (the owner asked for encryption).

Encryption is `openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt` with the passphrase
read from the environment (`-pass env:DIRECT_STATE_PASSPHRASE`), never from an
argument. A decrypt only counts when the result is a SQLite file. An encrypted artifact
of a public repository is still downloadable; if the passphrase leaks, rotate it and
start one run with the `bootstrap` input (the old ciphertext becomes unreadable).
Whether a real profile should run on a hosted runner at all, or only locally, is the
owner's call; both are safe.

**State artifact default.** The `direct-state` artifact (90 days, downloadable by any
GitHub user on a public repository) is uploaded only when the repository variable
`DIRECT_STATE_ARTIFACT` is `true`, or when it is not `false` and the run is not a
real-profile run (`DIRECT_REAL_PROFILE`, which the "Materialize candidate profile" step
exports once the profile secret is set). A real-profile run with the variable unset
uploads no state artifact, so the cache is the only store. The cache steps ignore the
variable, and the artifact restore fallback still skips only for `false`. Meaning of the
variable, old and new:

| `DIRECT_STATE_ARTIFACT` | placeholder-profile run | real-profile run |
|-------------------------|-------------------------|------------------|
| unset (old meaning: upload) | uploaded, as before | **not** uploaded (changed) |
| `true` (new) | uploaded | uploaded (ciphertext only, or nothing without a usable passphrase) |
| `false` (unchanged: never upload) | not uploaded | not uploaded |

**Rollback (stop using the real profile on a hosted runner).** Do it in this order:
1. disable the workflow (Actions, "Direct Sourcing Sweep", Disable workflow), so no run
   starts between the steps;
2. delete the repository secret `DIRECT_STATE_PASSPHRASE`, so nothing can be encrypted or
   decrypted with it any more;
3. delete the repository secret `DIRECT_CANDIDATE_JSON_B64`;
4. clear the caches (`direct-state-v2-*`) and delete the workflow runs that uploaded a
   `direct-state` artifact, since both hold the old ciphertext.

Removing only the profile secret and keeping the passphrase is also safe now: the next
run restores the encrypted state and saves it encrypted again (never a plain `direct.db`),
but the old real-profile state stays in the cache and any artifact until step 4.

**Workflow.** `direct-sweep.yml` runs `python -m direct doctor --ci` first, then
materializes the profile, restores state through the staging directory, exports the
coverage in public mode, re-scans it and the staging directory with
`doctor --only public_leaks` (the upload needs that step to pass; that step receives
`DIRECT_STATE_PASSPHRASE` through `env`, like the preflight, so it can flag a plain state
next to a passphrase) and saves state through `state_cli save`.

**`python -m direct doctor`** is offline and read-only (a missing database is reported,
never created) and prints codes, counts and ages, never candidate values or paths.
Groups (`--only`): `profile` (real or placeholder, file mode, tracked by git, inside a
public path, and whether `profile_text_path` names a readable, non-empty file: when it
does not, scores fall back to the title alone, which is a `WARN` (`profile_text_missing`,
with a fix hint) for a real local profile and only an `INFO` for the CI secret and under
`--ci`, because hosted runs are lane-only by design; the placeholder profile keeps its own
warning only), `protection` (passphrase strength, openssl, persistence), `models`
(embedder and sqlite-vec importable; Ollama is not probed, and the rerank model is
reported only as "configured", never by name, because CI logs are public; one `INFO` line says whether
sqlite-vec can actually be loaded in this Python, that is installed and allowed to load
extensions, and otherwise that a pure-Python fallback is used, slower with identical scores;
it never warns and never changes an exit code), `dependencies` (versions
against `requirements-direct.txt`), `registry` (configured, imported, stale or changed
file), `state` (present, readable, age), `public_leaks` (structural scan of the export
and staging directory against the allow-lists, plus a term scan of direct outputs; a plain
`direct.db` in the staging directory is a failure next to a real profile
(`plain_state_in_staging`) and, for any profile, while a usable passphrase is set
(`plain_state_with_passphrase`)).
Exit codes: `0` fine, `1` at least one failure, `2` warnings only; `--ci` prints
GitHub annotations, defers the state and registry checks, and maps warnings to `0`
(the workflow's degraded modes are by design and alarmed at run time) while failures
still stop the run.

**`python -m direct init`** asks for the profile interactively. Hidden questions (visa
need, compensation, every skill list) use `getpass`; nothing typed is printed back or
logged; invalid answers name the question and the allowed set, never the value. One
ordinary (not hidden) question asks for the path of your resume text file (plain text,
blank to skip) and sets `profile_text_path`; semantic scores need that text. The file
is created `0600` (`O_EXCL`, or a `0600` temp file with `--force`), refused inside a
public path, and written only after the whole profile validated.

**`python -m direct import-registry --dry-run`** parses and reports without writing or
creating the database: rows, entries, unusable rows by row reference, entries with a
url, id only and title-only, how many hide a posting versus only bookmark it, how many
match a stored role, and up to `--examples N` (default 3, `0` hides) truncated
`company | title` examples of title-only entries. Those examples are the only registry
content ever printed (dry run, stdout, local use); a real import still prints counts
only. Run it before the first digest: title-only entries re-surface when a posting
words the title differently.

## Coverage breadth and rot-proofing

Code: `backend/direct/coverage_rules.py` (all rule logic), hooks of one line each in
`pipeline.py` and `scheduler/alarms.py`. Tests: `backend/tests/direct/test_breadth_*.py`.

### Coverage statuses: `partial` and the empty-board rule

* **`partial`** is a coverage status for a truncated listing. The ATS collectors report
  a pagination / role cap hit or a mid-way failure as `error` and still return the
  roles they read; the pipeline now records that as `partial` (an `error` that returned
  no roles stays `error`). Only `ok` closes roles, so a partial listing never closes
  anything. For alarms `partial` is a failure status: ok -> partial raises the usual
  `new_failure` warning, and it stays open while the target keeps being partial.
* **Empty boards.** `empty` already never closed roles. The new alarm
  `suspicious_empty:<company>` (warning) opens when a target reports `empty` for 3
  consecutive observations after a non-zero count (`ok` or `partial` with roles; the
  `previous_count` of the oldest empty entry is the baseline when the history window is
  short). Runs that did not visit the target (fast sweeps) and failed runs are skipped;
  they neither extend nor break the streak. A board that never had roles never alarms.
  The alarm resolves when the board has roles again; closing the stale roles is left to
  a human. The threshold is `scheduler.alarms.DEFAULT_EMPTY_RUNS`.

### `verify-targets`: a dated live check of every target

```
cd backend
python -m direct verify-targets --budget 100 [--only FILTER] [--force] [--dry-run] [--out PATH] [--json]
```

One probe per target (the listing request or the API's own total, see
`coverage_rules.build_probe`), through the polite client: robots.txt first, 1 request per
second per host, the generic user agent, no cookies. `--budget` is a hard cap on
transport calls, robots.txt fetches included; the client runs with one attempt per
request, so **a 429 stops that host for the rest of the run** (its remaining targets are
recorded as `skipped: host_rate_limited`) and nothing is retried harder. Non-Workday
employers go first, then by tier. `--only` takes a comma list of an ats name, `tier:N`
or a company glob. Disabled and restricted targets and ats types without a probe
(`playwright`, `portal_unsupported`, `oracle_hcm`) make no request and are recorded as
`skipped` with the reason.

Results go to `backend/direct/targets/verified.json`: per target a `_verified` object
(`status`, `checked_on`, `http_status`, `count`, `requests`, `probe`, `skip_reason`,
`detail`), validated by `coverage_rules.VERIFIED_SCHEMA` (`validate_verified`). The file
sits in the targets directory, so the loader accepts it: entries carry only `company`
plus underscore keys, which the loader ignores. A result older than **30 days is stale**
and is re-checked on the next run, as is any result that said nothing durable
(`rate_limited`, `blocked`, `timeout`, `error`); fresh results are skipped unless
`--force`. Workday often answers 429 from shared IPs, so verifying those tenants may
take several runs.

### The 28 former Playwright targets

Every target is now either collectable or an explicit gap (`test_breadth_targets.py`):
the 28 targets that carried `ats = "playwright"` (no collector ever existed) were triaged
on 2026-12-17 from public-web search results, with no request to the employers except the
verification probes below. Candidates with a public ATS board became ordinary targets in
`targets/ats.json` (Greenhouse, Ashby, one Workday guess); the rest are
`portal_unsupported` entries in `targets/portals.json` with `params.status`
(`unsupported` | `restricted`), a reason, the careers URL and the decision date, so the
coverage dashboard shows them as gaps. "No public ATS endpoint found" means public-web
search found none, not that none exists. Rippling runs its own ATS (no collector here; a
collector is a follow-up). New targets carry `tos: unreviewed`: the owner reviews `access`
and `tos` before relying on them.

### Compliance drift and the ToS review clock

* **robots.txt hash.** `verify-targets` hashes (sha256 of the directives, ignoring comments,
  blank lines and line endings) the robots.txt each collected host answered, from the very
  response the polite client acted on (no extra request), and stores it per host in
  `verified.json` under `hosts` with `decided_on`. A changed file that still allows every
  collected path moves the decision hash. A change that makes a previously allowed
  collected path disallowed records `drift` (the decision hash stays) and raises the
  **critical `robots_drift:<host>` alarm** until the path is allowed again or the targets
  are disabled. The polite client already refuses disallowed paths live, so drift costs no
  politeness; the alarm tells a human to re-review the host. `verify-targets --robots-only`
  runs just this check for one request per host; an unreachable robots.txt (5xx, 429, no
  answer) never changes a decision. The check only runs when someone runs the command
  (a CI job can run it with a small budget): a sweep never writes the tracked file.
* **ToS review clock.** `verified.json` carries `_compliance.tos_reviewed_on` per target
  (`verify-targets --only FILTER --mark-tos-reviewed` stamps today, no request). Every
  sweep copies the findings into its coverage document as `flags.compliance`
  (`robots_drift`, `tos_review_stale` after **180 days**, `tos_unreviewed` count,
  `verification_stale` after 30 days) and the scheduler turns them into alarms
  (`robots_drift` critical, `tos_review_stale` warning, `verification_stale` info;
  the unreviewed count is informational). Targets that already carried a reviewed `access.tos`
  from the 2026-12-16 decisions start with that date. The block is omitted when nothing
  applies and a missing or invalid `verified.json` never fails a sweep.

### Vendors without a collector, and the first verification pass

* **Taleo, iCIMS, SuccessFactors, Phenom, Radancy:** dated robots.txt and terms decisions
  are in `backend/direct/docs/portals.md` section 5. Result: five documented decisions,
  zero collectors (iCIMS tenant robots.txt is `Disallow: /`; Radancy's search path is
  disallowed; the others have no tenant-neutral public feed). `test_breadth_vendors.py`
  pins the rule: a collector for one of these may only appear with a `collect` decision
  and its own tests (success, empty, 403, 429, malformed).
* **First live pass (2026-12-17, 137 of the 150-request budget).** The 137 is the builder's
  count of every transport call, robots.txt fetches and two proxy-refused attempts included
  (see `backend/direct/docs/portals.md` section 5.6). The per-target request counts stored in
  `verified.json` add up to 125; the other 12 calls are not itemised per target. Every enabled target
  with a probe was checked once, non-Workday first: 97 ok, 3 empty (Dagster, Webflow,
  Spotify: the board answered 200 with 0 postings, so those targets deserve a look),
  13 rate limited (Microsoft and Netflix Eightfold answered 429 on the data request, and 11
  Workday tenants answered 429 with a bot-wall page, 8 of them already on the robots.txt
  request; each host was stopped at its first 429 and not retried), 25 disabled and 25
  without a probe (`portal_unsupported`) recorded as skipped. Salesforce (a Workday guess
  from triage), Capital One, Walmart and CrowdStrike answered. The seven carried-over Workday tenants
  (Amex, Target, Deloitte, Cisco, Mastercard, BNY Mellon, State Street) all answered 429,
  so they are still unverified; re-run `verify-targets --only workday` from another
  network or on another day. Rate-limited results are re-checked on the next run.

## Honest scoring

Scores are only as good as what they were computed from. This section covers how a
stored score says how it was produced, and the tools that check and calibrate the
model paths. All of it is additive and local; nothing here publishes candidate data.

### Title-only marker

When the semantic stage scores a role whose description is empty or shorter than 120
plain-text characters (a Workday role the detail-fetch cap left unfetched, for
example), it records the reason `semantic.SEM_TITLE_ONLY` (extra keys `embedder`,
`description_chars`). It never changes the verdict or the score; it states how
trustworthy they are. Everything else derives from that stored reason:

| Where | What shows |
|-------|------------|
| digest | a `title-only` entry in the role's facts (PASS) or age bracket (MAYBE); the payload entry carries `title_only: true` |
| MCP `list_new_pass`, `search_roles`, `get_role` | `scored_with: {description: "present"\|"title_only", title_only, embedder, reranked}`; when title-only it also carries a `warning` telling a tailoring agent not to invent posting details |
| exports | the reason code travels with the role (the public shards already carry `stage`/`rule` for every non-private reason); a boolean is `direct.scoring.provenance.has_title_only_reason(reasons)` |

### Detail-fetch priority

The per-run detail-fetch cap (`DIRECT_DETAIL_FETCH_CAP`, default 150) is spent in this
order: lane-title roles, then company tier (0 first, an unknown company last), then
age (employer `posted_at`, else first-seen time, newest first). When the cap hits, the
coverage `degraded` entry and `detail_fetch.skipped_cap_lane` say how many lane-title
roles were left without a description.

### `python -m direct check-models`

```
cd backend
python -m direct check-models                 # embedder + Ollama rerank probe
python -m direct check-models --skip-rerank   # embedder only
python -m direct check-models --json          # machine readable
python -m direct check-models --offline       # never download (HF_HUB_OFFLINE=1)
```

It loads the configured embedder (`models.embedder`, fastembed `BAAI/bge-small-en-v1.5`
by default), embeds a fixed sanity set (3 related and 3 unrelated generic job-text
pairs), and reports the vector dimension, first-call and warm-batch latency, the
cosines, whether every related pair beats every unrelated pair, and the degraded flags
a sweep would record. The rerank model is probed with `POST /api/show` on the Ollama
host (no chat request). `embedder: none` and an empty `rerank_model` are "not
configured", not failures. Exit codes: `0` every configured model usable, `1` a
configured model is unusable or fails the ordering check, `2` the candidate file could
not be read. Optional dependencies stay out of `requirements.txt`:
`pip install -r backend/requirements-direct.txt`.

The tests use fakes and run offline. An opt-in test runs the real model:
`cd backend && python -m pytest -q -p no:cacheprovider tests/direct -m real_models`
(skipped by default, never required in CI).

**When model downloads are blocked.** fastembed downloads the ONNX model files on first
use. On a machine that can download, run `check-models` once; the files land in the
fastembed cache (`$FASTEMBED_CACHE_PATH`, default `<tmp>/fastembed_cache`; about 65 MB
in a `models--Qdrant--bge-small-en-v1.5-onnx-Q` folder plus `blobs`). Copy that whole
directory to the blocked machine, point `FASTEMBED_CACHE_PATH` at it and run
`python -m direct check-models --offline`: with the files present it reports OK;
with them missing it fails fast with `UNUSABLE` and the sweep falls back to the hash
embedder with the visible flag `semantic: embedder=hash (...)`. Alternatives: set
`models.embedder` to `ollama` and `ollama pull nomic-embed-text` (a separate registry),
or `sentence-transformers` with a pre-populated `HF_HOME` and `HF_HUB_OFFLINE=1`.

### Labelling and calibration

The defaults `thresholds.pass` and `thresholds.lane_floor` are placeholders. Two commands
turn your own judgement on stored roles into better values. Both are local: the labels
live in `backend/direct/labels.local.jsonl` (override with `$DIRECT_LABELS_PATH`), which
is gitignored together with `candidate.local.json` and its backups by the single pattern
`backend/direct/*.local.*`. Labels are created with mode 0600, never logged and never
exported.

```
cd backend
python -m direct label                      # unlabelled open roles, one at a time
python -m direct label --verdict PASS --verdict MAYBE --company ExampleCo --limit 20
python -m direct label --all                # include roles that already have a label
python -m direct calibrate                  # report only
python -m direct calibrate --write          # also update candidate.local.json (backup first; --force if warned)
python -m direct calibrate --target-pass-count 40   # no labels: choose the cut-off by count (below)
```

`label` reads answers from stdin, so it works interactively or piped. It shows the
title, company, location, first-seen age and reason codes of each role, but not the
description (`d` shows it) and not the score or verdict, so the judgement stays blind.
Roles come in a stable pseudo-random order (a hash of the url), so a stopped session
resumes where it left off and the sample is not biased toward top scores. Keys: `k`
keep, `m` maybe, `s` skip, `d` description, `u` undo (restores the previous label),
`q` quit. The file is append-only; the last record per role wins.

`calibrate` joins the labels with the semantic scores stored in each role's reasons.
Positive is `keep`, negative is `skip`; `maybe` is ignored unless `--maybe-as keep|skip`.
Roles scored from the title alone (see the marker above), scored by a different embedder
than the most common one, or never semantically scored are left out and counted
(`--include-title-only` keeps the first kind). It refuses with fewer than 30 labels, and
with fewer than 5 usable keep or skip roles. It prints:

* the proposed `thresholds.pass` (the F-score-optimal score threshold; ties take the median)
  and `thresholds.lane_floor` (the highest threshold at or below `pass` that still keeps
  95% of the roles you labelled keep or maybe), next to the current values;
* precision, recall and F-score (F1) per threshold on a grid, with the current and proposed
  thresholds marked, and the PASS / MAYBE / LOW counts both settings would give over all
  stored scored roles;
* a hold-out check, always: the thresholds are fitted on a deterministic 70% of the
  labels and scored on the other 30%;
* an 80% interval for the pass threshold over 200 resamples, plus warnings instead of
  overstated confidence: fewer than 50 labels, a wide interval, hold-out F-score far below
  fit F-score, a poor keep / skip separation, a hash stand-in embedder.

**Without labels: `calibrate --target-pass-count N`.** If you would rather not label roles,
say how many of the stored roles should pass and let the score decide. It uses only the scores
already stored (it never reads or creates a labels file) and prints counts and thresholds only.
Eligible roles follow the same rules as above: open, verdict PASS / MAYBE / LOW (a knocked-out or
unscored role can never pass), a stored semantic score from the most common embedder, not scored
from the title alone; the report lists what was left out, by reason. Proposed `thresholds.pass` is
the smallest 3-decimal value `t` such that at most N eligible roles score `>= t` (ties can make the
real count lower than N, and the report prints the real count; with N equal to the eligible count
every role passes and `pass` is the lowest score rounded down). Proposed `thresholds.lane_floor` is
the score of the role at rank `min(3 * N, eligible)`, rounded down and never above `pass`. The
report shows the current and proposed values and how many eligible roles pass at each, and ends with
`(report only: nothing was changed. Use --write.)`; `--write` changes only those two keys, with the
same backup, validation and file-mode handling as above. It refuses (exit `1`) for N below 1, N above
the eligible count, or fewer than 100 eligible roles (run a sweep first), and with the same
"run a sweep first" line when the database file is missing, empty or not a direct database (it
opens the database read-only and never creates or migrates it). It prints a line starting
with `WARNING:` when fewer than 300 eligible roles exist (the cut-off is noisy) or when N is more
than 25 percent of them (most roles would pass). A non-whole N is a usage error (exit `2`), and
`--labels`, `--maybe-as` and `--include-title-only` are rejected together with it. The defaults
(`pass` 0.62, `lane_floor` 0.35) are placeholders: on a real database about a third of all roles
can land at PASS, which is why the cut-off is better chosen by the number you want to read.

Thresholds are on the stored 0-1 score scale, so a proposal takes effect as fitted. The
embedder's cosine-to-score range is a fixed per-embedder property; the cosine range that
would spread your labels over 0-1 is printed for information only. `--write` changes only
`thresholds.pass` and `thresholds.lane_floor` in the candidate file (the file named by
`--candidate`, `$DIRECT_CANDIDATE_PATH` or `candidate.local.json`; the tracked example is
never modified), after copying it to `candidate.local.json.bak-<UTC stamp>`, and validates
the result with the loader's own rules first. The new content goes into a temp file created
owner-only (`0600`, exclusive create) before anything is written; it takes the candidate file's
own mode and then atomically replaces it, so the profile is never in a wider-mode file than the
original (a stale temp file left by a crashed run is removed first). `--write` is refused
(exit `1`, nothing written)
when the report printed any `WARNING` line, in either mode: it says how many warnings there were
and how to proceed, and `--force` overrides the refusal when you accept them. Exit codes: `0`
report printed (and written when asked), `1` refused, `2` the candidate file could not be read or
written. Re-run
`calibrate` after every embedder change: thresholds fitted on the hash stand-in do not
transfer to a real model.
