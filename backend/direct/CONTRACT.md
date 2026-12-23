# JobScout Direct Sourcing - Foundation Contract

Read this first. Every stream builds on `backend/direct/` without editing
files it does not own. Package name: `direct`; run everything from `backend/`:

```
cd backend
python -m direct --help
python -m pytest tests/direct -q -p no:cacheprovider
```

**Working directory:** `python -m direct ...` (and anything importing
`direct.config.generate_seed`, i.e. `seed-targets` and its test) needs
`cwd=backend` or `PYTHONPATH=backend`, because `direct` and `config` are
top-level packages under `backend/`. From the repo root use
`PYTHONPATH=backend python -m direct status`.

Pipeline: direct ATS APIs -> normalize -> dedupe -> knockout rules -> semantic
score (open models) -> LLM rerank top-30 -> new-PASS digest 4x/day -> agent
claim via MCP -> human-approved submission. **The human submits; this system
never does.**

## 0. Hard rules (a violation is a blocker)

| Rule | Summary |
|------|---------|
| R1 | No code that submits, auto-fills or posts an application. Non-goals: auto-submission, login-walled scraping, bot-wall bypass, paid model APIs. |
| R2 | No login-walled data, no CAPTCHA/Cloudflare/Akamai/DataDome bypass, no UA spoofing, no proxy rotation, no stealth/headless evasion, no session cookies/tokens. On 401/403/429/challenge: record `blocked` / `rate_limited` and move on. |
| R3 | Polite by default: robots.txt per host, honor Retry-After, <= 1 req/s/host, max 3 attempts with exponential backoff, generic User-Agent `JobScoutDirect/1.0 (personal job-search tool)` with no names/emails/usernames, disk cache + conditional requests. All of that is **already implemented in `direct.http.PoliteClient`; use it, never `requests` directly.** |
| R4 | Open models only (bge-small-en-v1.5 via fastembed/sentence-transformers or nomic-embed-text on Ollama; Qwen2.5/Llama3.1 rerank on Ollama; sqlite-vec). Every model-dependent component degrades gracefully with a visible flag (`ctx.degrade(...)`); tests pass without Ollama. |
| R5 | PRIVACY. The repo is PUBLIC. Candidate facts (sponsorship, compensation, skill gaps, claimed skills, resume text) live only in gitignored `backend/direct/candidate.local.json`, read via `direct.config.load_candidate()`. Never write them into tracked files, fixtures, docstrings, comments, logs or test data. Tests use `direct.testing.make_candidate()` (obviously fake values). |
| R6 | Lean runtime: nothing heavy in `backend/requirements.txt`. Optional deps go in `backend/requirements-direct.txt` and are imported lazily inside functions; `import direct` must work without them. |
| R7 | Tests are OFFLINE: recorded, trimmed, synthetic-safe fixtures under `backend/tests/direct/fixtures/<your-stream>/` plus `FakeTransport`. Live requests only during development, only through `PoliteClient`, only inside your budget (section 9). |
| R8 | Never touch git state (no add/commit/stash/checkout/reset/restore/clean/branch). Others edit the same tree; the orchestrator commits. |
| R9 | Edit only files you own (section 10). Anything else -> `shared_file_requests`. Foundation defects -> `foundation_issues` (work around them in your files). |
| R10 | Run only your own tests while working. |

## 1. Schema (SQLite, WAL) - `direct/schema.py`, `direct/store.py`

DB path: `$DIRECT_DB_PATH`, default `backend/direct/direct.db`. Use
`store.open_db(path=None)`; it returns an **autocommit** connection
(`isolation_level=None`, `sqlite3.Row`), applies the schema, enables WAL.

`roles` (PRD columns, in this order): `url PRIMARY KEY, company, title,
location, ats, posted_at, first_seen_at, last_seen_at, closed_at, description,
comp_min, comp_max, verdict, score, reasons (JSON text), embedding (BLOB),
claimed_by, status`.

