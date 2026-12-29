/**
 * Pure helpers for keeping the tracker safe.
 *
 * The browser holds the full copy of the saved and applied jobs. The free API
 * can lose its database on any restart, so the dashboard sends local rows back
 * and lets the owner export and import a backup. Nothing here touches the
 * network, the page or storage, so every function is easy to test.
 *
 *   mergeApplications(local, serverList)   newer updated_at wins, nothing dropped
 *   rowsToResend(local, serverList)        local rows the server lacks or holds older
 *   toCsv(rows)                            spreadsheet file, formula-safe
 *   parseBackup(text)                      read a backup file, reject bad rows
 *   buildBackup / backupFileName           write a backup file
 *   chunkRows                              split a long list into request sized parts
 *
 * A row is the object the server returns from GET /api/applications:
 * external_id, title, company, url, status, relevance_score, salary_min,
 * salary_max, location, notes, resume_version, saved_at, applied_at, updated_at,
 * content_hash.
 */

/** Statuses the tracker shows. "removed" is a server-side marker, never kept here. */
export const TRACKER_STATUSES = ["saved", "applied", "interview", "offer", "rejected"];

/** Rows per import request. The server accepts 2000; smaller keeps each request quick. */
export const IMPORT_BATCH_SIZE = 500;

/** CSV columns, in order. */
export const CSV_COLUMNS = [
  "company", "title", "status", "saved_at", "applied_at", "updated_at",
  "location", "salary_min", "salary_max", "resume_version", "url", "notes",
];

const BACKUP_FORMAT = "jobscout-applications";
const BACKUP_VERSION = 1;

/* ═══ Times ═══ */

/**
 * A timestamp as milliseconds. A missing or unreadable value is -Infinity, the
 * oldest possible time, so it never beats a row that has a real one.
 * Reads both "2026-03-10T12:00:00.123Z" (the browser) and
 * "2026-03-10T12:00:00.123456+00:00" (the server). A time with no zone is UTC.
 */
function stamp(row) {
  const value = row && row.updated_at;
  if (typeof value !== "string" || !value.trim()) return -Infinity;
  let s = value.trim().replace(" ", "T").replace(/(\.\d{3})\d+/, "$1");
  if (/T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(s)) s += "Z";
  const ms = Date.parse(s);
  return Number.isNaN(ms) ? -Infinity : ms;
}

/* ═══ Merge ═══ */

const hasId = (r) => r && typeof r === "object" && typeof r.external_id === "string" && r.external_id !== "";

/** Rows from a map keyed by external_id or from a list. Entries with no id are left out. */
function rowsOf(source) {
  if (!source) return [];
  const rows = Array.isArray(source) ? source : Object.values(source);
  return rows.filter(hasId);
}

/** Put a row in the map unless the map already holds a row that is as new or newer. */
function adopt(map, row) {
  const have = map.get(row.external_id);
  if (!have || stamp(row) > stamp(have)) map.set(row.external_id, row);
}

function newestById(source) {
  const map = new Map();
  for (const row of rowsOf(source)) adopt(map, row);
  return map;
}

/**
 * Combine the local tracker with the server's list. For each external_id the
 * row with the newer updated_at wins; on a tie the local row stays. A row that
 * only one side has is kept, so nothing is dropped. Returns a new map keyed by
 * external_id and holds the winning row objects themselves.
 *
 * One exception: a winner with no content_hash is copied with the other row's,
 * because that hash is how a republished posting is recognised and the server
 * does not always have it.
 */
export function mergeApplications(local, serverList) {
  const merged = newestById(local);
  for (const row of rowsOf(serverList)) adopt(merged, row);
  for (const row of [...rowsOf(local), ...rowsOf(serverList)]) {
    const winner = merged.get(row.external_id);
    if (row.content_hash && !winner.content_hash) {
      merged.set(row.external_id, { ...winner, content_hash: row.content_hash });
    }
  }
  return Object.fromEntries(merged);
}

/**
 * The local rows the server should get back: rows it does not have, and rows
 * it holds with an older updated_at.
 */
export function rowsToResend(local, serverList) {
  const server = newestById(serverList);
  const out = [];
  for (const row of newestById(local).values()) {
    const theirs = server.get(row.external_id);
    if (!theirs || stamp(row) > stamp(theirs)) out.push(row);
  }
  return out;
}

/* ═══ CSV ═══ */

function csvCell(value) {
  if (value === null || value === undefined) return "";
  let s = String(value);
  // A cell that starts with one of these is read as a formula by a spreadsheet.
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  if (/[",\r\n]/.test(s)) s = `"${s.replace(/"/g, '""')}"`;
  return s;
}

/** The rows as CSV text: a header row, then one line per row. */
export function toCsv(rows) {
  const lines = [CSV_COLUMNS.join(",")];
  for (const row of rows || []) {
    lines.push(CSV_COLUMNS.map((col) => csvCell(row ? row[col] : undefined)).join(","));
  }
  return lines.join("\n");
}

/* ═══ Backup file ═══ */

/** The object written to a backup file. */
export function buildBackup(rows, now = new Date()) {
  return {
    format: BACKUP_FORMAT,
    version: BACKUP_VERSION,
    exported_at: now.toISOString(),
    applications: rows,
  };
}

/** applications-YYYY-MM-DD.json or .csv */
export function backupFileName(ext, now = new Date()) {
  return `applications-${now.toISOString().slice(0, 10)}.${ext}`;
}

const failed = (error) => ({ rows: [], rejected: 0, error });

/**
 * Read a backup file. Accepts the file this app writes, an object with an
 * "applications" list, or a bare list (what the server export returns).
 * Rows with no external_id, rows that are not objects, and rows with a status
 * the tracker does not know (including "removed") are dropped and counted in
 * ``rejected``. A row with no status becomes "saved".
 *
 * Returns { rows, rejected }. A file that cannot be read returns
 * { rows: [], rejected: 0, error: "a plain sentence" }.
 */
export function parseBackup(text) {
  const raw = typeof text === "string" ? text.replace(/^\uFEFF/, "").trim() : "";
  if (!raw) return failed("This file is empty.");
  let data;
  try {
    data = JSON.parse(raw);
  } catch {
    return failed("This file is not a valid JSON file.");
  }
  const list = Array.isArray(data)
    ? data
    : (data && typeof data === "object" && Array.isArray(data.applications) ? data.applications : null);
  if (!list) return failed("This file does not hold a list of saved jobs.");

  const rows = [];
  let rejected = 0;
  for (const entry of list) {
    if (!hasId(entry)) { rejected++; continue; }
    if (entry.status === undefined || entry.status === null) {
      rows.push({ ...entry, status: "saved" });
    } else if (TRACKER_STATUSES.includes(entry.status)) {
      rows.push(entry);
    } else {
      rejected++;
    }
  }
  return { rows, rejected };
}

/* ═══ Misc ═══ */

/** Split a list into parts of at most ``size`` items. */
export function chunkRows(rows, size = IMPORT_BATCH_SIZE) {
  const parts = [];
  for (let i = 0; i < rows.length; i += size) parts.push(rows.slice(i, i + size));
  return parts;
}

const jobs = (n) => `${n} saved ${n === 1 ? "job" : "jobs"}`;

/** Notice after the tracker was sent back to a server that had lost it. */
export const restoredNotice = (n) => `Restored ${jobs(n)} to the server.`;

/** Notice after a backup file was loaded. */
export const importedNotice = (imported, skipped) => `Imported ${imported}, skipped ${skipped}.`;
