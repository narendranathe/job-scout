# Runbook: unlock the dashboard and connect it to the API

Written 2026-12-22. Hand this file to an AI agent (a browser agent such as ChatGPT agent, or a terminal agent such as Claude Code CLI) and let it run the steps. It is written so the agent does not need any other context. Nothing in this file is a secret.

## Where things stand

Update 2026-12-23: steps 2 to 6 are done (variable created, Supabase build secrets deleted, Supabase restored, Pages rebuilt and checked). Only step 7, typing the API token into Settings, and the sign-ups setting in step 4 remain. The list below is the state before that.

Already done by the owner: the API token (`API_SECRET`), `OWNER_EMAIL` and `ALLOWED_ORIGINS` are set on Render, and Render restarted with them. The API now answers 401 to anonymous callers on personal-data routes, which is correct.

Still open, and what this runbook does:

1. The GitHub repository variable `VITE_API_URL` does not exist, so the published dashboard does not know where the API is (it talks to github.io instead of Render). Step 2 creates it.
2. The published dashboard shows a Supabase login screen, and the Supabase project is paused, so nobody can get past it. Steps 3 and 4 remove or repair that.
3. The dashboard must be rebuilt after those changes. Step 5 does it, step 6 checks it.
4. The owner types the API token into the dashboard once. Step 7.

## Paste-in prompts

Pick one. Paste it as the first message to the agent, then attach or paste this whole file below it.

**Terminal agent (Claude Code CLI or similar):**

```text
Follow the runbook below exactly, in order. Use the Terminal (T) commands. Stop and ask me at every step marked ASK USER. Never print, echo, log or paste the API token; if you need it, I will export it myself. After each step, show me the command's result in one or two lines and say pass or fail. At the end, fill in the report template. If anything is unexpected, stop and tell me instead of improvising.
```

**Browser agent (ChatGPT agent or similar):**

```text
Follow the runbook below in order. Use the Browser (B) instructions. You may only open the pages the runbook names, and only change the settings it names. Do not click any eye or reveal icon, do not copy any secret value, and do not read the API token. When the runbook says ASK USER, stop and wait for my answer. When a token has to be typed into the dashboard, I will type it myself. After each step, tell me pass or fail in one or two lines. At the end, fill in the report template.
```

## Rules for the agent (apply to every step)

1. Never print, echo, store or transmit the API token or any key. Do not run `echo $JOBSCOUT_TOKEN`, `set -x` or `env`. Do not click reveal icons on Render, GitHub or Supabase.
2. Change only what a step names. Do not delete, rename or edit anything else. Do not merge or close pull requests. Do not change Render settings (the owner already did).
3. The only destructive step is deleting two GitHub secrets in step 3, and only if the owner answers yes.
4. If a command fails, show the exact error and stop. Do not retry more than the step says.
5. The Render free instance sleeps. The first request after a quiet period can take 50 seconds or more. Use long timeouts and the retry the step allows.

## Constants

```bash
REPO=narendranathe/job-scout
API=https://jobscout-api-lasz.onrender.com
PAGES=https://narendranathe.github.io/job-scout/
```

## Step 0. Preflight (T)

