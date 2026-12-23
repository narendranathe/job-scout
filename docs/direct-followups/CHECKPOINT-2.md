# Checkpoint 2: two Direct Sourcing follow-up PRs (paused for a usage limit)

Paused: 2026-12-23. Holder branch only: **never merge this branch**. It holds this note and a restart script.

## Where the work stands

| Item | State |
|---|---|
| PR A, branch `claude/direct-calibrate-by-count`, head `2efd194` | Built and pushed. Full backend suite exit code 0. All 10 acceptance criteria met by the builder. **Independent audit not finished** (stopped mid-run). No PR opened yet. |
| PR B, branch `claude/direct-safe-state-defaults`, head `0627682` | Built and pushed. Full backend suite exit code 0. All 8 acceptance criteria met. **Independent audit: verified** (0 unmet, 3 minor findings, see below). No PR opened yet. |

PR A: `calibrate --target-pass-count N` (pick the PASS cut-off by count, no labels), `--write` refuses on warnings unless `--force`, count-only sweep progress lines on stderr, `init` asks for the resume text path and `doctor` warns when it is missing, `requests` in `requirements-direct.txt`, `doctor` says whether sqlite-vec can load.

PR B: a usable passphrase (16+ characters) means state is always saved encrypted for both profile kinds, a weak passphrase is never used, the publication guard fails a plain state next to a passphrase, the state artifact is not uploaded by default for a real-profile run, `doctor` no longer prints the rerank model name.

Audit of B, minor findings (optional follow-ups, not blockers):
1. `restore` still decrypts with a too-short passphrase (it tests "set", not "usable"). Defense in depth only.
2. The publication guard step runs before "Save state (encrypt)", so the new finding only sees what restore left in staging. Restore already deletes a plain copy when a usable passphrase is set. Worth a comment in the workflow.
3. A weak assertion at the end of `test_a_plain_database_next_to_a_passphrase_fails_for_any_profile` (a disjunction). Tighten it.

Builder follow-ups worth remembering: B4 (the artifact condition) can only be verified by a real workflow run; `backend/direct/CONTRACT.md` sections 5 and 6 do not yet mention the optional `progress` argument; the `calibrate --target-pass-count` numbers were only tested on synthetic data.

## The audit worktree note

The stopped audit of A had left one uncommitted edit in its scratch worktree (a deliberate mutation test that deletes `progress.flush()`). It was never on any branch and was discarded.

## To resume

1. Get the restart script and run it as a workflow (it skips the finished builds and the finished audit of B; it runs the audit of A, a repair and recheck only if needed, then a trial merge of both branches onto `main`):
   `git fetch origin claude/direct-followups-2-resume && git show origin/claude/direct-followups-2-resume:docs/direct-followups/resume2.js > resume2.js`
   then `Workflow({scriptPath: "<path to resume2.js>"})`.
2. When it finishes, read the audit of A and the merge check. Open a PR for each verified branch with `gh api repos/narendranathe/job-scout/pulls -f title=... -f head=<branch> -f base=main -F body=@file` (REST only; `gh pr` porcelain is refused in the cloud session).
3. Wait for the `CI` workflow (backend on Python 3.11 and 3.13, frontend). Merge with a merge commit and the `sha` guard, A first, then B (merge `main` into B first if the merge check says it needs a follow-up commit, and rerun the suite).
4. After both merge: a small docs PR (CHANGELOG entry, `specs/README.md` checkpoint). The builders were told not to touch those two files.
5. Do not delete any branch. Keep `claude/eloquent-carson-dotsu3` and the older holder branches.

## Owner-side status (local machine)

The owner runs a local sweep and wants the PASS cut-off set without hand labels. Until PR A merges, the cut-off comes from a read-only script that prints how many roles pass at each cut-off. After PR A merges, the same step is one command: `python -m direct calibrate --target-pass-count N` (report), then `--write`. The scheduled `direct-sweep.yml` workflow is still disabled.

## Rules that still apply

Public repo: no personal data anywhere. Commit trailers exactly `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>` and `Claude-Session: https://claude.ai/code/session_01K1x12w2BDS3WoeBjJdwN8d`; no other model name in any artifact. REST `gh api` only. No force push, no branch deletion.
