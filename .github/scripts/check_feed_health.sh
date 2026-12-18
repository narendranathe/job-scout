#!/usr/bin/env bash
# Health check for a scrape run. Runs after the scrape and BEFORE the commit
# and deploy steps.
#
#  1. Warns (::warning::) when more companies errored than MAX_ERRORED_COMPANIES.
#     The count comes from the run stats written by `main.py --stats-out`.
#  2. Refuses (::error::, exit 1) to publish a feed whose active job count or
#     company count fell by more than MAX_SHRINK_PERCENT against the previous
#     feed. A rate-limited or broken scrape looks exactly like that, and
#     publishing it would replace good data with a thin feed.
#
# Env:
#   NEW_FEED               feed the scrape just wrote
#                          (default frontend/public/api-data.json)
#   PREV_FEED              the previously committed feed. Missing or empty
#                          means nothing to compare with, and the check passes.
#   STATS_FILE             run stats JSON from `main.py --stats-out` (optional)
#   MAX_ERRORED_COMPANIES  default 10
#   MAX_SHRINK_PERCENT     default 25
#   FORCE_COMMIT           true/1/yes lets a refused feed through (the manual
#                          workflow input). The new feed must still be valid JSON.
#
# Exit 0 when the feed may be published, 1 when it must not be.
set -euo pipefail

NEW_FEED="${NEW_FEED:-frontend/public/api-data.json}"
PREV_FEED="${PREV_FEED:-}"
STATS_FILE="${STATS_FILE:-}"
MAX_ERRORED_COMPANIES="${MAX_ERRORED_COMPANIES:-10}"
MAX_SHRINK_PERCENT="${MAX_SHRINK_PERCENT:-25}"
FORCE_COMMIT="${FORCE_COMMIT:-}"

for name in MAX_ERRORED_COMPANIES MAX_SHRINK_PERCENT; do
  if ! [[ "${!name}" =~ ^[0-9]+$ ]]; then
    echo "::error::$name must be a whole number, got '${!name}'."
    exit 2
  fi
done

forced=0
case "$(printf '%s' "$FORCE_COMMIT" | tr '[:upper:]' '[:lower:]')" in
  true|1|yes) forced=1 ;;
esac

# Active job count and company count of a feed. total_active counts every
# active job (the job list itself is capped), so it is the number to compare.
# Older feeds without it fall back to stats.total_jobs, then the list length.
JOBS_JQ='((.total_active // .stats.total_jobs // (.jobs | length)) | tonumber? // 0 | floor)'
COMPANIES_JQ='((.stats.companies_tracked // ([.jobs[]?.company] | unique | length)) | tonumber? // 0 | floor)'

# 1. Companies that could not be read in full in this run --------------------
# Newer stats carry `unread` (distinct companies). Older stats only have
# `errors`, which can count one company more than once, so it is the fallback.
if [ -n "$STATS_FILE" ] && [ -f "$STATS_FILE" ]; then
  if failed=$(jq -r '((.unread // .errors // 0) | tonumber? // 0 | floor)' "$STATS_FILE" 2>/dev/null); then
    if [ "$failed" -gt "$MAX_ERRORED_COMPANIES" ]; then
      echo "::warning::$failed companies could not be read in full in this run (warning limit $MAX_ERRORED_COMPANIES). Their existing jobs were left as they were. See the FAIL, PARTIAL and PLAYWRIGHT lines in the scrape step log."
    else
      echo "$failed companies could not be read in full (warning limit $MAX_ERRORED_COMPANIES)."
    fi
  else
    echo "::warning::Could not read the run stats in $STATS_FILE; skipping the failed-company check."
  fi
fi

# 2. Shrink guard -----------------------------------------------------------
if [ ! -s "$NEW_FEED" ]; then
  echo "::error::The scrape wrote no feed at $NEW_FEED; refusing to commit or deploy."
  exit 1
fi
if ! new_jobs=$(jq -r "$JOBS_JQ" "$NEW_FEED" 2>/dev/null) \
   || ! new_companies=$(jq -r "$COMPANIES_JQ" "$NEW_FEED" 2>/dev/null); then
  echo "::error::The feed at $NEW_FEED is not valid JSON; refusing to commit or deploy."
  exit 1
fi

if [ -z "$PREV_FEED" ] || [ ! -s "$PREV_FEED" ]; then
  echo "::notice::No previous feed to compare with; new feed has $new_jobs active jobs from $new_companies companies."
  exit 0
fi
if ! prev_jobs=$(jq -r "$JOBS_JQ" "$PREV_FEED" 2>/dev/null) \
   || ! prev_companies=$(jq -r "$COMPANIES_JQ" "$PREV_FEED" 2>/dev/null); then
  echo "::warning::The previous feed at $PREV_FEED is not valid JSON; skipping the shrink check."
  exit 0
fi

# One line per metric that fell too far. They are printed as errors or, when
# the run is forced, as warnings, once all metrics have been checked.
refusals=()

# check_drop LABEL PREVIOUS NEW: flags a fall of more than MAX_SHRINK_PERCENT.
check_drop() {
  local label="$1" prev="$2" new="$3" pct
  if [ "$prev" -le 0 ] || [ "$new" -ge "$prev" ]; then
    echo "$label: $prev before, $new now."
    return 0
  fi
  pct=$(( (prev - new) * 100 / prev ))
  # A drop of more than MAX_SHRINK_PERCENT percent, without rounding.
  if [ $(( (prev - new) * 100 )) -gt $(( prev * MAX_SHRINK_PERCENT )) ]; then
    refusals+=("$label fell from $prev to $new (down $pct%, limit $MAX_SHRINK_PERCENT%).")
  else
    echo "$label: $prev before, $new now (down $pct%, limit $MAX_SHRINK_PERCENT%)."
  fi
}

check_drop "Active jobs" "$prev_jobs" "$new_jobs"
check_drop "Companies" "$prev_companies" "$new_companies"

if [ "${#refusals[@]}" -gt 0 ]; then
  if [ "$forced" -eq 1 ]; then
    for line in "${refusals[@]}"; do echo "::warning::$line"; done
    echo "::warning::The feed shrank past the limit, but force_commit is set; publishing it anyway."
    exit 0
  fi
  for line in "${refusals[@]}"; do echo "::error::$line"; done
  echo "::error::Refusing to commit or deploy this feed. A failed or rate-limited scrape can look like this: check the FAIL and PARTIAL lines in the scrape step log. If the drop is real, run the workflow manually with force_commit ticked."
  exit 1
fi
echo "Feed health check passed."
