/**
 * The tracker status of each job in the feed, worked out in the browser.
 *
 * The job feed is public, so it says nothing about what the owner applied to.
 * The status comes from the owner's own rows: browser storage plus the token
 * protected server list, already merged by the app. Application fields still
 * present in an old cached feed are never read.
 *
 * A row matches a job by external_id, or by content_hash so that a posting
 * published again under a new id is still recognised.
 */

/** Strongest first. Any other status, "removed" included, counts for nothing. */
const PRIORITY = ["offer", "interview", "applied", "saved", "rejected"];

/** Keep ``status`` under ``key`` when it is stronger than what the map holds. */
function keep(map, key, status) {
  const have = map.get(key);
  if (have === undefined || PRIORITY.indexOf(status) < PRIORITY.indexOf(have)) map.set(key, status);
}

/**
 * Map of external_id to status, for the jobs that any tracker row matches.
 * ``apps`` is the tracker map keyed by external_id.
 */
export function jobStatuses(jobs, apps) {
  const byId = new Map();
  const byHash = new Map();
  for (const row of Object.values(apps || {})) {
    if (!row || !PRIORITY.includes(row.status)) continue;
    if (row.external_id) keep(byId, row.external_id, row.status);
    if (row.content_hash) keep(byHash, row.content_hash, row.status);
  }

  const out = new Map();
  for (const job of jobs || []) {
    const id = job.external_id;
    if (byId.has(id)) keep(out, id, byId.get(id));
    if (job.content_hash && byHash.has(job.content_hash)) keep(out, id, byHash.get(job.content_hash));
  }
  return out;
}
