export const meta = {
  name: 'direct-followups',
  description: 'Product-driven build of PRDs #158-#161 (Direct Sourcing follow-ups): one worktree and branch per PRD, slice-by-slice TDD, independent audit, repair, recheck, then a trial merge of all four',
  whenToUse: 'Implement the four Direct Sourcing follow-up PRDs as separate reviewable branches stacked on PR #157',
  phases: [
    { title: 'Build and audit', detail: 'Per PRD: build in its own worktree and branch, adversarial audit, repair if needed, recheck' },
    { title: 'Merge check', detail: 'Trial-merge all four branches onto the PR 1 tip in a scratch worktree, run the full suite, report conflicts' },
  ],
}

const BASE = 'claude/direct-sourcing-pipeline'
const SCRATCH = '/tmp/claude-0/s/422929902088/scratchpad'

// ---- RESUME CHECKPOINT: two builds were paused part-way; their work is pushed. Nothing else is cached. ----
const RESUME_NOTE = {
  159: '\n\nRESUME NOTE: a previous attempt was paused for a usage limit. Branch origin/claude/direct-safe-profile-mode already holds slices 1-3 (public export mode and publication guard; candidate profile from a CI secret; encrypted state or switched off with an alarm). They are pushed and were passing their tests, but are NOT audited. Do NOT create the branch from the base. Run: git fetch origin claude/direct-safe-profile-mode && git checkout -q -B claude/direct-safe-profile-mode origin/claude/direct-safe-profile-mode . Confirm the existing slices still pass, then continue with slices 4-6 in order (workflow wiring, doctor, init plus import-registry --dry-run). Return the structured result for the WHOLE PRD (all six slices, every AC bullet).',
  158: '\n\nRESUME NOTE: a previous attempt was paused for a usage limit. Branch origin/claude/direct-honest-scoring already holds slices 1-3 (title-only marker end to end, detail-fetch priority, check-models) plus a WIP commit for slice 4 (label loop) whose 15 tests passed at pause time but which nobody reviewed. Do NOT create the branch from the base. Run: git fetch origin claude/direct-honest-scoring && git checkout -q -B claude/direct-honest-scoring origin/claude/direct-honest-scoring . Review slice 4 against the PRD (resumable, stdin-driven, gitignored labels file, shows reason codes not full descriptions by default) and finish it if needed, then do slice 5 (calibrate). The WIP changed .gitignore from the single line backend/direct/candidate.local.json to the pattern backend/direct/*.local.* : confirm that still ignores candidate.local.json and does not hide any tracked file. Return the structured result for the WHOLE PRD (all five slices, every AC bullet).',
}
const TRAILERS = 'Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_01K1x12w2BDS3WoeBjJdwN8d'

