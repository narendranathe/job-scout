/**
 * Which job feed the dashboard shows, and how old it is.
 *
 * Two feeds can be available: the static snapshot (api-data.json, rebuilt by
 * the scheduled workflow) and the live answer from the API. A small live
 * server can hold fewer jobs, from fewer companies, than the snapshot, so
 * "the API answered" is not a good enough reason to prefer it. The rule here:
 * keep the static snapshot unless the live feed is newer AND not smaller.
 *
 * Pure functions only. No React, no fetch, no Date.now() unless passed in.
 */

/** A feed older than this gets a warning in the header. */
export const STALE_AFTER_MS = 3 * 60 * 60 * 1000;

const hasJobs = (feed) => Array.isArray(feed?.jobs) && feed.jobs.length > 0;

/** Export time of a feed in ms since the epoch, or NaN when missing or invalid. */
export function feedTime(feed) {
  const raw = feed?.exported_at;
  if (!raw) return NaN;
  return Date.parse(raw);
}

/**
 * Pick the feed to show.
 *
 * Returns `{feed, source, note}` or null when neither feed has jobs.
 *   source: "api" or "static"
 *   note:   why static was kept, for the label: "live-smaller", "live-older",
 *           "live-empty", "live-unavailable". Empty when source is "api".
 *
 * Live wins only when it is strictly newer than the snapshot and has at
 * least as many jobs. A live feed with no usable time is never newer; a
 * snapshot with no usable time is older than any live feed that has one.
 */
export function chooseFeed(staticFeed, liveFeed) {
  const staticOk = hasJobs(staticFeed);
  const liveOk = hasJobs(liveFeed);

  if (!staticOk && !liveOk) return null;
  if (!staticOk) return { feed: liveFeed, source: "api", note: "" };
  if (!liveOk) {
    const note = liveFeed ? "live-empty" : "live-unavailable";
    return { feed: staticFeed, source: "static", note };
  }

  const liveTime = feedTime(liveFeed);
  const staticTime = feedTime(staticFeed);
  const liveIsNewer = !Number.isNaN(liveTime)
    && (Number.isNaN(staticTime) || liveTime > staticTime);
  if (!liveIsNewer) return { feed: staticFeed, source: "static", note: "live-older" };

  if (liveFeed.jobs.length < staticFeed.jobs.length) {
    return { feed: staticFeed, source: "static", note: "live-smaller" };
  }
  return { feed: liveFeed, source: "api", note: "" };
}

/**
 * Holds the two candidate feeds and decides what to show while they load.
 *
 * Rules:
 *   - Nothing is shown until the snapshot has answered, so the page never
 *     shows a live feed and then swaps it for a bigger snapshot.
 *   - If the snapshot failed or has no jobs, wait for the live answer.
 *   - Once the snapshot is in, show it at once; live can upgrade it later.
 *   - When nothing has jobs, report an error.
 *
 * resolve() returns one of:
 *   {status: "waiting"}
 *   {status: "error", error}
 *   {status: "ready", feed, source, note}   source: "api" | "static" | "static-only"
 */
export function createFeedState({ liveEnabled }) {
  let staticFeed = null;
  let staticDone = false;
  let staticError = null;
  let liveFeed = null;
  let liveDone = !liveEnabled;

  return {
    /** Record the snapshot answer: the parsed feed, or null plus an error text. */
    setStatic(feed, error = null) {
      staticFeed = feed || null;
      staticError = feed ? null : error;
      staticDone = true;
    },
    /** Record the live answer: the parsed feed, or null when it failed. */
    setLive(feed) {
      liveFeed = feed || null;
      liveDone = true;
    },
    /** True once a snapshot has been loaded, so it need not be fetched again. */
    hasStatic() {
      return staticFeed !== null;
    },
    resolve() {
      if (!staticDone) return { status: "waiting" };
      if (!hasJobs(staticFeed) && !liveDone) return { status: "waiting" };
      const pick = chooseFeed(staticFeed, liveFeed);
      if (!pick) {
        return { status: "error", error: staticError || "No jobs in any data source" };
      }
      const source = pick.source === "static" && !liveEnabled ? "static-only" : pick.source;
      // While the live answer is pending there is nothing to explain yet.
      return { status: "ready", feed: pick.feed, source, note: liveDone ? pick.note : "" };
    },
  };
}

/**
 * "just now", "5m ago", "3h ago", "2d ago", or "age unknown" when the
 * timestamp is missing or not a date. A time a little in the future (clock
 * skew between server and browser) counts as "just now".
 */
export function formatAge(iso, now = Date.now()) {
  const ts = iso ? Date.parse(iso) : NaN;
  if (Number.isNaN(ts)) return "age unknown";
  const mins = Math.max(0, Math.floor((now - ts) / 60000));
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  if (mins < 1440) return `${Math.floor(mins / 60)}h ago`;
  return `${Math.floor(mins / 1440)}d ago`;
}

/** True when the feed is older than three hours, or its age is unknown. */
export function isStale(iso, now = Date.now()) {
  const ts = iso ? Date.parse(iso) : NaN;
  if (Number.isNaN(ts)) return true;
  return now - ts > STALE_AFTER_MS;
}

const NOTE_TEXT = {
  "live-smaller": "The live server has fewer jobs than the snapshot, so the snapshot is shown.",
  "live-older": "The live server data is not newer than the snapshot, so the snapshot is shown.",
  "live-empty": "The live server has no jobs yet, so the snapshot is shown.",
  "live-unavailable": "The live server did not answer, so the snapshot is shown.",
};

/**
 * Everything the header badge needs:
 *   label: "Live" or "Static"
 *   age:   "5m ago"
 *   stale: true when older than three hours (show the warning style)
 *   title: longer text for the tooltip
 */
export function feedBadge(source, note, exportedAt, now = Date.now()) {
  const age = formatAge(exportedAt, now);
  const stale = isStale(exportedAt, now);

  let label;
  let what;
  if (source === "api") {
    label = "Live";
    what = "Live data from the server.";
  } else if (source === "static-only") {
    label = "Static";
    what = "Static data file. There is no live server in this mode.";
  } else {
    label = "Static";
    what = `Static snapshot. ${NOTE_TEXT[note] || ""}`.trim();
  }

  const warning = stale ? " This data is older than 3 hours." : "";
  return { label, age, stale, title: `${what} Updated ${age}.${warning}` };
}
