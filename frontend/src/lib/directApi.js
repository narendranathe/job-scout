/**
 * Direct Sourcing coverage data — dual source, like the jobs hook in App.jsx:
 *
 *   1. live  GET {RENDER_API}/api/direct/coverage   (404 on Render unless a
 *            direct.db is deployed next to the server — that is normal)
 *   2. static ./direct-coverage.json                (written by
 *            `python -m direct export-coverage`, gitignored)
 *   3. sample ./direct-coverage.sample.json         (only when asked for:
 *            `{ allowSample: true }` or `?coverage_sample=1`, for local dev)
 *
 * Pure helpers (no React) live here too so they stay trivially testable.
 */
import { RENDER_API } from "./api.js";

export const SUPPORTED_SCHEMA = 1;
export const STATIC_COVERAGE_URL = "./direct-coverage.json";
export const SAMPLE_COVERAGE_URL = "./direct-coverage.sample.json";
export const ROLES_INDEX_URL = "./direct-roles/index.json";

const asArray = (v) => (Array.isArray(v) ? v : []);

/** Fill the optional sections so views never crash on an older/smaller document. */
export function normalizeCoverage(doc) {
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return null;
  const flags = doc.flags && typeof doc.flags === "object" ? doc.flags : {};
  return {
    ...doc,
    alarms: asArray(doc.alarms),
    targets: asArray(doc.targets),
    not_covered: asArray(doc.not_covered),
    health: doc.health && typeof doc.health === "object" ? doc.health : { level: "amber", reasons: [] },
    flags: { candidate_is_example: !!flags.candidate_is_example, degraded: asArray(flags.degraded) },
    funnel: doc.funnel && typeof doc.funnel === "object" ? doc.funnel : null,
    freshness: doc.freshness && typeof doc.freshness === "object" ? doc.freshness : null,
    posted_lag: doc.posted_lag && typeof doc.posted_lag === "object" ? doc.posted_lag : null,
  };
}