const SHARED = `You are building ONE follow-up PRD for JobScout Direct Sourcing using product-driven development (PRD -> vertical slices -> test-first). Repository: narendranathe/job-scout (PUBLIC on GitHub). Your working directory is an ISOLATED git worktree created just for you. Never touch /home/user/job-scout (the main checkout) and edit only files under the path printed by: git rev-parse --show-toplevel . Use relative paths. Scratch files go in ${SCRATCH}.

CONTEXT: PR #157 (branch ${BASE}) adds the package backend/direct. Read backend/direct/CONTRACT.md and docs/direct-sourcing.md first. It is not merged, so your work is STACKED on it: your base is origin/${BASE}; the orchestrator will open your PR against that branch. The repo owner also runs a separate v4 roadmap (issue #133 and children #134-#155) and PR #156. Do not touch what those own: the legacy scraper and search routes, the "jobscout" CLI, corpus export, the CI test workflow (#134), repo hygiene such as tracked node_modules (#135), frontend vitest (#136). Before building, list open issues and PRs (gh api 'repos/narendranathe/job-scout/issues?state=open&per_page=100' --jq '.[] | "#\\(.number) \\(.title)"') and record any overlap with your slices in overlap_notes; if a slice is already delivered elsewhere, skip it and say so.

PRODUCT-DRIVEN DEVELOPMENT: read your PRD with  gh api repos/narendranathe/job-scout/issues/<N> --jq .body . The PRD is the source of truth. Work through its slices in the order given. For each slice: write a failing test first, implement the smallest change that makes it pass, run the tests, then commit (one commit per slice). A slice is done only when its tests pass and the PRD acceptance criteria that concern it are demonstrated by a test or a command you ran. Number the PRD's Acceptance bullets AC1, AC2, ... in order and report each one.

GIT. First command: git fetch origin ${BASE} && git checkout -q -b <your branch> origin/${BASE}. Commit message: "direct: <imperative summary> (PRD #N, slice K)", a blank line, an optional short body, a blank line, then exactly these two trailer lines:
${TRAILERS}
Push your own branch when done (pushing after each slice is fine): git push -u origin <your branch>. You may NOT: push to main, to ${BASE} or to any other branch; force-push; rebase; delete branches; open PRs; comment on GitHub (the orchestrator does that). Put no model identifier anywhere except those trailers.

HARD RULES (a violation is a blocker):
R1 Human approval before any submission. Never build code that submits, auto-fills or posts an application.
R2 No login-walled data and no bot-wall bypass: no CAPTCHA/Cloudflare/Akamai bypass, user-agent spoofing, proxy rotation, stealth tricks or cookies from a logged-in session. On 401/403/429/challenge record a coverage status and move on.
R3 Network only through direct.http.PoliteClient (robots.txt, per-host rate limit, backoff, cache, honest generic User-Agent with no personal details).
R4 Open-source models only; every model dependency degrades visibly when missing.
R5 PRIVACY: the repo is public. Real candidate facts (visa or sponsorship status, compensation, skills, resume text, names, emails) never appear in tracked files, tests, fixtures, docs, logs, commit messages or issue text. Tests use synthetic profiles with obviously fake values; sentinel strings such as SECRETVALUE123 are fine.
R6 Lean runtime: nothing heavy in backend/requirements.txt. Optional dependencies go in backend/requirements-direct.txt and are imported lazily.
R7 Tests are offline and deterministic: no network, no real sleeping, no dependence on today's date (inject a clock).
R8 Backwards compatible and additive: existing callers and tests keep working unless the PRD says otherwise. Keep edits inside the files your PRD owns (listed below). A tiny hook in a file owned by another PRD is allowed only when unavoidable (keep it under 10 lines and say so in overlap_notes). Put new logic in new modules.
R9 Docs: add or extend ONE clearly headed section for your PRD at the end of docs/direct-sourcing.md (and CONTRACT.md if you change a contract). Do not edit CHANGELOG.md or specs/README.md (the orchestrator does).
R10 Before your final push run the whole backend suite: cd backend && python3 -m pytest -q -p no:cacheprovider . The only acceptable failures are the 4 that fail on main today: tests/test_profile_default_resume.py::test_post_profile_correct_bearer_passes and the three date-sensitive tests in tests/test_roster_routes.py. Anything else must be fixed.
Optional dependencies installed with pip in this container are fine for local validation but are not part of the repo.

Return the structured result honestly. If something is not done or not verified, say so; do not claim success you did not observe by running code.`

