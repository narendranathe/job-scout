# Direct Sourcing follow-ups: pause checkpoint (2026-12-17, ~02:25 UTC)

Paused on purpose (usage limit). This branch holds only this note and the restart script. It is not a PR branch and must not be merged.

## State

| PRD | Branch | State |
|---|---|---|
| #159 safe real-profile mode | `claude/direct-safe-profile-mode` | Slices 1-3 of 6 committed and pushed. Not audited. |
| #158 honest scoring | `claude/direct-honest-scoring` | Slices 1-3 of 5 committed and pushed, plus a WIP commit for slice 4 (its 15 tests passed at pause time, unreviewed). Not audited. |
| #161 foundation and MCP hardening | `claude/direct-foundation-hardening` | Not started. |
| #160 coverage breadth | `claude/direct-coverage-breadth` | Not started. |
| Audits, repairs, merge check, PRs | | None run yet. No PR exists for any of the four. |

Base for all four: `claude/direct-sourcing-pipeline` (PR #157). Docs on that branch already index the four PRDs.

## Restart (one command, independent of this container)

```
cd /home/user/job-scout
git fetch origin claude/direct-followups-resume
git show origin/claude/direct-followups-resume:docs/direct-followups/resume.js > /tmp/direct-followups-resume.js
```
then run `Workflow({ scriptPath: "/tmp/direct-followups-resume.js" })`.

What it does: continues #159 and #158 from their pushed branches (the build agents are told to), builds #161 and #160 from scratch, audits every branch independently, repairs and re-checks, then trial-merges all four on the PR 1 tip and runs the whole suite. Nothing is cached from the paused run, so the audits of slices 1-3 are still ahead.

## Rules for finishing

- Open a PR (base `claude/direct-sourcing-pipeline`) only for a branch whose independent audit says verified and whose full backend suite shows only the 4 baseline failures (`test_profile_default_resume.py::test_post_profile_correct_bearer_passes` and three in `test_roster_routes.py`).
- A branch still failing its audit after one repair round stays pushed without a PR; report why.
- Do not merge anything unless the owner says so. Then add the PR links to `specs/README.md` on the PR 1 branch.
- Open owner questions: merge vs only open the PRs; delete the old remote branch `claude/eloquent-carson-dotsu3` (superseded by PR #157).
- Public repo: no real candidate facts anywhere (see rule R5 in the script).