async function getJson(url, { signal, timeoutMs = 8000 } = {}) {
  const timeout = typeof AbortSignal !== "undefined" && AbortSignal.timeout ? AbortSignal.timeout(timeoutMs) : undefined;
  const sig = signal && timeout && AbortSignal.any ? AbortSignal.any([signal, timeout]) : (signal || timeout);
  const r = await fetch(url, { cache: "no-cache", signal: sig });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

/**
 * Resolve the coverage document.
 * @returns {Promise<{doc: object|null, source: "live"|"static"|"sample"|null, error: string|null}>}
 */
export async function fetchCoverage({ signal, allowSample = false, apiBase = RENDER_API } = {}) {
  const tried = [];
  const sources = [];
  if (apiBase) sources.push(["live", `${apiBase}/api/direct/coverage`]);
  sources.push(["static", STATIC_COVERAGE_URL]);
  if (allowSample) sources.push(["sample", SAMPLE_COVERAGE_URL]);
  for (const [source, url] of sources) {
    try {
      const doc = normalizeCoverage(await getJson(url, { signal }));
      if (doc) return { doc, source, error: null };
      tried.push(`${source}: not a coverage document`);
    } catch (e) {
      if (e && e.name === "AbortError") throw e;
      tried.push(`${source}: ${e.message}`);
    }
  }
  return { doc: null, source: null, error: tried.join("; ") };
}

/** True when a document's schema is newer than this UI understands. */
export const schemaIsNewer = (doc) => !!doc && Number(doc.schema_version) > SUPPORTED_SCHEMA;

/**
 * Feed-cap notice input: api-data.json is capped at 500 rows; once the export
 * adds the active-jobs total we can say how many are invisible.
 * Returns null (notice hidden) when no total is provided.
 */
export function feedCapInfo(data) {
  if (!data || typeof data !== "object") return null;
  const candidates = [data.total_active, data.stats && data.stats.total_active, data.metadata && data.metadata.total_active];
  const total = candidates.find((v) => typeof v === "number" && Number.isFinite(v) && v >= 0);
  if (total === undefined) return null;
  const shown = Array.isArray(data.jobs) ? data.jobs.length : 0;
  return { total, shown, hidden: Math.max(total - shown, 0) };
}

/** Hours between an ISO timestamp and `now` (ms); null when unparseable. */
export function hoursSince(iso, now = Date.now()) {
  const ms = Date.parse(iso || "");
  return Number.isNaN(ms) ? null : (now - ms) / 3600000;
}

/** "5m ago" / "3h ago" / "2d ago" / "never" — a stable, deterministic label. */
export function ageLabel(iso, now = Date.now()) {
  const h = hoursSince(iso, now);
  if (h === null) return "never";
  if (h < 0) return "just now";
  if (h < 1) return `${Math.max(Math.round(h * 60), 1)}m ago`;
  if (h < 48) return `${Math.round(h)}h ago`;
  return `${Math.round(h / 24)}d ago`;
}

/** Status vocabulary -> {icon, label, tone}; tone picks a theme colour (never colour alone). */
export const STATUS_META = {
  ok: { icon: "OK", label: "ok", tone: "ok" },
  empty: { icon: "○", label: "empty", tone: "muted" },
  partial: { icon: "◐", label: "partial", tone: "warn" },
  rate_limited: { icon: "⏳", label: "rate limited", tone: "warn" },
  timeout: { icon: "⌛", label: "timeout", tone: "warn" },
  robots_disallowed: { icon: "⊘", label: "robots disallow", tone: "warn" },
  blocked: { icon: "X", label: "blocked", tone: "bad" },
  not_found: { icon: "X", label: "not found", tone: "bad" },
  tenant_migrated: { icon: "↪", label: "tenant moved", tone: "bad" },
  error: { icon: "X", label: "error", tone: "bad" },
  restricted: { icon: "-", label: "restricted", tone: "muted" },
  unsupported: { icon: "−", label: "unsupported", tone: "muted" },
  never_swept: { icon: "·", label: "never swept", tone: "muted" },
};
export const statusMeta = (s) => STATUS_META[s] || { icon: "?", label: String(s || "unknown"), tone: "muted" };

/** Only http(s) URLs may become links. */
export const safeHref = (u) => (typeof u === "string" && /^https?:\/\//i.test(u.trim()) ? u.trim() : null);

/** Sort + filter the target table. `sort` = {key, dir: 1|-1}. */
export function sortFilterTargets(targets, { query = "", status = "all", sort = { key: "status", dir: 1 } } = {}) {
  const q = query.trim().toLowerCase();
  const rows = targets.filter((r) => {
    if (status === "problems" && (r.status === "ok" || r.status === "empty")) return false;
    if (status !== "all" && status !== "problems" && r.status !== status) return false;
    return !q || `${r.company} ${r.ats} ${r.status} ${r.detail || ""}`.toLowerCase().includes(q);
  });
  const severity = { bad: 0, warn: 1, muted: 2, ok: 3 };
  const key = (r) => {
    switch (sort.key) {
      case "status": return severity[statusMeta(r.status).tone] ?? 9;
      case "last_ok_at": return r.last_ok_at ? Date.parse(r.last_ok_at) : -Infinity;
      case "delta": return typeof r.delta === "number" ? r.delta : -Infinity;
      default: return r[sort.key];
    }
  };
  return rows.sort((a, b) => {
    const x = key(a), y = key(b);
    let c = 0;
    if (typeof x === "number" && typeof y === "number") c = x === y ? 0 : x < y ? -1 : 1;
    else c = String(x ?? "").localeCompare(String(y ?? ""), undefined, { sensitivity: "base" });
    return (c || a.company.localeCompare(b.company, undefined, { sensitivity: "base" })) * (c ? sort.dir : 1);
  });
}