const STR_ARR = { type: 'array', items: { type: 'string' } }
const BUILD_RESULT = {
  type: 'object',
  properties: {
    prd: { type: 'integer' },
    branch: { type: 'string' },
    head_sha: { type: 'string' },
    pushed: { type: 'boolean' },
    summary: { type: 'string' },
    commits: { type: 'array', items: { type: 'object', properties: { sha: { type: 'string' }, subject: { type: 'string' } }, required: ['sha', 'subject'] } },
    slices: { type: 'array', items: { type: 'object', properties: { n: { type: 'integer' }, title: { type: 'string' }, done: { type: 'boolean' }, evidence: { type: 'string' } }, required: ['n', 'title', 'done', 'evidence'] } },
    acceptance: { type: 'array', items: { type: 'object', properties: { id: { type: 'string' }, text: { type: 'string' }, met: { type: 'boolean' }, evidence: { type: 'string' } }, required: ['id', 'text', 'met', 'evidence'] } },
    tests: { type: 'object', properties: { command: { type: 'string' }, passed: { type: 'integer' }, failed: { type: 'integer' }, only_baseline_failures: { type: 'boolean' }, new_tests: { type: 'integer' } }, required: ['command', 'passed', 'failed', 'only_baseline_failures', 'new_tests'] },
    files_changed: STR_ARR,
    live_requests_made: { type: 'integer' },
    live_findings: STR_ARR,
    overlap_notes: STR_ARR,
    deviations: STR_ARR,
    follow_ups: STR_ARR,
  },
  required: ['prd', 'branch', 'head_sha', 'pushed', 'summary', 'commits', 'slices', 'acceptance', 'tests', 'files_changed', 'overlap_notes', 'deviations', 'follow_ups'],
}
const VERIFY_RESULT = {
  type: 'object',
  properties: {
    prd: { type: 'integer' },
    verdict: { type: 'string', enum: ['verified', 'needs_repair'] },
    head_sha_audited: { type: 'string' },
    tests_rerun: { type: 'object', properties: { passed: { type: 'integer' }, failed: { type: 'integer' }, only_baseline_failures: { type: 'boolean' } }, required: ['passed', 'failed', 'only_baseline_failures'] },
    acceptance_check: { type: 'array', items: { type: 'object', properties: { id: { type: 'string' }, met: { type: 'boolean' }, evidence: { type: 'string' } }, required: ['id', 'met', 'evidence'] } },
    files_outside_scope: STR_ARR,
    privacy_findings: STR_ARR,
    adversarial_probes: { type: 'array', items: { type: 'object', properties: { probe: { type: 'string' }, broke_it: { type: 'boolean' }, detail: { type: 'string' } }, required: ['probe', 'broke_it', 'detail'] } },
    findings: { type: 'array', items: { type: 'object', properties: { severity: { type: 'string', enum: ['blocker', 'major', 'minor'] }, category: { type: 'string' }, file: { type: 'string' }, detail: { type: 'string' }, fix_hint: { type: 'string' } }, required: ['severity', 'category', 'file', 'detail', 'fix_hint'] } },
  },
  required: ['prd', 'verdict', 'head_sha_audited', 'tests_rerun', 'acceptance_check', 'files_outside_scope', 'privacy_findings', 'adversarial_probes', 'findings'],
}
const MERGE_RESULT = {
  type: 'object',
  properties: {
    merge_order: STR_ARR,
    trial_merges: { type: 'array', items: { type: 'object', properties: { branch: { type: 'string' }, clean: { type: 'boolean' }, conflict_files: STR_ARR, resolution_notes: { type: 'string' } }, required: ['branch', 'clean', 'conflict_files', 'resolution_notes'] } },
    suite_after_all: { type: 'object', properties: { passed: { type: 'integer' }, failed: { type: 'integer' }, only_baseline_failures: { type: 'boolean' }, failing_tests: STR_ARR }, required: ['passed', 'failed', 'only_baseline_failures', 'failing_tests'] },
    semantic_conflicts: STR_ARR,
    recommendation: { type: 'string' },
  },
  required: ['merge_order', 'trial_merges', 'suite_after_all', 'semantic_conflicts', 'recommendation'],
}