Additive (non-PRD) columns, all optional for readers: `content_hash`,
`claimed_at`, `external_id`, `embedding_model`, `missing_runs` (consecutive ok
runs the role was absent; drives `reconcile_closed`), `comp_currency` (ISO code
of `comp_min`/`comp_max`, taken from `NormalizedRole.extra["comp_currency"]`; it
is kept together with the figures: a thin re-collect without comp keeps both, new
figures replace both, and the pipeline copies the stored currency back into
`role.extra` when it hydrates stored comp, so knockouts never compare a foreign
currency as if it were the candidate's).

`runs`: `id, started_at, coverage (JSON), pass_count, cut_counts (JSON)`;
additive `finished_at`, `mode`.  `kv(key, value, updated_at)` is a tiny
key/value table for stream state (`store.get_kv/set_kv`), e.g. a digest watermark.

Invariants:

* `first_seen_at` is set once on insert and **never overwritten**. A
  `BEFORE UPDATE OF first_seen_at` trigger aborts any UPDATE that changes it
  (even raw SQL). `upsert_role` never writes it on conflict. Do not use
  `INSERT OR REPLACE` or `DELETE` on `roles` (both bypass the trigger by
  removing the row; a role that disappears is *closed*, never deleted).
* Timestamps are ISO-8601 UTC `YYYY-MM-DDTHH:MM:SSZ` (`models.iso_utc()`
  normalizes datetimes, epochs, date strings). `now` arguments accept those.
* `verdict` and `status` are constrained by CHECK to the vocabularies below.
* Stages never delete rows. Closing is `closed_at` + status, via
  `reconcile_closed`, which **never closes anything when the collector was not
  ok** and needs `min_missing_runs` (default 2) consecutive ok absences.

Store API (all take `conn` first): `upsert_role(role, now, **explicit)` ->
`"inserted"|"updated"`; `get_role(url)`; `list_roles(verdict=None, status=None,
since=None, limit=100, offset=0, *, company=None, include_closed=True)` (newest
first by `first_seen_at`; verdict/status accept a str or list; `reasons` is
returned parsed; `embedding` is omitted unless `include_embedding=True`);
`count_roles(group_by)`; `set_verdict(url, verdict, score, reasons, status)`;
`set_status`; `set_embedding`; `reconcile_closed(company, seen_urls,
collector_ok, now, min_missing_runs=2)`; `claim_role(url, agent, now,
ttl_seconds=900)` (atomic single UPDATE, returns bool; sets status `claimed`;
see "Claim rules" below); `release_role(url, agent=None,
status="digested")`; `heartbeat_claim(url, agent, now)`; `record_run(...)`;
`latest_runs(n)` (JSON parsed, newest first); `transaction(conn)` context
manager; `get_kv/set_kv`.

`upsert_role` keeps stored `description`, `posted_at`, comp when the new data
omits them (list endpoints are often thin) and only touches
`verdict/score/reasons/embedding/embedding_model/status/claimed_*` when you pass
them explicitly.

`kv` key namespaces (one owner each; others must not read-modify-write them):

| key pattern | owner |
|-------------|-------|
| `approval:*`, `approval_fail:*`, `approval_req:*` | 04 mcp-server (approval gate) |
| `claim_lease:*` | legacy (before schema version 2): the holder's lease length; still read as a fallback, no longer written (see `roles.claim_ttl_minutes`) |
| `scheduler.*` (`scheduler.last_digest_at`, `scheduler.last_heartbeat_date`, `scheduler.alarms_last_run_id`, ...; see `direct/scheduler/state.py`) | 05 scheduler-alerts |

Need another additive column? Ask via `foundation_issues`; do not `ALTER` the
shared tables yourself.

### Column formats (the readers: streams 04, 06, 07; the writers: 03, 06)

* `verdict` / `status`: the vocabularies in section 2.
* `score`: REAL on a **0 to 1 scale** (higher is a better fit), NULL when never
  scored; a KNOCKOUT carries `0.0`. The thresholds in `candidate.thresholds`
  (`pass`, `lane_floor`) are on this same scale.
* `reasons`: JSON text holding a **list of objects**
  `{"stage": str, "rule": str, "detail": str, ...extra keys}` (build them with
  `PipelineRole.add_reason` / `set_verdict`; readers get it parsed from
  `get_role` / `list_roles`). `stage` + `rule` form the `cut_counts` key
  `"<stage>.<rule>"`. Readers must tolerate unknown extra keys and an empty
  list; a KNOCKOUT always has at least one reason.
* `embedding` (BLOB) + `embedding_model` (TEXT): **the foundation defines the
  layout, stream 03 writes it, stream 06 (near-duplicate dedupe) and anything
  else read it.** Always use `direct.models.pack_embedding(vector)` /
  `unpack_embedding(blob)`: little-endian float32, **L2-normalised** (unit
  length, so cosine similarity is a plain dot product), no header, dimension =
  `len(blob) // 4`. `embedding_model` is the exact model identifier string that
  produced the vector (for example `BAAI/bge-small-en-v1.5`, or
  `ollama:nomic-embed-text`); only compare two vectors whose `embedding_model`
  is identical and whose lengths match. A stage that cannot embed leaves both
  NULL and calls `ctx.degrade(...)`.
* `description`: employer text, may contain HTML; `content_hash` is computed
  from the normalized text (section 2), not stored text.

### Claim rules (`claim_role`, `release_role`, `heartbeat_claim`)

`claim_role(url, agent, now, ttl_seconds=900)` is ONE atomic UPDATE and
succeeds iff the role is open (`closed_at IS NULL`), its status is not
`applied` / `skipped` / `closed`, **and** at least one holds: nobody holds it;
the holder is the same `agent`; or the holder's `claimed_at` is **older than
`ttl_seconds`**. Consequences streams 04/05 must design for:

* A claim is only a lease. A claim older than the ttl can be taken by another
  agent **even while the role is `awaiting_approval`**, and a successful claim
  (also a re-claim by the same agent) **resets the status to `claimed`**.
* An agent waiting for a human to approve must call `heartbeat_claim(url,
  agent, now)` more often than the ttl (it refreshes `claimed_at`, returns
  False if the agent no longer holds the claim), or choose a ttl long enough
  for the human step. Treat a False from `heartbeat_claim` as "lease lost".
* `release_role(url, agent=None, status="digested")` clears the claim (only
  `agent`'s when given) and moves `claimed` / `awaiting_approval` back to
  `status`; other statuses (applied, skipped, closed) are kept.
* Setting `applied` / `skipped` is done with `set_status`; those roles can never
  be claimed again.

## 2. Vocabulary - `direct/models.py`

* `VERDICTS = PASS, MAYBE, LOW, KNOCKOUT, UNSCORED`
* `STATUSES = new, digested, claimed, awaiting_approval, applied, skipped, closed`
* `COVERAGE_STATUSES = ok, empty, partial, not_found, blocked, rate_limited,
  robots_disallowed, restricted, unsupported, tenant_migrated, timeout, error`
  (`ok`/`empty` = collector did its job; `restricted`/`unsupported` = neutral
  policy states, not alarms; `partial` = a truncated listing that still
  returned roles, set by `coverage_rules.refine_status` when a collector
  reports `error` with roles; only `ok` ever closes roles).
* `Target(company, ats, tier, params, access{robots,tos,enabled,note}, careers_url)`
* `NormalizedRole(url, company, title, location, ats, posted_at, description,
  comp_min, comp_max, external_id, remote, content_hash, extra)` - `posted_at`
  ISO-8601 or None (never invent it); comp is annual whole units, only when
  the employer discloses it (currency in `extra["comp_currency"]`);
  `content_hash` auto-computed by `compute_content_hash(title, location,
  description)` (entities unescaped, tags stripped, whitespace collapsed,
  case folded, sha256).
* `CoverageEntry(company, ats, status, http_status, count, previous_count,
  tenant_used, detail, duration_ms, requests)` - collectors fill identity,
  status, http_status, count, tenant_used, detail; **the pipeline** fills
  `previous_count`, `duration_ms`, `requests`.
* `PipelineRole` wraps a `NormalizedRole` for stages (section 5).

## 3. Collectors - `direct/collectors/`

```python
class Collector(ABC):                     # direct/collectors/base.py
    ats: str; order: int                  # set by the decorator
    def collect(self, target: Target, client: PoliteClient, ctx: CollectContext) -> CollectResult
```

* Register with `@register_collector("<ats>", order=0)`.
* Discovery: `discover_collectors()` imports **every** module in
  `direct.collectors` (except `base` and `_private` names), tolerating import
  errors (see `discovery_errors()`; the sweep copies them into coverage
  `errors`). Name your module `ats_<name>.py` (stream 01) or `portal_<name>.py`
  (stream 02) and it is picked up with no registration anywhere else.
* **Several collectors for one ats** are ordered fallbacks: ascending `order`,
  next one tried only after `unsupported`, `error` or `timeout`. Never after
  `blocked`, `rate_limited`, `robots_disallowed`, `restricted`, `not_found` or
  `tenant_migrated` (no working around refusals; the rest are human alarms).
* All I/O through `client` only. Translate `HttpResult` into a status:
  `res.suggested_status` gives `ok/not_found/blocked/rate_limited/
  robots_disallowed/timeout/error`; refine to `tenant_migrated` (e.g. Workday
  host moved, record the host in `tenant_used`) or `empty` yourself.
  Return a `CollectResult` for every expected failure; unexpected exceptions
  are caught by the pipeline (coverage `error` + exception class) but
  `BudgetExceeded` is never swallowed.
* The pipeline refuses to call a collector for a target that is disabled
  (`access.enabled = false`) or whose `access.tos` is `restricted`/`disallowed`
  (coverage `restricted`, zero requests), and reports `unsupported` when no
  collector exists for the ats (all `playwright` targets today).
* `CollectContext(now, mode, previous_count, flags)`.

### What a collector must return (the pipeline enforces it)

* **`role.company` must equal `target.company`** (leave it empty and the
  pipeline fills it in). `reconcile_closed` and `previous_count` are keyed by
  `target.company`; a role carrying another company string (for example
  `"Acme, Inc."` for target `"Acme"`) would never be closed. The pipeline
  rewrites a mismatch to `target.company` and records `cut_counts`
  `collect.company_rewritten` plus a coverage `errors[]` entry
  (`CompanyMismatch`), but do not rely on that: put display names in
  `extra`.
* **`role.url` is the primary key: non-empty, stable across sweeps (no session
  ids / tracking params) and globally unique.** If two targets yield the same
  URL both are upserted (the second overwrites the first's fields), only the
  first goes through the stages, and `collect.duplicate_url` is counted.
* `title` and `url` must be non-empty strings. A role that is not a
  `NormalizedRole`, or has a missing/blank/non-string `url` or `title`, is
  **dropped** (`cut_counts["collect.invalid_role"]` + a coverage `errors[]`
  entry `InvalidRole`; it never reaches the DB, never aborts other targets and
  does not count as absence). If every role of an `ok` result was invalid the
  target's status becomes `error`, and while roles were dropped as invalid the
  target never closes anything that run. Validate/skip malformed postings in
  your collector (`j.get("title")` may be None) and count them in `detail`.
* If persisting a target's roles raises (database error), that target is rolled
  back as a unit, its coverage becomes `error` with the exception class in
  `detail`, an `errors[]` entry of kind `persist` is added, and the sweep goes
  on with the next target.

### ats names (registry)

`Target.ats` and the string in `@register_collector("<ats>")` must be
**identical** (lowercase `snake_case`, no hyphens or spaces). A target whose
`ats` matches no registered collector is reported `unsupported` (zero
requests), so a typo is visible but never a crash. One name has one owner;
introduce a new name only inside your own owned files and list it in your
report. Current registry:

| ats name | owner | notes |
|----------|-------|-------|
| `greenhouse`, `lever`, `ashby`, `smartrecruiters`, `bamboohr`, `workday` | 01 ats-collectors | `workday` is the CXS JSON API; params `slug`, `wd_instance`, `wd_board`, `host` |
| `eightfold`, `oracle_hcm`, `taleo`, `icims`, `successfactors`, `phenom`, `radancy` and any `portal_<company>` style one-off | 02 hard-portals | name = the vendor in lowercase snake_case. Registered today: `eightfold`, `oracle_hcm` |
| `sitemap_jsonld` | 02 hard-portals | portals that publish a sitemap of posting pages carrying schema.org `JobPosting` JSON-LD (no private API) |
| `portal_unsupported` | 02 hard-portals | a documented "will not collect" marker (robots/ToS/session token); reports `restricted` or `unsupported` with zero requests |
| `playwright` | nobody (reserved) | marks targets that would need a headless browser; no collector exists, they are reported `unsupported` and R2 forbids evasion |

If both 01 and 02 find the same vendor, the stream that created the
`ats_*.py` / `portal_*.py` module owns the name; the other uses an ordered
fallback (`register_collector(name, order=...)`) only for `unsupported` /
`error` / `timeout`, never to get around a refusal.

## 4. Targets and config - `direct/config.py`

`load_targets()` merges `backend/direct/targets/*.json`, precedence
**seed < ats < portals < (other files, alphabetical) < local** (`local.json` is
gitignored). Files are a list or `{"targets": [...]}`; later entries override
earlier ones by `company` key: top-level keys replace, `params` and `access`
merge key-wise (unless `ats` changes, then `params` is replaced). Returns a
`TargetSet` (`for t in ts`, `.get(company)`, `.by_ats()`, `.enabled()`,
`.sources`). `seed.json` is generated: `python -m direct seed-targets`
(`--check` verifies freshness; a test also does). Stream 01 owns `ats.json`,
stream 02 owns `portals.json`; override/extend there, never in `seed.json`.
Workday params: `slug`, `wd_instance`, `wd_board`, `host`.

`load_candidate(path=None)` -> `Candidate`: explicit path (must exist) ->
`$DIRECT_CANDIDATE_PATH` -> `candidate.local.json` -> tracked
`candidate.example.json` (`is_example=True`). Strictly validated (unknown keys,
wrong types, inconsistent values raise `ConfigError` naming the key). Keys
(JSON; `_comment` style keys are ignored):

```
lane_titles[]  title_reject_terms[]
seniority{min,max,junior_terms[],manager_terms[]}   # levels: intern<junior<mid<senior<staff<principal<distinguished
locations{allow_countries[],allow_remote,relocate,reject_terms[]}
work_authorization{needs_sponsorship,refusal_phrases[],clearance_terms[],citizenship_terms[]}
comp{target,relaxed_floor,currency,knockout_when_disclosed_below_floor}
skills{claimed[],in_progress[],never_claim[],hard_gaps[],hard_gap_required_threshold}
thresholds{pass,lane_floor}            # attribute is thresholds.pass_
models{embedder,embedder_name,rerank_model,ollama_host}   # embedder: fastembed|sentence-transformers|ollama|none
profile_text_path  registry_path  notion_snapshot_path
```

(`skills.hard_gaps` is an additive key needed to express hard-gap knockouts;
its semantics, like every scoring rule, belong to stream 03.) `ConfigError` messages name the key path and the expected type or
set only, never the offending value (they reach stdout and public CI logs); do
the same in any message you write about candidate data. Never print or
log candidate values; `python -m direct show-config` prints only file names and
`is_example`. `Candidate.is_example` is copied into coverage
`flags.candidate_is_example` so a run on placeholder data is visible.

## 5. Stages - `direct/stages/`

```python
class Stage(ABC):                          # direct/stages/base.py
    name: str; order: int
    def should_run(self, ctx) -> bool: ...        # optional
    def apply(self, ctx: StageContext, roles: list[PipelineRole]) -> list[PipelineRole]
```

Reserved orders: **5 dedupe, 10 knockouts_title, 15 detail_fetch, 20
knockouts_desc, 30 semantic, 40 rerank** (`STAGE_ORDERS`). Register with
`@register_stage` (class needs `name`, `order`); discovery imports every module
in `direct.stages` tolerantly, instances sorted by `(order, name)`.

Contract:

* `roles` = every role **seen this sweep**. Return the same set (a stage that
  returns a different set is ignored and reported as `ContractViolation`).
  Never delete: exclude with `verdict = "KNOCKOUT"` **and a reason**
  (`pr.set_verdict("KNOCKOUT", stage=..., rule=..., detail=...)`; the pipeline
  adds `knockout_without_reason` as a guard). A lane-title role must never
  be dropped silently; below-threshold is `LOW`/`MAYBE`, not removal.
* Every role starts a run `UNSCORED` with empty `reasons`; `pr.is_new`,
  `pr.prior` (stored row), `pr.content_changed` are provided. A role still
  `UNSCORED` after all stages keeps its stored verdict (so a degraded model
  stage does not erase old results). Later stages skip `pr.knocked_out`.
* May set `verdict/score/status/reasons/embedding/embedding_model/flags`;
  `detail_fetch` may set `pr.role.description/comp_*` (the pipeline refreshes
  `content_hash` and persists). Stored description/comp are hydrated into
  `pr.role` when the list endpoint omitted them, so fetch detail only if
  `not pr.description`.
* Count cuts with `ctx.cut(stage, rule, n=1)` (key `"<stage>.<rule>"`).
* Model/runtime missing -> `ctx.degrade("semantic", "embedder missing")` and
  return roles unchanged (shows in coverage `flags.degraded`).
* `StageContext(conn, candidate, client, now, run_flags, cut_counts, targets,
  mode, degraded, progress)`. `progress` is an optional `progress(stage, done,
  total)` callback (None for library callers); a slow stage reports counts with
  `ctx.tick(stage, done, total)`, a no-op without a callback.
* Knockouts run before any score threshold; all candidate-specific data comes
  from `ctx.candidate`, never from constants in code.

## 6. Sweep / coverage - `direct/pipeline.py`

`run_sweep(conn, targets, collectors, stages, client, candidate, now, mode, *,
run_flags=None, import_errors=None, progress=None)`: the optional `progress`
callback gets counts only (`collect` per target; stages add theirs through
`ctx.tick`); None keeps a library call silent. Per-target isolation; upsert
via store; `reconcile_closed` only when the collector status is exactly `ok`
(an `empty` result never closes); stages in order; persist
verdict/score/reasons; build coverage; `record_run`. `mode` `fast` runs only
tier 0/1 targets. Running twice never changes `first_seen_at`.

Coverage JSON (stored in `runs.coverage`):

```
{schema_version: 1, started_at, mode,
 targets: [CoverageEntry...],
 flags: {candidate_is_example, degraded: ["component: reason", ...],
         run: {flag: scalar},    # scalar ctx.run_flags, e.g. rerank=skipped, semantic_mode=lane_only
         compliance?: {robots_drift, tos_review_stale, tos_unreviewed, verification_stale}},
                                 # only when targets/verified.json has something to say
 request_counts: {host: n}, stages_run: [...],
 errors: [{kind: collector|stage|import|coverage_status|role, ...}],
 summary: {targets, status_counts, roles_seen, new_roles, new_pass, verdict_counts, duration_ms}}
```

Other `errors[].kind` values: `persist` (a target's or a role's storage
failed), `role` (invalid role, company mismatch), `collector`
(`InvalidResult`, a crash).

**A sweep aborted by `BudgetExceeded` records NO run.** `run_sweep` re-raises
it (the CLI prints `aborted: ...` and exits 3); roles collected before the cap
stay upserted, but there is no `runs` row and so no coverage record. For a
budget-limited live check use a generous `--max-requests`, `--targets` to
narrow the sweep, or `--dry-run` (in-memory DB copy) so nothing half-recorded
is left behind.

`pass_count` = PASS roles among roles seen this run; `cut_counts` keys are
`"<stage>.<rule>"` plus `collect.*` / `pipeline.*`. `diff_coverage(prev, cur,
min_previous=1)` returns alarm candidates `{kind, company, ats, status,
previous_status, count, previous_count, detail}` with kind `new_failure`,
`count_drop` (>50%), `tenant_migrated`, `token_404`.

## 7. HTTP and test doubles - `direct/http.py`, `direct/testing.py`

`PoliteClient(transport=None, clock=None, *, cache_dir, min_interval=1.0,
host_intervals, respect_robots, max_attempts=3, max_requests, cache_ttl, ...)`;
`client.get(url, params=, headers=)`, `client.post(url, json=)`. Returns
`HttpResult(status, ok, blocked, rate_limited, robots_disallowed, from_cache,
timed_out, text, json(), headers, url, error, attempts, retry_after,
suggested_status)`; never raises except `BudgetExceeded`. Forbidden headers
(`User-Agent`, `Cookie`, `Authorization`) raise `ValueError`. `client.request_counts`
(per host), `client.total_requests`. robots.txt is matched by an in-repo RFC 9309
matcher (`direct.http.RobotsRules`): `*` wildcards, a trailing `$` anchor,
**longest matching rule wins, Allow wins a tie**, group chosen by the most
specific user-agent token (`JobScoutDirect`, else `*`), `Crawl-delay` honored.
The stdlib `urllib.robotparser` is deliberately NOT used: before Python 3.13 it
ignores wildcards and uses first-match. A robots.txt that answers 401/403/404
is "unavailable" (RFC 9309: allowed), one that cannot be fetched at all (5xx,
network) is treated as disallow. A host that answers 429 is left alone for
its Retry-After; three consecutive 401/403/challenges stop requests to that host.

`FakeTransport().add("GET", "https://x/*", reply(...), ...)` (exact URL, glob
or regex; **pitfall:** a glob is `fnmatch`, so `?` is a single-character
wildcard, not a literal query-string marker: `.../jobs?*` also matches
`.../jobs/1001`. Write `[?]` or pass a compiled regex. reply sequences, last one sticky; `Reply(status, json=|text=|body=|
headers=|exc=)`, `timeout_reply()`, `error_reply()`; auto-304 for matching
ETag; unrouted `robots.txt` -> 404, any other unrouted request raises
`UnroutedRequest`; `.calls`, `.data_calls()`). `FakeClock` never sleeps
(`.sleeps`, `.advance()`).

## 8. Commands - `direct/commands/`

`python -m direct <cmd>` discovers every module in `direct.commands` exposing
`register(subparsers)`. Global options `--db` and `-v/--verbose` work before or
after the command.

* **`--db` and `-v/--verbose` are RESERVED.** The CLI adds them to every
  command (so `status --db x -v` works). Do not declare them yourself: if a
  command does, the CLI keeps your definition, skips its own for that command
  (warning in the log) and the global meaning (`open_db_from_args`, debug
  logging) is lost for that command.
* **Every command module is imported on EVERY `python -m direct` invocation**
  (the parser registers all commands to build `--help`). Keep module top levels
  free of heavy or optional imports (`mcp`, `fastembed`, `sqlite_vec`, `ollama`,
  `requests`): import them inside `run()`; otherwise the command is listed as
  "unavailable commands: ..." in the epilog for everyone who lacks the package
  (R6). A module that raises, calls `sys.exit()` at import, has no `register`
  or whose `register` raises is isolated and reported in the epilog; the other
  commands keep working.
* The handler is `func(args) -> int` (the process exit code); get the DB with
  `direct.cli.open_db_from_args(args)`. Foundation ships `sweep`, `status`, `seed-targets`, `show-config`.
`sweep --fixtures-dir DIR` serves `DIR/routes.json` (list of `{method, url,
status, file|json|text, headers}` or `replies: [...]`) with no network and no
sleeping; `--dry-run` runs against an in-memory copy of the DB (network still
used unless fixtures are given); `--max-requests N` is the live budget cap.

## 9. Test helpers (`tests/direct/conftest.py`) and live-request budgets

Fixtures: `tmp_db` (file WAL connection), `db_path`, `fake_client` (PoliteClient
over `.transport` FakeTransport and `.clock` FakeClock, cache in tmp),
`synthetic_candidate`, `make_role(**overrides)`, `fixed_clock`, `fixed_now`.
An autouse fixture points `DIRECT_DB_PATH`/`DIRECT_CACHE_DIR` at tmp and clears
`DIRECT_CANDIDATE_PATH`. Also `direct.testing.make_candidate(**overrides)`.

**Autouse guards (every test under `tests/direct/`):** `socket.socket.connect`,
`connect_ex`, `socket.getaddrinfo` and `socket.create_connection` raise
`AssertionError("... must be offline")`, and `time.sleep(x)` with `x > 0.05`
raises `AssertionError` (use `FakeClock`, never real waiting). Consequences:
a test that spins real threads must not sleep to wait for them (join them or
use `threading.Event`); anything that needs time to pass uses the injected
clock. The guards patch the current process only: **subprocess tests are not
covered** (for example `subprocess.run([sys.executable, "-m", "direct", ...])`),
so such a test must itself be offline (`--fixtures-dir`, fixture DB via
`DIRECT_DB_PATH`, `DIRECT_CACHE_DIR` in `env`) and must set `cwd=backend`.

Live requests: development only, via `PoliteClient` (use `max_requests=<your
budget>`), cached on disk by default, Workday 429 = back off (never defeat).
Report the count actually used (`client.total_requests`). Record fixtures from
live responses only after trimming them and removing anything not needed.

## 10. Ownership

```
00 foundation: backend/direct/{__init__,__main__,models,schema,store,config,http,testing,pipeline,cli}.py (+ _discovery.py),
   backend/direct/CONTRACT.md, candidate.example.json, collectors/{__init__,base}.py, stages/{__init__,base}.py,
   commands/{__init__,sweep,status,seed_targets,show_config}.py, targets/seed.json,
   backend/tests/direct/{__init__,conftest}.py, backend/tests/direct/test_foundation_*.py, .gitignore (append only),
   backend/requirements-direct.txt
01 ats-collectors: backend/direct/collectors/ats_*.py, backend/direct/stages/detail_fetch.py, backend/direct/targets/ats.json,
   backend/tests/direct/test_ats_*.py, backend/tests/direct/fixtures/ats/**
02 hard-portals: backend/direct/collectors/portal_*.py, backend/direct/targets/portals.json, backend/direct/docs/portals.md,
   backend/tests/direct/test_portal_*.py, backend/tests/direct/fixtures/portals/**
03 scoring: backend/direct/stages/{knockouts,semantic,rerank}.py, backend/direct/scoring/**,
   backend/tests/direct/test_scoring_*.py, backend/tests/direct/fixtures/scoring/**
04 mcp-server: backend/direct/mcp_server/**, backend/direct/commands/{mcp,approve}.py, backend/tests/direct/test_mcp_*.py
05 scheduler-alerts: backend/direct/scheduler/**, backend/direct/commands/{digest,alarms}.py,
   .github/workflows/direct-sweep.yml, backend/tests/direct/test_scheduler_*.py
06 eval-dedupe: backend/direct/stages/dedupe.py, backend/direct/dedupe/**, backend/direct/evalkit/**,
   backend/direct/commands/{eval,import_registry}.py, backend/tests/direct/test_eval_*.py,
   backend/tests/direct/test_dedupe_*.py, backend/tests/direct/fixtures/{eval,dedupe}/**
07 dashboard-coverage: backend/direct/exporters/**, backend/direct/commands/export_coverage.py, backend/routes/direct_routes.py,
   frontend/src/tabs/CoverageTab.jsx, frontend/src/components/Coverage*.jsx, frontend/src/lib/directApi.js,
   frontend/public/direct-coverage.sample.json, backend/tests/direct/test_dashboard_*.py,
   one-line registration edits ONLY in backend/server.py and frontend/src/App.jsx
integrator: CHANGELOG.md, specs/README.md, README.md, docs/direct-sourcing.md,
   backend/config/companies.py (dead-slug fixes only), backend/export_data.py (add total_active only),
   backend/requirements-direct.txt (reconcile), .gitignore
```

Privacy and secrets reminder: tracked files must contain no personal facts
(R5). Tests build synthetic profiles in code.

## 11. Recipes (each example below is executed by the foundation test suite)

### Add a collector (stream 01/02): `backend/direct/collectors/ats_examplehub.py`

<!-- example:collector -->
```python
from direct.collectors.base import Collector, CollectResult, register_collector
from direct.models import CoverageEntry, NormalizedRole

@register_collector("examplehub")
class ExampleHubCollector(Collector):
    def collect(self, target, client, ctx):
        res = client.get(f"https://api.examplehub.test/v1/boards/{target.params['slug']}/jobs")
        if not res.ok:   # blocked / rate_limited / robots_disallowed / not_found / timeout / error
            return CollectResult([], CoverageEntry(target.company, target.ats, res.suggested_status,
                                                   http_status=res.status, detail=res.error or ""))
        roles = [NormalizedRole(url=j["url"], company=target.company, title=j["title"], ats=target.ats,
                                location=j.get("location", ""), posted_at=j.get("posted"),
                                description=j.get("desc", ""), external_id=str(j["id"]))
                 for j in res.json()["jobs"]]
        return CollectResult(roles, CoverageEntry(target.company, target.ats, "ok" if roles else "empty",
                                                  http_status=res.status, count=len(roles)))
```

Test it offline (`backend/tests/direct/test_ats_examplehub.py`; the module path
is `direct.collectors.<file name without .py>`):

<!-- example:collector-test -->
```python
from direct import store
from direct.collectors.ats_examplehub import ExampleHubCollector
from direct.models import Target
from direct.pipeline import run_sweep

URL = "https://api.examplehub.test/v1/boards/acme/jobs"
TARGET = Target("Acme", "examplehub", params={"slug": "acme"})
JOBS = {"jobs": [{"id": 7, "url": "https://examplehub.test/acme/7", "title": "Senior Data Engineer",
                  "location": "Remote", "posted": "2026-12-15", "desc": "Synthetic posting."}]}


def test_ok(tmp_db, fake_client, synthetic_candidate, fixed_now):
    fake_client.transport.add_json("GET", URL, JOBS)          # robots.txt is auto-404 => allowed
    # the collectors argument is {ats: [instances]} or a flat list [instances]
    res = run_sweep(tmp_db, [TARGET], {"examplehub": [ExampleHubCollector()]}, [],
                    fake_client, synthetic_candidate, fixed_now)
    entry = res.coverage["targets"][0]
    assert (entry["status"], entry["count"]) == ("ok", 1)
    assert store.get_role(tmp_db, "https://examplehub.test/acme/7")["title"] == "Senior Data Engineer"


def test_refusal_is_a_coverage_status_not_a_crash(tmp_db, fake_client, synthetic_candidate, fixed_now):
    fake_client.transport.add("GET", URL, 403)
    res = run_sweep(tmp_db, [TARGET], [ExampleHubCollector()], [],            # flat list form
                    fake_client, synthetic_candidate, fixed_now)
    assert res.coverage["targets"][0]["status"] == "blocked"
```

For a bigger payload put a trimmed, synthetic-safe copy under
`backend/tests/direct/fixtures/<stream>/` and load it with
`direct.testing.load_fixture_json(path)`. To test a collector directly (no
store) call `ExampleHubCollector().collect(TARGET, fake_client,
CollectContext(now=fixed_now))` and assert on the returned `CollectResult`.

### Add a stage (stream 03/06): `backend/direct/stages/knockouts.py`

<!-- example:stage -->
```python
from direct.stages.base import Stage, register_stage

@register_stage
class ExampleTitleStage(Stage):
    name, order = "example_title", 10

    def apply(self, ctx, roles):
        for pr in roles:
            if any(t in pr.title.lower() for t in ctx.candidate.title_reject_terms):
                pr.set_verdict("KNOCKOUT", 0.0, stage=self.name, rule="reject_term", detail=pr.title)
                ctx.cut(self.name, "reject_term")
        return roles
```

### Add a command (stream 04/05/06/07): `backend/direct/commands/hello.py`

<!-- example:command -->
```python
def register(subparsers):
    p = subparsers.add_parser("hello", help="example command")
    p.add_argument("--name", default="world")
    p.set_defaults(func=run)

def run(args):
    from direct.cli import open_db_from_args
    conn = open_db_from_args(args)          # honors --db / $DIRECT_DB_PATH
    n = conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0]
    print(f"hello {args.name}: {n} roles")
    return 0                                # process exit code
```

Test it (`backend/tests/direct/test_mcp_hello.py`): call `cli.main` with an
argv list and read stdout with `capsys`. Always pass `--db` a tmp path:

<!-- example:command-test -->
```python
from direct.cli import main


def test_hello(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "t.db"), "hello", "--name", "tester"]) == 0
    assert "hello tester: 0 roles" in capsys.readouterr().out
```

### Test a stage on its own

Build the `StageContext` and `PipelineRole` objects by hand (no sweep needed),
or pass your stage in the `stages` list of `run_sweep`:

<!-- example:stage-test -->
```python
from direct.models import NormalizedRole, PipelineRole, Target
from direct.pipeline import run_sweep
from direct.stages.base import StageContext
from direct.stages.knockouts import ExampleTitleStage


def make_pr(title):
    return PipelineRole(NormalizedRole(url=f"https://jobs.example.test/{title}", company="Acme",
                                       title=title, ats="examplehub"), is_new=True)


def test_stage_directly(tmp_db, fake_client, synthetic_candidate, fixed_now):
    ctx = StageContext(conn=tmp_db, candidate=synthetic_candidate, client=fake_client, now=fixed_now)
    roles = [make_pr("Senior Data Engineer"), make_pr("Data Engineer Intern")]   # synthetic profile rejects "intern"
    out = ExampleTitleStage().apply(ctx, roles)
    assert [pr.verdict for pr in out] == ["UNSCORED", "KNOCKOUT"]
    assert out[1].reasons[0]["stage"] == "example_title" and ctx.cut_counts["example_title.reject_term"] == 1


def test_stage_inside_a_sweep(tmp_db, fake_client, synthetic_candidate, fixed_now):
    class Fixed:                       # a tiny in-test collector: no HTTP at all
        ats = "examplehub"
        def collect(self, target, client, ctx):
            from direct.collectors.base import CollectResult
            from direct.models import CoverageEntry
            return CollectResult([make_pr("Data Engineer Intern").role],
                                 CoverageEntry(target.company, target.ats, "ok"))

    res = run_sweep(tmp_db, [Target("Acme", "examplehub")], {"examplehub": [Fixed()]},
                    [ExampleTitleStage()], fake_client, synthetic_candidate, fixed_now)
    assert res.cut_counts["example_title.reject_term"] == 1
```

### Run your new collector from the CLI (offline, end to end)

1. Put the target in the gitignored `backend/direct/targets/local.json` (your own
   stream's file, `ats.json` / `portals.json`, is for committed targets; local
   wins over everything). Tier 0 or 1 so that `--mode fast` includes it:

<!-- example:e2e-targets -->
```json
{"targets": [{"company": "Acme", "ats": "examplehub", "tier": 1, "params": {"slug": "acme"}}]}
```

2. Create a fixtures directory with a `routes.json` (list of `{method, url,
   status, file|json|text, headers}`; `url` may be a glob) and the payload file
   it names:

<!-- example:e2e-routes -->
```json
[{"method": "GET", "url": "https://api.examplehub.test/v1/boards/acme/jobs", "status": 200, "file": "jobs.json"}]
```

<!-- example:e2e-jobs -->
```json
{"jobs": [{"id": 7, "url": "https://examplehub.test/acme/7", "title": "Senior Data Engineer",
           "location": "Remote", "desc": "Synthetic posting."}]}
```

3. Run it (no network, no sleeping, a scratch DB):

```
cd backend
python -m direct sweep --targets Acme --fixtures-dir /tmp/examplehub-fixtures \
    --mode fast --db /tmp/examplehub.db
python -m direct status --db /tmp/examplehub.db
```

   `--targets` takes case-insensitive names or globs; leave `--fixtures-dir`
   off to make live requests (then also pass `--max-requests N`, see section 9
   and the `BudgetExceeded` note in section 6). Without a
   `candidate.local.json` the run uses the placeholder profile and prints a
   note (`flags.candidate_is_example` in coverage).

## 12. Foundation hardening - additive, nothing above changed for existing callers

* **Candidate in the collector context.** `CollectContext.candidate` (default
  `None`) is the run's `Candidate`; `run_sweep` fills it. Read lane titles from
  it instead of loading the config yourself. The Workday collector does:
  precedence is constructor `lane_titles`, `ctx.flags['lane_titles']`,
  `target.params['search_terms']`, `ctx.candidate.lane_titles`, then the single
  fallback term (a hand-built context without a candidate no longer reads
  `candidate.local.json`).
* **Client.** `client.get/post/request(..., max_attempts=N)` limits the attempts
  of that call; it can lower the client's policy, never raise it (R3), and is
  clamped to at least 1. `client.robots_allows(url) -> bool` answers from the
  cached robots file without requesting the page; it is False when robots
  cannot be had (unreachable, rate limited, challenge) and True without any
  request when `respect_robots=False`.
* **Store.** `store.delete_kv(conn, key) -> bool`. Schema version 2 adds
  `roles.claim_ttl_minutes` (additive; the upgrade is `ensure_schema`, no data
  is touched): `claim_role(..., *, claim_ttl_minutes=None)` stores the given
  value or `ttl_seconds` rounded up to whole minutes, `set_claim_ttl(conn, url,
  agent, minutes)` changes the holder's lease, `release_role` clears it. The MCP
  tools keep the holder's lease there (no more `claim_lease:*` kv rows) and
  still honour a legacy kv lease for claims made before the upgrade.
* **Reasons for every verdict.** A role a stage leaves `UNSCORED` keeps its
  stored verdict/score, but the reasons the stages added are now stored. If an
  earlier run stored a real verdict, the new reasons are appended to the stored
  ones (exact duplicates skipped); otherwise they replace them. An `UNSCORED`
  role with no reasons keeps what is stored.
* **Atomic stages.** `run_sweep` runs every stage inside a SQLite savepoint and
  snapshots what a stage may change in memory. A stage that raises has its
  database writes rolled back and its in-memory changes restored (verdict,
  score, reasons, status, embedding, flags, `pr.role` fields, `cut_counts`,
  `run_flags`, `degraded`); coverage `errors` gets `{kind: "stage", stage, error,
  detail, rolled_back}` and `flags.degraded` a note, and the sweep goes on with
  the next stage. `rolled_back` is false only when the stage destroyed its own
  savepoint (an explicit COMMIT/ROLLBACK), in which case nothing could be
  undone. `BudgetExceeded` also rolls the stage back and then aborts the sweep as
  before. A stage must therefore not `COMMIT` or `ROLLBACK` itself; `with
  store.transaction(conn)` inside a stage is fine (it joins the savepoint).
* **Read-only opener.** `store.open_db_readonly(path=None)` opens an existing
  database with the SQLite `mode=ro` URI (plus `query_only`): any write raises
  `OperationalError: attempt to write a readonly database`. It never creates the
  file, never migrates, never changes the journal mode. A WAL database needs the
  reader to be able to read (and normally create) `-shm`; for a reader in a
  read-only directory use `store.snapshot_readonly_copy(dest)` (a consistent
  non-WAL `VACUUM INTO` copy, replaced atomically). The four MCP read tools
  (`list_new_pass`, `search_roles`, `get_role`, `coverage_report`) open it; the
  write tools open the normal connection. `DIRECT_MCP_READ_ONLY=1` (or
  `build_server(read_only=True)`) registers only the read tools and refuses the
  rest with `read_only`. The split deployment is in
  `direct/mcp_server/README.md`.
