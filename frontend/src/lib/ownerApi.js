/**
 * Calls to the routes that need the owner: the application tracker and the
 * named resume versions.
 *
 * Every call sends authHeaders() (Supabase token or saved API token, plus the
 * CSRF token of a PIN session), puts ids and keys through encodeURIComponent
 * (a Workday id contains slashes), and returns a result instead of throwing:
 *
 *   { ok: true,  status, data }
 *   { ok: false, status, data, message }   message is one plain sentence
 *
 * ``status`` is 0 when the server could not be reached. Callers show
 * ``failureNotice(...)`` when a save or a delete fails, so a failed write is
 * never silent.
 */
import { apiUrl, apiTarget, authHeaders, failureText } from "./api.js";

const JSON_HEADERS = { "Content-Type": "application/json" };

async function call(path, { method = "GET", json, body, signal } = {}) {
  const headers = { ...(json !== undefined ? JSON_HEADERS : {}), ...authHeaders() };
  const init = { method, headers };
  if (json !== undefined) init.body = JSON.stringify(json);
  else if (body !== undefined) init.body = body; // FormData: the browser sets the boundary
  if (signal) init.signal = signal;
  try {
    const resp = await fetch(apiUrl(path), init);
    let data = null;
    try { data = await resp.json(); } catch { /* empty or not JSON */ }
    if (resp.ok) return { ok: true, status: resp.status, data };
    return { ok: false, status: resp.status, data, message: failureText(resp.status, data && data.error) };
  } catch (e) {
    return {
      ok: false, status: 0, data: null,
      message: `Could not reach the API at ${apiTarget()}: ${e.message}`,
    };
  }
}

/** "Could not save the job. <reason>" for a failed result. */
export function failureNotice(action, result) {
  return `Could not ${action}. ${result.message}`;
}

const appPath = (extId) => `/api/applications/${encodeURIComponent(extId)}`;
const versionPath = (key) => `/api/resume/versions/${encodeURIComponent(key)}`;

/* Application tracker */
export const listApplications = (opts) => call("/api/applications", opts);
export const saveApplication = (entry) => call("/api/applications", { method: "POST", json: entry });
export const removeApplication = (extId) => call(appPath(extId), { method: "DELETE" });
export const patchApplication = (extId, fields) => call(appPath(extId), { method: "PATCH", json: fields });
/** Send many rows back to the server. Answers { inserted, updated, skipped, errors }. */
export const importApplications = (rows, opts) =>
  call("/api/applications/import", { method: "POST", json: { applications: rows }, ...opts });

/* Resume versions */
export const listResumeVersions = (opts) => call("/api/resume/versions", opts);
export const saveResumeVersion = (form) => call("/api/resume/versions", { method: "POST", json: form });
export const uploadResumeVersion = (formData) => call("/api/resume/versions/upload", { method: "POST", body: formData });
export const compareResumeVersions = (a, b) =>
  call(`/api/resume/versions/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`);
export const removeResumeVersion = (key) => call(versionPath(key), { method: "DELETE" });