// ---- the four PRDs (order = priority; 2 agents run at a time) ----
const PRDS = [
  {
    n: 159, key: 'safe-profile', branch: 'claude/direct-safe-profile-mode', budget: 0,
    owns: 'backend/direct/exporters/**; backend/direct/config.py (profile loading from a secret only); backend/direct/commands/{doctor,init,import_registry}.py (import_registry already exists: only ADD --dry-run); .github/workflows/direct-sweep.yml; backend/direct/scheduler/state.py (encrypted state); new modules under backend/direct/safe/**; tests backend/tests/direct/test_safe_*.py with fixtures under backend/tests/direct/fixtures/safe/',
    body: `PRD #159 - safe real-profile mode, publication stance and first-run doctor. Branch: claude/direct-safe-profile-mode. Slices 1-6 as written in the PRD. Extra guidance: (1) the public export mode uses an explicit ALLOW-LIST of fields, never a deny-list; (2) the leak test must seed a synthetic profile and posting text with unique sentinel strings and scan every file written under frontend/public paths and the artifact staging directory; (3) for encrypted state use openssl (enc -aes-256-cbc -pbkdf2 -salt with the passphrase read from an environment variable, never from argv) and prove the round trip with a test that shells out only if openssl is present (skip with a reason otherwise); (4) validate the workflow YAML with yaml.safe_load, and with actionlint only if it is already installed (do not install anything); (5) doctor must run fully offline and work against a temp database; (6) init must write mode 0600, read input via getpass for values that are sensitive, and never echo them. Live requests: 0.`,
  },
  {
    n: 158, key: 'honest-scoring', branch: 'claude/direct-honest-scoring', budget: 0,
    owns: 'backend/direct/stages/semantic.py (marker only); backend/direct/stages/detail_fetch.py (priority order); backend/direct/scheduler/digest.py (marker display); backend/direct/mcp_server/tools.py (scored_with field only); backend/direct/scoring/REASONS.md and new modules under backend/direct/scoring/ (calibration.py, labels.py, modelcheck.py); backend/direct/commands/{check_models,label,calibrate}.py; tests backend/tests/direct/test_honest_*.py with fixtures under backend/tests/direct/fixtures/honest/. Do NOT edit backend/direct/exporters/** (PRD #159 owns it): the marker travels as a reason code, which private-mode export already carries.',
    body: `PRD #158 - honest scoring: title-only marker, real-model check and calibration tooling. Branch: claude/direct-honest-scoring. Slices 1-5 as written in the PRD. Extra guidance: (1) for check-models, first try to run the REAL fastembed bge-small-en-v1.5 path in this container: pip install fastembed (local validation only, do not add it to requirements.txt) and attempt the model download; HuggingFace may be blocked here. Report the outcome honestly in live_findings (worked / blocked and the error). Tests must pass offline with fakes either way; the real-model test sits behind the pytest marker real_models, registered in the pytest config if needed, and skipped by default. (2) Labels are stored in a gitignored local file: add its pattern to .gitignore (a one-line edit is allowed). (3) calibrate must refuse with fewer than 30 labels and always print a hold-out check. (4) The label loop reads from stdin so it is testable with piped input. Live requests: 0.`,
  },
  {
    n: 161, key: 'hardening', branch: 'claude/direct-foundation-hardening', budget: 0,
    owns: 'backend/direct/http.py; backend/direct/store.py; backend/direct/schema.py; backend/direct/pipeline.py; backend/direct/collectors/base.py (CollectContext); backend/direct/collectors/ats_workday.py (use the candidate for search terms); backend/direct/mcp_server/{server,approval}.py and a small connection-opening helper change in backend/direct/mcp_server/tools.py; backend/direct/CONTRACT.md; tests backend/tests/direct/test_hardening_*.py',
    body: `PRD #161 - foundation and MCP hardening. Branch: claude/direct-foundation-hardening. Slices 1-6 as written in the PRD. Extra guidance: (1) every change is additive and backwards compatible; add a migration test that builds a database with the schema from origin/${BASE} (create it from that revision's schema.py in a temp dir or a stored fixture) and upgrades it without data loss; (2) the savepoint per stage must roll back a crashed stage's mutations and record a stage error in coverage while the sweep continues (test with a stage that writes then raises); (3) the read-only opener must really be read-only at the SQLite level (mode=ro URI) and the MCP read tools must work with it; document the split deployment in the MCP README; (4) existing tests may only be changed where the PRD deliberately changes an API, and each such change must be listed in deviations. Live requests: 0.`,
  },
  {
    n: 160, key: 'coverage-breadth', branch: 'claude/direct-coverage-breadth', budget: 150,
    owns: 'backend/direct/models.py (add coverage statuses only); new module backend/direct/coverage_rules.py (all new rule logic lives here; the pipeline hook is at most 10 lines in backend/direct/pipeline.py); backend/direct/scheduler/alarms.py (new alarm types); backend/direct/commands/verify_targets.py; backend/direct/targets/** (verified.json, ats.json and portals.json entries); NEW collector files only (backend/direct/collectors/ats_*.py or portal_*.py that do not exist yet); backend/direct/docs/portals.md; tests backend/tests/direct/test_breadth_*.py with fixtures under backend/tests/direct/fixtures/breadth/',
    body: `PRD #160 - coverage breadth and rot-proofing. Branch: claude/direct-coverage-breadth. Slices 1-5 as written in the PRD. Extra guidance: (1) slice 5 is decision-first: write the dated robots/terms decision row for each of Taleo, iCIMS, SuccessFactors, Phenom and Radancy BEFORE any collector code, with evidence (robots.txt lines, public terms URL and a short paraphrase). Build a collector only where a compliant public endpoint exists; delivering zero collectors with five documented decisions is acceptable and must be reported plainly; (2) the verification pass (slice 2) spends at most 150 live requests in total through PoliteClient, prefers non-Workday employers first, and stops a host at the first 429; record how many requests you actually used and what you found (live_findings) honestly, including targets that turned out dead or moved; (3) slice 3: triage all 28 Playwright targets, recording for each either a new target or an explicit unsupported entry with reason and careers URL; (4) do not edit existing collectors; (5) results files must validate against a schema checked by a test. Live budget: 150 requests.`,
  },
]

