#!/usr/bin/env bash
# Restore the JobScout SQLite state saved by an EARLIER run.
#
# actions/download-artifact without run-id only sees artifacts of the current
# run, so it can never find the state the previous run uploaded. This looks up
# the newest unexpired artifact from a prior run on the default branch and
# downloads it across runs.
#
# Required env: GH_TOKEN (actions: read), GH_REPO, DEFAULT_BRANCH,
#               CURRENT_RUN_ID, DEST
# Optional env: STATE_ARTIFACT_NAME (default jobscout-state), MAX_PAGES (10)
#
# Exit 0 with no download when there is no earlier state (a clean repository
# starts from scratch). Exit 1 on any lookup or download failure, or when the
# download has no jobscout.db, so a broken restore never overwrites real data.
set -euo pipefail

: "${GH_REPO:?GH_REPO is required}"
: "${DEFAULT_BRANCH:?DEFAULT_BRANCH is required}"
: "${CURRENT_RUN_ID:?CURRENT_RUN_ID is required}"
: "${DEST:?DEST is required}"
NAME="${STATE_ARTIFACT_NAME:-jobscout-state}"
MAX_PAGES="${MAX_PAGES:-10}"

run_id=""
page=1
while [ "$page" -le "$MAX_PAGES" ]; do
  if ! resp=$(gh api -X GET "repos/${GH_REPO}/actions/artifacts" \
      -f name="$NAME" -F per_page=100 -F page="$page"); then
    echo "::error::Could not list '$NAME' artifacts (page $page); refusing to scrape from an empty database."
    exit 1
  fi
  count=$(jq '.artifacts | length' <<<"$resp")
  [ "$count" -eq 0 ] && break
  # Skip expired artifacts, other branches, and this run (a rerun must not
  # restore its own earlier attempt).
  run_id=$(jq -r --arg b "$DEFAULT_BRANCH" --argjson cur "$CURRENT_RUN_ID" '
    [.artifacts[]
      | select(.expired == false
               and .workflow_run.head_branch == $b
               and .workflow_run.id != $cur)]
    | sort_by(.created_at) | reverse
    | (.[0].workflow_run.id // empty)' <<<"$resp")
  [ -n "$run_id" ] && break
  page=$((page + 1))
done

if [ -z "$run_id" ]; then
  echo "::notice::No earlier '$NAME' artifact on $DEFAULT_BRANCH; starting from an empty database."
  exit 0
fi

echo "Restoring '$NAME' from run $run_id"
mkdir -p "$DEST"
if ! gh run download "$run_id" -n "$NAME" -D "$DEST"; then
  echo "::error::Download of '$NAME' from run $run_id failed."
  exit 1
fi
if [ ! -s "$DEST/jobscout.db" ]; then
  echo "::error::Restored artifact from run $run_id has no jobscout.db."
  exit 1
fi
echo "Restored $(wc -c <"$DEST/jobscout.db") bytes from run $run_id"
