# Direct Sourcing build: checkpoint (2026-12-16, ~22:15 UTC)

The build was stopped on purpose (usage limit pause). Everything below is the state at that moment.
Nothing here is released work: the full test suite has not been run on this tree.

## Where each piece stands

| Piece | State | Evidence |
|---|---|---|
| 00 Foundation | Built, audited, repaired | 5 blockers and 13 doc gaps found by the audit, then fixed. 161 foundation tests green at the time. The repair was **not** re-audited. |
| 03 Scoring | Built, **not yet audited** | Builder reports 181 tests green and all acceptance ids met. |
| 01 ATS collectors | Built, **not yet audited** | 160 tests green. 170 of 220 live requests used. |
| 02 Hard portals | Built, **not yet audited** | 128 tests green. 48 of 80 live requests used. |
| 04 MCP server and approval gate | Built, **not yet audited** | 103 tests green. |
| 05 Scheduler and alerts | **Partial** | Files present: `scheduler/{delivery,digest,state,alarms}.py`, `commands/{digest,alarms}.py`. Missing: `.github/workflows/direct-sweep.yml`, tests, anything past the first draft. |
| 06 Eval and dedupe | Not started | |
| 07 Coverage dashboard | Not started | No files written. |
| Integrator, critic | Not started | |

"Not yet audited" means the independent adversarial audit agents were queued but had not started when the run was stopped.
Builder test counts are self-reported.

## How to restart

One command. It embeds the finished results, so it does not rebuild the foundation or streams 01 to 04, and it does not depend on the workflow journal surviving:

```
Workflow({ scriptPath: "/home/user/job-scout/docs/direct-sourcing/build-workflow.resume.js" })
```

What it runs: audit, repair and re-check for streams 03, 01, 02 and 04; build (continuing from the partial files) for 05; build for 07 and 06; then the integrator and the completeness critic.
The two interrupted builds (05, 07) are told to inspect existing work before writing.

If the container was reset, first: check out branch `claude/eloquent-carson-dotsu3`, then
`pip install --ignore-installed blinker -r backend/requirements.txt -r backend/requirements-direct.txt`.

Do not commit while the workflow runs. Agents share one working tree and must not touch git (rule R8 in the script). Commit at the end.

## Facts a new session needs

- Baseline before this work: 340 tests pass, 4 fail. The 4 are `test_profile_default_resume.py::test_post_profile_correct_bearer_passes` and three in `test_roster_routes.py` (date-sensitive). They are not caused by this build.
- The repo is public. Candidate-specific values (visa status, comp, skill gaps) belong only in the gitignored `backend/direct/candidate.local.json`. Only `candidate.example.json` (placeholders) is tracked. The user still has to create the local file.
- The reference implementation (`apply-pipeline`: `target_companies.json`, `target_sweep.py`, `registry.json`) was not reachable from this session (needs a GitHub Enterprise connection). The collectors were rebuilt from public ATS patterns. The registry loader (stream 06) must be tolerant, and it stays unverified against the real file.
- From this container, Workday answered HTTP 429 for PayPal and Palo Alto Networks. Walmart on `wd504` answered 200 with about 1,003 results. Greenhouse and Ashby respond. Ollama is not installed here.
- Shared-file requests and foundation issues raised by the finished builders are embedded in the resume script and are handed to the integrator automatically. These include dead Greenhouse slug fixes for `backend/config/companies.py`.
- No PR has been opened.