function buildPrompt(p, extra) {
  return SHARED + '\n\nYOUR PRD: ' + p.body + '\n\nFILES YOU OWN (everything else is read-only): ' + p.owns + '\n\nLive-request budget: ' + p.budget + '. Branch name: ' + p.branch + '.\n\nWhen finished, return the structured result: head_sha of your last commit, pushed=true only if the push succeeded, one commit entry per commit, one slice entry per PRD slice, one acceptance entry per PRD Acceptance bullet (AC1..), the test command and counts of the full backend suite, files changed relative to origin/' + BASE + ', overlap_notes, deviations and follow_ups.' + (extra || '')
}
function verifyPrompt(p, build, label) {
  return `You are an ADVERSARIAL AUDITOR for PRD #${p.n} (${p.key}). You did not write this code. Assume it is wrong until you prove otherwise. You may NOT commit, push or edit tracked files (scratch scripts go in ${SCRATCH}). Your working directory is an isolated git worktree; never touch /home/user/job-scout.

${SHARED}

PRD: read it with  gh api repos/narendranathe/job-scout/issues/${p.n} --jq .body
FILES THE BUILDER MAY EDIT: ${p.owns}
BUILDER REPORT (${label}; claims, not facts):
${JSON.stringify(build, null, 1)}

DO:
1. Get the branch: git fetch origin ${BASE} ${p.branch} && git checkout -q --detach FETCH_HEAD (the branch fetch must come last so FETCH_HEAD is the branch tip; confirm with git rev-parse HEAD against the reported head_sha). Report the sha you audited.
2. Review the whole diff: git diff origin/${BASE}...HEAD . Read the changed files, not only the diff hunks.
3. Run the whole backend suite: cd backend && python3 -m pytest -q -p no:cacheprovider . The only acceptable failures are the 4 baseline ones listed in rule R10. Run the new tests a second time, and once with network disabled (HTTP_PROXY/HTTPS_PROXY/ALL_PROXY=http://127.0.0.1:9) to prove they are offline.
4. For EACH acceptance bullet of the PRD (AC1..), decide met true/false with evidence (file:line, test name or command output). It is met only if a test or run demonstrates it.
5. Check product-driven development evidence: git log origin/${BASE}..HEAD shows one commit per slice, each with tests; flag slices with no test.
6. Scope: list files changed that are outside the builder's owned files (files_outside_scope) and judge whether each is justified.
7. Privacy audit of every added line (git diff origin/${BASE}...HEAD): any real-looking personal facts, emails, names, comp or visa statements, secrets, local machine paths. Synthetic sentinel values are fine.
8. Hard rules R1-R10: any submit/auto-fill code, bot-wall evasion, raw network calls outside PoliteClient, heavy mandatory dependency, test touching network or the clock, edits to CHANGELOG.md or specs/README.md.
9. Try to BREAK it: at least 3 adversarial probes against the central behaviour of this PRD (malformed input, empty input, hostile strings, concurrency, boundary values), run with small python snippets from backend/. Record each.
Findings: blocker (violates a rule or an acceptance bullet, or crashes), major (wrong behaviour likely or an untested path), minor. Verdict "verified" only if no blocker/major and every acceptance bullet is met.`
}
function repairPrompt(p, build, verify) {
  return SHARED + '\n\nYOUR PRD: ' + p.body + '\n\nFILES YOU OWN: ' + p.owns + '\n\nYou are the REPAIR agent for PRD #' + p.n + '. An independent auditor found problems on branch ' + p.branch + '. FIRST: git fetch origin ' + BASE + ' ' + p.branch + ' && git checkout -q -B ' + p.branch + ' origin/' + p.branch + ' (so you continue the same branch; your pushes are fast-forward only). Fix every item below with a regression test that fails before the fix and passes after, one commit per fix (same message format, slice number = the slice affected). Do not widen scope. Re-run the whole backend suite (R10) and push.\n\nBLOCKER/MAJOR FINDINGS:\n' + JSON.stringify(verify.findings.filter(f => f.severity !== 'minor'), null, 1) + '\n\nUNMET ACCEPTANCE:\n' + JSON.stringify(verify.acceptance_check.filter(a => !a.met), null, 1) + '\n\nPRIVACY FINDINGS:\n' + JSON.stringify(verify.privacy_findings, null, 1) + '\n\nOUT-OF-SCOPE FILES TO JUSTIFY OR REVERT:\n' + JSON.stringify(verify.files_outside_scope, null, 1) + '\n\nPREVIOUS BUILDER REPORT (for context):\n' + JSON.stringify({ commits: build.commits, tests: build.tests }, null, 1) + '\n\nReturn the structured result for the whole PRD again (all slices, all AC bullets re-evaluated honestly).'
}

