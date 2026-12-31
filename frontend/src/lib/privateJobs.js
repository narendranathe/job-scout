/**
 * The owner's private postings.
 *
 * Some employers allow their job lists to be read but restrict republishing
 * them, so their postings are in no public file. The API serves them to the
 * owner alone, at /api/private/jobs. The dashboard asks only when a token is
 * saved (or an owner is signed in), marks each one `private` and lists it with
 * the public feed.
 */
import { apiAvailable, apiToken, apiUrl, authHeaders } from "./api.js";
import { currentAccessToken } from "./supabase.js";

/** Nothing to add to the feed. */
export const NO_PRIVATE = Object.freeze({ jobs: Object.freeze([]), rubric: null });

const sameList = (a, b) => JSON.stringify([a.jobs, a.rubric]) === JSON.stringify([b.jobs, b.rubric]);

/**
 * The private list after asking the server again: `{jobs, rubric}`.
 *
 * `previous` is what the page holds now. It is returned unchanged, as the same
 * object, when the server says the same, cannot be reached or fails, so a
 * passing fault does not empty the list. A refusal (401 or 403) empties it.
 */
export async function loadPrivateJobs(previous = NO_PRIVATE) {
  if (!apiAvailable() || !(currentAccessToken || apiToken())) return NO_PRIVATE;
  try {
    const resp = await fetch(apiUrl("/api/private/jobs"), {
      headers: authHeaders(),
      cache: "no-store",
      signal: AbortSignal.timeout(20000),
    });
    if (resp.status === 401 || resp.status === 403) return NO_PRIVATE;
    if (!resp.ok) return previous;
    const body = await resp.json();
    if (!Array.isArray(body?.jobs)) return previous;
    const next = {
      jobs: body.jobs.map((job) => ({ ...job, private: true })),
      rubric: Array.isArray(body.score_rubric) ? body.score_rubric : null,
    };
    return sameList(previous, next) ? previous : next;
  } catch {
    return previous;
  }
}

/**
 * The public jobs followed by the private ones. A posting in both, from a
 * public file written before its company became private, is listed once, as
 * private. With no private job the public list itself is returned.
 */
export function mergeJobs(publicJobs, privateJobs) {
  if (!privateJobs.length) return publicJobs;
  const mine = new Set(privateJobs.map((job) => job.external_id));
  return [...publicJobs.filter((job) => !mine.has(job.external_id)), ...privateJobs];
}
