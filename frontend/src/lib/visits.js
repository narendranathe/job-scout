/**
 * Visits, for the "New since last visit" chip.
 *
 * A visit is a stretch of activity with no gap of more than 30 minutes. Two
 * browser storage keys keep the state:
 *
 *   jobscout_visit_last  time of the last activity, in milliseconds
 *   jobscout_visit_prev  the baseline: when the previous visit ended
 *
 * A job is "new" when JobScout first saw it after that baseline. On the very
 * first visit there is no baseline, so nothing counts as new.
 *
 * Every function takes the time and the storage as arguments, so it is
 * plain to test. Storage access is wrapped: a blocked or full storage gives
 * no baseline and never throws.
 */
import { defaultStorage, readItem, writeItem, removeItem } from "./safeStorage.js";

export const VISIT_LAST_KEY = "jobscout_visit_last";
export const VISIT_PREV_KEY = "jobscout_visit_prev";
export const VISIT_GAP_MS = 30 * 60 * 1000;

// A usable time is a finite number above zero.
const toMs = (value) => {
  const ms = typeof value === "number" ? value : Number(value);
  return Number.isFinite(ms) && ms > 0 ? ms : null;
};

const readMs = (storage, key) => {
  const raw = readItem(storage, key);
  // Number("") is 0, which toMs rejects, so an empty value reads as missing.
  return raw == null ? null : toMs(raw);
};

/**
 * Call once when the page opens. Returns {prev}: the end of the previous
 * visit in milliseconds, or null when there is none (first ever visit, or
 * storage not available).
 */
export function startVisit(now, storage = defaultStorage()) {
  const nowMs = toMs(now);
  if (nowMs == null) return { prev: null };

  const last = readMs(storage, VISIT_LAST_KEY);

  if (last == null) {
    // First ever visit: no baseline yet.
    removeItem(storage, VISIT_PREV_KEY);
    writeItem(storage, VISIT_LAST_KEY, nowMs);
    return { prev: null };
  }

  if (nowMs - last > VISIT_GAP_MS) {
    // A new visit: the old one ended at `last`.
    writeItem(storage, VISIT_PREV_KEY, last);
    writeItem(storage, VISIT_LAST_KEY, nowMs);
    return { prev: last };
  }

  // The same visit (a reload or a tab switch): keep the baseline.
  writeItem(storage, VISIT_LAST_KEY, nowMs);
  return { prev: readMs(storage, VISIT_PREV_KEY) };
}

/** Record activity: the visit now lasts until `now`. */
export function touchVisit(now, storage = defaultStorage()) {
  const nowMs = toMs(now);
  if (nowMs == null) return;
  writeItem(storage, VISIT_LAST_KEY, nowMs);
}

/**
 * True when the job was first seen after `prevMs`. A job with no readable
 * first_seen_at is never new, and with no baseline nothing is new.
 *
 * A private posting goes by the employer's posting date instead: the server
 * that holds it loses its first sightings on every restart.
 */
export function isNewSince(job, prevMs) {
  if (typeof prevMs !== "number" || !Number.isFinite(prevMs)) return false;
  const stamp = job && (job.private ? job.posted_at && job.effective_date : job.first_seen_at);
  if (typeof stamp !== "string") return false;
  const seen = Date.parse(stamp);
  return Number.isFinite(seen) && seen > prevMs;
}

/** How many of the jobs are new since `prevMs`. */
export function countNew(jobs, prevMs) {
  if (!Array.isArray(jobs)) return 0;
  let n = 0;
  for (const job of jobs) if (isNewSince(job, prevMs)) n += 1;
  return n;
}