// ================================================================= RUN
phase('Build and audit')
log('PRDs in priority order: ' + PRDS.map(p => '#' + p.n + ' ' + p.key).join(', ') + ' (2 agents at a time, each in its own worktree)')
const results = await pipeline(
  PRDS,
  // 1: build (one retry that continues from the pushed branch)
  async (p) => {
    let build = await agent(buildPrompt(p, RESUME_NOTE[p.n] || ''), { label: 'build-' + p.n + '-' + p.key, phase: 'Build and audit', schema: BUILD_RESULT, effort: 'high', isolation: 'worktree' })
    if (!build) {
      log('PRD #' + p.n + ': build agent died; retrying once, continuing from the pushed branch if it exists')
      build = await agent(buildPrompt(p, '\n\nNOTE: a previous attempt died part-way. If origin/' + p.branch + ' exists, start from it (git fetch origin ' + p.branch + ' && git checkout -q -B ' + p.branch + ' origin/' + p.branch + ') instead of creating the branch from the base, keep what is sound, and finish the remaining slices.'), { label: 'build-' + p.n + '-retry', phase: 'Build and audit', schema: BUILD_RESULT, effort: 'high', isolation: 'worktree' })
    }
    return { p, build }
  },
  // 2: adversarial audit (one retry)
  async (r, p) => {
    if (!r.build) { log('PRD #' + p.n + ': build failed twice; nothing to audit'); return { ...r, verify: null } }
    if (!r.build.pushed) log('PRD #' + p.n + ': WARNING build reports pushed=false; the audit will fetch whatever is on origin')
    let verify = await agent(verifyPrompt(p, r.build, 'first build'), { label: 'audit-' + p.n, phase: 'Build and audit', schema: VERIFY_RESULT, effort: 'high', isolation: 'worktree' })
    if (!verify) verify = await agent(verifyPrompt(p, r.build, 'first build'), { label: 'audit-' + p.n + '-retry', phase: 'Build and audit', schema: VERIFY_RESULT, effort: 'high', isolation: 'worktree' })
    return { ...r, verify }
  },
  // 3: repair + recheck
  async (r, p) => {
    if (!r.build) return { ...r, repair: null, recheck: null }
    if (!r.verify) { log('PRD #' + p.n + ': auditor failed twice; branch is UNAUDITED'); return { ...r, repair: null, recheck: null } }
    const bad = r.verify.findings.filter(f => f.severity !== 'minor')
    const unmet = r.verify.acceptance_check.filter(a => !a.met)
    if (!bad.length && !unmet.length && !r.verify.privacy_findings.length) { log('PRD #' + p.n + ': audited clean'); return { ...r, repair: null, recheck: null } }
    log('PRD #' + p.n + ': ' + bad.length + ' blocker/major, ' + unmet.length + ' unmet AC, ' + r.verify.privacy_findings.length + ' privacy notes; repairing')
    const repair = await agent(repairPrompt(p, r.build, r.verify), { label: 'repair-' + p.n, phase: 'Build and audit', schema: BUILD_RESULT, effort: 'high', isolation: 'worktree' })
    if (!repair) { log('PRD #' + p.n + ': repair agent died; findings remain OPEN'); return { ...r, repair: null, recheck: null } }
    const recheck = await agent(verifyPrompt(p, repair, 'after repair; previously failing items: ' + JSON.stringify(bad.map(f => f.detail.slice(0, 120)))), { label: 'recheck-' + p.n, phase: 'Build and audit', schema: VERIFY_RESULT, effort: 'high', isolation: 'worktree' })
    if (!recheck) log('PRD #' + p.n + ': recheck failed; repair is UNVERIFIED')
    else if (recheck.verdict !== 'verified') log('PRD #' + p.n + ': still needs repair after one round; leaving OPEN (no further loops by design)')
    return { ...r, repair, recheck }
  },
)
const done = results.filter(Boolean)
const lost = PRDS.filter(p => !done.find(x => x.p.n === p.n)).map(p => '#' + p.n)
if (lost.length) log('WARNING: no result at all for ' + lost.join(', '))
const summary = done.map(r => {
  const final = r.recheck || r.verify
  const head = (r.repair || r.build) ? (r.repair || r.build).head_sha : null
  return { prd: r.p.n, key: r.p.key, branch: r.p.branch, head, built: !!r.build, audited: !!final, verified: !!final && final.verdict === 'verified', open: final ? final.findings.filter(f => f.severity !== 'minor').length : null }
})
log('State: ' + summary.map(s => '#' + s.prd + (s.verified ? ':verified' : s.built ? ':OPEN' : ':FAILED')).join(' '))