Needs `gh` (logged in with permission to change this repository's settings), `curl` and `jq`.

```bash
gh auth status
gh api repos/narendranathe/job-scout --jq '.permissions'
jq --version
```

Pass: `gh` is logged in, `permissions.admin` is `true`, and `jq` prints a version (on a Mac, `brew install jq` if it is missing). If admin is false, do steps 2 and 3 in the browser instead (B instructions) and keep going.

The API token: the owner must export it in the same terminal the agent runs from, before starting the agent. The owner types this themselves.

```bash
# bash
read -rsp "API token: " JOBSCOUT_TOKEN; export JOBSCOUT_TOKEN; echo
```

```bash
# zsh (macOS default)
read -rs "JOBSCOUT_TOKEN?API token: "; export JOBSCOUT_TOKEN; echo
```

Check it is set without showing it:

```bash
[ -n "$JOBSCOUT_TOKEN" ] && echo "token is set" || echo "token is NOT set"
```

If it is not set, stop and ask the owner to run one of the two lines above and restart the agent from that terminal.

## Step 1. Confirm Render accepted the settings (T or B)

**T:**

```bash
curl -s -m 90 "$API/api/health"
```

Pass: JSON with `"started_at"` within the last day and `"last_error":null`. If it hangs or returns 502, the instance is waking; wait 30 seconds and try again, up to 3 times.

```bash
curl -s -m 90 -o /dev/null -w "%{http_code}\n" "$API/api/applications"
```

Pass: `401` (anonymous is refused).

```bash
curl -s -m 90 -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer $JOBSCOUT_TOKEN" "$API/api/applications"
```

Pass: `200`. If `401`, the token typed here differs from the `API_SECRET` value on Render (extra space, quotes, or an old value). Stop and tell the owner to retype both. If `403`, report it.

**B:** Open `https://jobscout-api-lasz.onrender.com/api/health`. Pass: a JSON page with `started_at` and `last_error` null. Then open `https://jobscout-api-lasz.onrender.com/api/applications`. Pass: the page shows `{"error":"unauthorized"}`. (The token check happens in step 7.)

## Step 2. Create the repository variable VITE_API_URL (T or B)

**T:**

```bash
gh variable set VITE_API_URL --repo "$REPO" --body "$API"
gh variable list --repo "$REPO"
```

Pass: the list shows `VITE_API_URL` with the value `https://jobscout-api-lasz.onrender.com`.

**B:** Open `https://github.com/narendranathe/job-scout/settings/variables/actions`. Click New repository variable. Name: `VITE_API_URL`. Value: `https://jobscout-api-lasz.onrender.com` (no trailing slash). Click Add variable. Pass: it appears in the list. This is the Variables tab, not the Secrets tab.

## Step 3. The login screen (ASK USER, then T or B)

Why: the two repository secrets `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` make the published dashboard show a Supabase login screen. The Supabase project is paused, so nobody can sign in. Without the two secrets the dashboard opens straight to the jobs, and the owner unlocks personal features with the API token (step 7). This is the recommended choice.

**ASK USER:** "Delete the two Supabase build secrets so the dashboard opens without a login screen? (recommended: yes). You can add them back later from the Supabase dashboard, Project Settings, API." Wait for yes or no.

If **no**: skip to step 4 and do step 4 (restore Supabase), then continue. If the owner picks no and also skips step 4, the login screen will stay broken; say so.

If **yes**:

**T:**

```bash
gh secret delete VITE_SUPABASE_URL --repo "$REPO"
gh secret delete VITE_SUPABASE_ANON_KEY --repo "$REPO"
gh secret list --repo "$REPO"
```

Pass: the list no longer shows the two names. Leave `RENDER_URL` alone.

**B:** Open `https://github.com/narendranathe/job-scout/settings/secrets/actions`. For each of `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY`, click the trash icon and confirm. Do not touch any other secret.

## Step 4. Optional: restore the paused Supabase project (B only, ASK USER)

Only if the owner wants the resume PDF backup bucket back (the backend can copy vault PDFs to a Supabase Storage bucket named `resumes`) or wants Supabase sign-in later. Skip it otherwise.

**ASK USER:** "Restore the Supabase project now? (optional)" If no, go to step 5.

If yes:

1. Open `https://supabase.com/dashboard` and select the paused project.
2. Click Restore project. Wait until the status shows Active (a few minutes).
3. Open Storage and confirm a bucket named `resumes` exists. Do not open or copy any key.
4. Open Authentication, then the sign-in or providers settings. If a setting for allowing new users to sign up is on, turn it off. Pass: it shows off. (Render already has `OWNER_EMAIL`, so only the owner passes the gate, but closing sign-ups is still right.)
5. Tell the owner: free Supabase projects pause again after about a week with no activity.

## Step 5. Rebuild and publish the dashboard (T or B)

Steps 2 and 3 only take effect in a new build.

**T:**

```bash
gh workflow run scrape-and-deploy.yml --repo "$REPO" -f mode=full
sleep 20
RUN=$(gh run list --repo "$REPO" --workflow scrape-and-deploy.yml --limit 1 --json databaseId --jq '.[0].databaseId')
echo "run id: $RUN"
```

Then check on it every minute or so until it finishes (about 10 to 12 minutes). If your shell cuts commands off after a few minutes, run this single line repeatedly instead of a loop:

```bash
gh run view "$RUN" --repo "$REPO" --json status,conclusion --jq '"\(.status) \(.conclusion)"'
```

Pass: `completed success`, with both the scrape job and the deploy job green. If the status is `completed cancelled`, another run replaced it (the workflow cancels older runs); start again from the first command once. If it is `completed failure`, run the next line, copy the failing step's last 30 lines into the report, and stop. Do not re-run with force options.

```bash
gh run view "$RUN" --repo "$REPO" --log-failed | tail -30
```

**B:** Open `https://github.com/narendranathe/job-scout/actions/workflows/scrape-and-deploy.yml`. Click Run workflow. Mode: `full`. Leave "force_commit" unchecked. Click Run workflow. Open the new run and wait until both jobs show a green check (about 10 to 12 minutes). Pass: green. If it shows cancelled, start it again once.

## Step 6. Check the published site (T or B)

Pages can lag a few minutes behind a finished deploy.

**T:**

```bash
BUNDLE=$(curl -s "$PAGES" | grep -o 'assets/index-[^"]*\.js' | head -1); echo "$BUNDLE"
curl -s "$PAGES$BUNDLE" | grep -c "jobscout-api-lasz.onrender.com"
curl -s "$PAGES$BUNDLE" | grep -oE "[a-z0-9]{15,}\.supabase\.co" | sort -u
```

Pass: the bundle name changed from `assets/index-DNYUA6cO.js`; the first count is `1` or more; the last command prints nothing (only if the owner deleted the secrets in step 3; while the secrets exist it prints the project's address, and that is why the login screen shows).

**B:** Open `https://narendranathe.github.io/job-scout/` in a new private window. Pass: job cards appear with no login screen (if the secrets were deleted), and the header shows a small badge such as "Live" or "Static" with a data age.

## Step 7. Unlock the personal features (B, owner types the token)

**B:** In the private window on the dashboard, click Settings in the header. The panel has an API URL field and an API token field.

1. Leave API URL blank (the build already knows it). Click Test connection if present. Pass: a success message.
2. **ASK USER to type the API token** into the API token field themselves, then click Save & reload. The agent must not type or read it.
3. Open the Tracker tab and save one job from the Jobs tab with its status control. Pass: it appears in the Tracker, and still appears after reloading the page. Failures show a short red message instead of silently doing nothing; if you see one, copy its text.
4. Open the Monitor tab. Pass: it shows the API as reachable with recent scrape information.

**T (cross-check the server copy):**

```bash
curl -s -m 90 -H "Authorization: Bearer $JOBSCOUT_TOKEN" "$API/api/applications" | jq '.applications | length'
```

Pass: 1 or more. Then remove the test entry in the dashboard (the remove control on its Tracker card) and run the same command again. Pass: back to the earlier count.

## Step 8. Next-day check (B, owner)

The bot commits fresh job data every few hours with `[skip render]`, and Render has a build filter, so these commits should no longer redeploy the API. After the next commit titled `data: ...`, open the Render dashboard, service `jobscout-api`, Events. Pass: no deploy started for that commit. If there is one, report its commit title and time.

## Troubleshooting

| What you see | Likely cause | What to do |
| --- | --- | --- |
| Step 1 token call returns 401 | Token here differs from `API_SECRET` on Render | Owner retypes both, no quotes or spaces |
| Dashboard still shows a login screen | Build still has the Supabase secrets, or Pages cache | Confirm step 3 passed, rerun step 5, wait 5 minutes, use a private window |
| Dashboard shows jobs but Monitor says unreachable | `VITE_API_URL` missing in the build | Check step 2, rerun step 5, check step 6 |
| Browser console says the request was blocked by CORS | `ALLOWED_ORIGINS` wrong | Must be exactly `https://narendranathe.github.io` with no path or trailing slash |
| A save shows "sign in" or "token" message | Token not saved in Settings | Step 7, retype in Settings |
| First load takes about a minute | Render free instance waking | Wait; this is normal |
| Step 5 run failed at "Check feed health" | The new feed shrank by more than 25% | Stop and report; do not force |

## Report template

Copy this into the chat when done and fill it in:

```text
Step 0 preflight: pass/fail
Step 1 Render: health ok / anonymous 401 / token 200:
Step 2 VITE_API_URL created: yes/no
Step 3 Supabase secrets deleted: yes/no/skipped
Step 4 Supabase restored: yes/no/skipped, sign-ups off: yes/no
Step 5 workflow run id and result:
Step 6 bundle has API url: yes/no; supabase host present: yes/no
Step 7 settings saved, tracker save works after reload, server count:
Step 8 (next day) no deploy for data commit: yes/no
Anything unexpected:
```
