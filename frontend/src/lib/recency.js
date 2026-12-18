/**
 * Job recency measured against the data set itself.
 *
 * A data file is a snapshot. Measuring its age from the moment the page
 * loads would hide every posting once the snapshot is a month old, so the
 * window is measured from the time the data was exported. When the export
 * time is missing or unreadable, the current time is used instead.
 */

const DAY_MS = 864e5;

const toMs = (value) => {
  if (!value) return NaN;
  return new Date(value).getTime();
};

/**
 * Age of a job in days at the reference time, or null when the job has no
 * usable date. Uses effective_date, then posted_at, then first_seen_at.
 * Never negative: a date after the reference time counts as age zero.
 */
export function jobAgeDays(job, exportedAt) {
  const posted = toMs(job?.effective_date || job?.posted_at || job?.first_seen_at);
  if (Number.isNaN(posted)) return null;
  const exported = toMs(exportedAt);
  const reference = Number.isNaN(exported) ? Date.now() : exported;
  return Math.max(0, (reference - posted) / DAY_MS);
}

/**
 * True when the job is at most `days` old at the export time. A job with
 * no usable date is kept, because there is no evidence that it is old.
 */
export function isWithinWindow(job, exportedAt, days) {
  const age = jobAgeDays(job, exportedAt);
  return age == null || age <= days;
}
