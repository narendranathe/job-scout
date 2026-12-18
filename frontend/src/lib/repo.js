/**
 * Public repository URL for links to the project, or null when none is
 * configured. Set VITE_REPO_URL at build time; no URL is baked in.
 */
export function repoUrl() {
  const v = import.meta.env.VITE_REPO_URL;
  return v ? String(v).replace(/\/+$/, '') : null;
}
