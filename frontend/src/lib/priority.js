/**
 * The priority company list, its mode and the score sliders.
 *
 * They are kept in this browser under "jobscout_priority" as
 *   {v: 1, mode, weights, companies: [name]}
 * because the server's copy does not last. An older server list is copied
 * here once, into a browser that has nothing saved.
 *
 * Only names are stored. Whether a company is one we know, and where it
 * stands in the list, is worked out by name when it is needed, so a list
 * made before the company list loaded is still right.
 *
 * Nothing here throws: a browser that blocks or fills its storage just
 * forgets, and a record that cannot be read counts as nothing saved.
 */
import { defaultStorage, readItem, writeItem } from "./safeStorage.js";
import { DEFAULT_SCORE_WEIGHTS } from "./jobConstants.js";

export const PRIORITY_KEY = "jobscout_priority";

const MODES = ["score_boost", "hard_sort"];
const DEFAULT_MODE = MODES[0];

const clean = (name) => (typeof name === "string" ? name.trim() : "");
const keyOf = (name) => clean(name).toLowerCase();

/** What a browser with nothing saved starts with. */
export function defaultPriority() {
  return { mode: DEFAULT_MODE, weights: { ...DEFAULT_SCORE_WEIGHTS }, companies: [] };
}

/** A value that may already be parsed, or JSON text. */
function parsed(value) {
  if (typeof value !== "string") return value;
  try {
    return JSON.parse(value);
  } catch {
    return null;
  }
}

/** Company names, one each. Older lists hold {name, status} objects. */
function companyNames(list) {
  const names = [];
  for (const entry of Array.isArray(list) ? list : []) {
    const name = clean(typeof entry === "string" ? entry : entry?.name);
    if (name && priorityIndex(name, names) === -1) names.push(name);
  }
  return names;
}

/** The four slider values, each between 0 and 100. */
function sliderValues(raw) {
  return Object.fromEntries(Object.entries(DEFAULT_SCORE_WEIGHTS).map(([key, fallback]) => {
    const value = raw?.[key];
    return [key, typeof value === "number" && value >= 0 && value <= 100 ? value : fallback];
  }));
}

function record(mode, weights, companies) {
  return {
    mode: MODES.includes(mode) ? mode : DEFAULT_MODE,
    weights: sliderValues(weights),
    companies: companyNames(companies),
  };
}

/** The saved list, mode and sliders, or null when nothing usable is saved. */
export function readPriority(storage = defaultStorage()) {
  const saved = parsed(readItem(storage, PRIORITY_KEY));
  if (saved?.v !== 1 || !Array.isArray(saved.companies)) return null;
  return record(saved.mode, saved.weights, saved.companies);
}

export function writePriority({ mode, weights, companies }, storage = defaultStorage()) {
  writeItem(storage, PRIORITY_KEY, JSON.stringify({ v: 1, mode, weights, companies }));
}

/**
 * The one-time copy of the list an older dashboard saved on the server.
 * ``profile`` is the loaded profile. Returns what was copied, or null when
 * the browser already has something saved (an emptied list counts) or the
 * server holds nothing but the defaults.
 */
export function copyServerPriority(profile, storage = defaultStorage()) {
  if (!profile || readPriority(storage)) return null;
  const copy = record(profile.priority_mode, parsed(profile.score_weights), parsed(profile.priority_companies));
  if (JSON.stringify(copy) === JSON.stringify(defaultPriority())) return null;
  writePriority(copy, storage);
  return copy;
}

/**
 * The companies the dashboard knows: those with jobs in the loaded feed, plus
 * the roster when the API gave one. One entry each, in the roster's spelling
 * where it has one, as {name, job_count, tier}.
 */
export function knownCompanies(jobs, roster) {
  const known = new Map();
  for (const company of roster || []) {
    const name = clean(company?.name);
    if (name) known.set(keyOf(name), { name, tier: company.tier, job_count: company.job_count_30d || 0 });
  }
  const inFeed = new Map();
  for (const job of jobs || []) {
    const name = clean(job?.company);
    if (!name) continue;
    const seen = inFeed.get(keyOf(name));
    if (seen) seen.job_count += 1;
    else inFeed.set(keyOf(name), { name, job_count: 1 });
  }
  for (const [key, company] of inFeed) {
    const listed = known.get(key);
    if (listed) listed.job_count = company.job_count;
    else known.set(key, company);
  }
  return [...known.values()];
}

/** The known company with this whole name, ignoring case, or undefined. */
export function findCompany(name, known) {
  const key = keyOf(name);
  return key ? known.find((c) => keyOf(c.name) === key) : undefined;
}

/** Where a company stands in the list of names, ignoring case, or -1. */
export function priorityIndex(name, companies) {
  const key = keyOf(name);
  return key ? companies.findIndex((c) => keyOf(c) === key) : -1;
}

/**
 * Add one company to the list of names. A known company is stored in its
 * known spelling, an unknown one as typed. Returns {companies, name, added};
 * for a duplicate ``name`` is the spelling already in the list.
 */
export function addCompany(companies, input, known) {
  const typed = clean(input);
  const at = priorityIndex(typed, companies);
  if (!typed || at !== -1) return { companies, name: at === -1 ? "" : companies[at], added: false };
  const name = findCompany(typed, known)?.name ?? typed;
  return { companies: [...companies, name], name, added: true };
}
