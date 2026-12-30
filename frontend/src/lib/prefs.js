/**
 * Small preferences the dashboard remembers between visits.
 *
 *   theme  jobscout_theme  "light" or "dark"; with nothing saved, the
 *                          system setting decides
 *   sort   jobscout_sort   "relevance", "salary" or "date"
 *   tab    the URL hash, like #tracker
 *   switch jobscout_hide_no_sponsorship
 *                          "1" hides postings that say sponsorship is not
 *                          provided; off with nothing saved
 *
 * Filters, search text and multi-selects are not remembered on purpose: a
 * stale filter that hides jobs is worse than starting clean. The switch is a
 * lasting choice, not a filter: the page always says how many it hides.
 *
 * Reads fall back to the default and writes are ignored when storage is
 * blocked or the browser refuses, so none of this can break the page.
 */
import { defaultStorage, readItem, writeItem } from "./safeStorage.js";

export const THEME_KEY = "jobscout_theme";
export const SORT_KEY = "jobscout_sort";
export const HIDE_NO_SPONSORSHIP_KEY = "jobscout_hide_no_sponsorship";

const THEMES = ["light", "dark"];
export const SORT_VALUES = ["relevance", "salary", "date"];
export const DEFAULT_SORT = "relevance";

export const DEFAULT_TAB = "jobs";
// The tabs every dashboard has. Profile is a tab of its own only when there
// is no sign-in, but it can always be opened from the user menu, so a #profile
// link is always valid.
export const BASE_TABS = ["jobs", "rare", "analytics", "companies", "trends", "tracker", "vault", "pipeline", "monitor", "coverage"];
const KNOWN_TABS = [...BASE_TABS, "profile"];

const defaultMatchMedia = () => {
  try {
    const w = typeof window !== "undefined" ? window : globalThis;
    return typeof w.matchMedia === "function" ? w.matchMedia.bind(w) : null;
  } catch {
    return null;
  }
};

const defaultWindow = () => (typeof window !== "undefined" ? window : null);

/** The saved theme, else the system setting, else light. */
export function readTheme(storage = defaultStorage(), matchMedia = defaultMatchMedia()) {
  const saved = readItem(storage, THEME_KEY);
  if (THEMES.includes(saved)) return saved;
  try {
    const query = matchMedia ? matchMedia("(prefers-color-scheme: dark)") : null;
    if (query && query.matches) return "dark";
  } catch {
    /* no usable system setting */
  }
  return "light";
}

/** Remember the theme the user picked. */
export function saveTheme(mode, storage = defaultStorage()) {
  if (THEMES.includes(mode)) writeItem(storage, THEME_KEY, mode);
}

/** The saved sort order, or relevance. */
export function readSort(storage = defaultStorage()) {
  const saved = readItem(storage, SORT_KEY);
  return SORT_VALUES.includes(saved) ? saved : DEFAULT_SORT;
}

/** Remember the sort order the user picked. */
export function saveSort(value, storage = defaultStorage()) {
  if (SORT_VALUES.includes(value)) writeItem(storage, SORT_KEY, value);
}

/** Whether the user turned the switch on. Off unless saved. */
export function readHideNoSponsorship(storage = defaultStorage()) {
  return readItem(storage, HIDE_NO_SPONSORSHIP_KEY) === "1";
}

export function saveHideNoSponsorship(on, storage = defaultStorage()) {
  writeItem(storage, HIDE_NO_SPONSORSHIP_KEY, on ? "1" : "0");
}

/** The tab named by a hash like "#tracker", or null for anything else. */
export function tabFromHash(hash) {
  if (typeof hash !== "string" || !hash.startsWith("#")) return null;
  const name = hash.slice(1);
  return KNOWN_TABS.includes(name) ? name : null;
}

/** The tab named by the page address, or null. */
export function readTabFromLocation(loc = defaultWindow()?.location) {
  return tabFromHash(loc && loc.hash);
}

/**
 * Put the tab in the page address without adding a history entry. The
 * default tab keeps the address clean while there is no hash yet.
 */
export function writeTabHash(tab, win = defaultWindow()) {
  try {
    if (!win || !win.location || !win.history || !KNOWN_TABS.includes(tab)) return;
    const target = `#${tab}`;
    if (win.location.hash === target) return;
    if (tab === DEFAULT_TAB && !win.location.hash) return;
    win.history.replaceState(win.history.state, "", `${win.location.pathname}${win.location.search}${target}`);
  } catch {
    /* the address is a convenience, never a requirement */
  }
}
