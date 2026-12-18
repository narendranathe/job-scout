import { currentAccessToken } from './supabase'

/**
 * API URL and auth-token helpers.
 *
 * The API base is resolved on every call, so a value saved in the
 * settings panel applies without a rebuild. With nothing configured the
 * base is the empty string, which means "the same origin as this page":
 * the dashboard works behind a reverse proxy or the Vite dev proxy with
 * no setup at all.
 */
export const STATIC_URL = "./api-data.json";

/**
 * Saved API base from the settings panel (localStorage key
 * "jobscout_api_url"). Empty string when nothing is saved or storage is
 * not available. Exported so the settings panel can show the saved value.
 */
export const _readApiUrl = () => {
  try { return (globalThis.localStorage?.getItem("jobscout_api_url") || "").trim(); }
  catch { return ""; }
};

/**
 * API base URL, no trailing slash. Lookup order:
 *   1. localStorage key "jobscout_api_url" (set via the settings panel)
 *   2. VITE_API_URL (build time)
 *   3. VITE_RENDER_URL (older name for the same thing)
 *   4. "" (same origin)
 */
export function apiBase() {
  const raw = _readApiUrl()
    || import.meta.env.VITE_API_URL
    || import.meta.env.VITE_RENDER_URL
    || "";
  return String(raw).trim().replace(/\/+$/, "");
}

/** Join the API base and a path such as "/api/data". */
export function apiUrl(path) {
  const p = String(path || "");
  return `${apiBase()}${p.startsWith("/") ? p : `/${p}`}`;
}

/**
 * False only in static mode (VITE_STATIC_MODE=1), where the site ships
 * a data file and has no backend to call. Same origin counts as
 * configured.
 */
export function apiAvailable() {
  return import.meta.env.VITE_STATIC_MODE !== "1";
}

/** Short label for error text: the configured base, or "this site". */
export function apiTarget() {
  return apiBase() || "this site";
}

/**
 * Vault auth helpers.
 *
 * When the backend has API_SECRET set, every /api/vault/* call must
 * carry ``Authorization: Bearer <token>``. We read the token from
 * localStorage (key "vault_token") so the user can set it once via the
 * SetupPanel.
 *
 * apiToken()    - safe read, returns "" outside browser
 * authHeaders() - spreadable into ``headers: { ... }`` only when a token
 *                 exists, so calls in dev (no API_SECRET) work unchanged.
 */
export const apiToken = () => {
  if (typeof window === "undefined") return "";
  try { return window.localStorage.getItem("vault_token") || ""; }
  catch { return ""; }
};

export const authHeaders = () => {
  if (currentAccessToken) return { Authorization: `Bearer ${currentAccessToken}` }
  // Fallback to legacy vault_token during transition period
  const t = apiToken()
  return t ? { Authorization: `Bearer ${t}` } : {}
}
