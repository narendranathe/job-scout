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
 * Owner auth helpers.
 *
 * The API only answers its owner on every route that touches personal data
 * (applications, resume versions, vault, profile, scrape, admin). A call has
 * to carry one of: a Supabase access token, the saved API token, or the CSRF
 * token of a PIN session.
 *
 * apiToken()     - safe read of the saved API token (localStorage key
 *                  "vault_token"), "" outside a browser
 * csrfHeaders()  - {"X-CSRF-Token": ...} after a PIN login, else {}
 * authHeaders()  - spreadable into ``headers: { ... }``: Authorization from
 *                  the signed-in Supabase session, else from the saved token,
 *                  plus the CSRF token when there is one. Empty when the
 *                  caller has nothing, so calls to a server in open
 *                  development mode work unchanged.
 */
export const apiToken = () => {
  if (typeof window === "undefined") return "";
  try { return window.localStorage.getItem("vault_token") || ""; }
  catch { return ""; }
};

const CSRF_KEY = "jobscout_csrf";

export const csrfHeaders = () => {
  if (typeof window === "undefined") return {};
  try {
    const csrf = window.localStorage.getItem(CSRF_KEY) || "";
    return csrf ? { "X-CSRF-Token": csrf } : {};
  } catch { return {}; }
};

export const authHeaders = () => {
  if (currentAccessToken) return { Authorization: `Bearer ${currentAccessToken}`, ...csrfHeaders() }
  // Fallback to legacy vault_token during transition period
  const t = apiToken()
  return { ...(t ? { Authorization: `Bearer ${t}` } : {}), ...csrfHeaders() }
}

/** What a 401 or 403 means for the person using the dashboard. */
export const OWNER_SIGN_IN_MESSAGE = "Sign-in with the owner account is needed."

/**
 * One sentence for a failed call. 401 and 403 mean "not the owner" (or not
 * signed in), anything else keeps the status and the server's own text.
 */
export function failureText(status, serverError) {
  if (status === 401 || status === 403) return OWNER_SIGN_IN_MESSAGE
  const detail = serverError ? `: ${serverError}` : ""
  return `The server answered ${status}${detail}.`
}