phase('Merge check')
const branchesToMerge = done.filter(r => r.build && r.build.pushed !== false).map(r => r.p.branch)
let merge = null
if (branchesToMerge.length > 1) {
  merge = await agent(`You are the MERGE CHECKER. ${branchesToMerge.length} branches were built in parallel, each stacked on origin/${BASE}. Find out now whether they can be merged together and still work. You may NOT push anything, open PRs or comment on GitHub; everything you do stays in this isolated worktree. Never touch /home/user/job-scout.

BRANCHES IN PRIORITY ORDER: ${JSON.stringify(branchesToMerge)}

DO:
1. git fetch origin ${BASE} ${branchesToMerge.join(' ')} ; then create a local scratch branch from origin/${BASE}: git checkout -q -b scratch-merge origin/${BASE}.
2. Merge the branches one at a time in the order given: git merge --no-edit origin/<branch>. For each, record whether it merged cleanly and, if not, which files conflicted. When a merge conflicts, resolve it minimally and sensibly in the scratch branch (keep both sides' intent; docs sections are additive), commit it, and describe the resolution in resolution_notes.
3. After all merges run the whole backend suite: cd backend && python3 -m pytest -q -p no:cacheprovider . The only acceptable failures are the 4 baseline ones (tests/test_profile_default_resume.py::test_post_profile_correct_bearer_passes and three in tests/test_roster_routes.py). List any other failure.
4. Look for SEMANTIC conflicts that textual merging hides: two branches changing the same function contract, duplicated registrations or CLI command names, coverage status vocabularies, migrations that both add columns, docs sections that contradict each other. Report each in semantic_conflicts.
5. recommendation: the merge order you advise, and for each branch whether it needs a follow-up commit (merge of the base or another branch into it) before it can be merged independently.
Return the structured result.`, { label: 'merge-check', phase: 'Merge check', schema: MERGE_RESULT, effort: 'high', isolation: 'worktree' })
} else {
  log('Fewer than two branches to merge; skipping the merge check')
}

return {
  summary,
  prds: done.map(r => {
    const last = r.repair || r.build
    return {
      prd: r.p.n, key: r.p.key, branch: r.p.branch,
      build: r.build ? { head_sha: r.build.head_sha, pushed: r.build.pushed, summary: r.build.summary, commits: r.build.commits, slices: r.build.slices, tests: r.build.tests, acceptance: r.build.acceptance, overlap_notes: r.build.overlap_notes, deviations: r.build.deviations, follow_ups: r.build.follow_ups, live_requests_made: r.build.live_requests_made, live_findings: r.build.live_findings, files_changed: r.build.files_changed.length } : null,
      audit: r.verify ? { verdict: r.verify.verdict, sha: r.verify.head_sha_audited, tests: r.verify.tests_rerun, unmet: r.verify.acceptance_check.filter(a => !a.met).map(a => a.id), findings: r.verify.findings, privacy: r.verify.privacy_findings, outside_scope: r.verify.files_outside_scope, probes_broke_it: r.verify.adversarial_probes.filter(x => x.broke_it).length } : null,
      repaired: r.repair ? { head_sha: r.repair.head_sha, pushed: r.repair.pushed, tests: r.repair.tests, commits: r.repair.commits } : null,
      recheck: r.recheck ? { verdict: r.recheck.verdict, sha: r.recheck.head_sha_audited, unmet: r.recheck.acceptance_check.filter(a => !a.met).map(a => a.id), findings: r.recheck.findings, privacy: r.recheck.privacy_findings } : null,
      final_head: last ? last.head_sha : null,
    }
  }),
  merge,
}
