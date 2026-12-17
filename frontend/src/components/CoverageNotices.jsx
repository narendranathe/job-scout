/** Degraded-component and example-profile warnings, plus the 500-row feed-cap notice. */
import { toneColor } from "./CoverageParts.jsx";

const Box = ({ t, tone, icon, testId, children }) => {
  const c = toneColor(t, tone);
  return (
    <div role="note" data-testid={testId} style={{ display: "flex", gap: 10, padding: "12px 16px", borderRadius: 10, background: `${c}1A`,
      border: `1px solid ${c}`, color: t.tx, fontSize: 14 }}>
      <span aria-hidden="true" style={{ color: c, fontWeight: 800 }}>{icon}</span>
      <div style={{ minWidth: 0 }}>{children}</div>
    </div>
  );
};

export function CoverageNotices({ t, doc, schemaNewer, source, feedCap }) {
  const items = [];
  if (schemaNewer) items.push(
    <Box key="schema" t={t} tone="warn" icon="⚠" testId="cov-warn-schema">
      This coverage file uses a newer schema (v{doc.schema_version}) than the dashboard understands; some sections may be missing.
    </Box>);
  if (doc.flags.candidate_is_example) items.push(
    <Box key="example" t={t} tone="warn" icon="⚠" testId="cov-warn-example">
      <strong>Example profile in use.</strong> The last sweep scored roles against the placeholder profile, so verdicts do not reflect a real candidate.
      Create <code>backend/direct/candidate.local.json</code> (gitignored).
    </Box>);
  if (doc.flags.degraded.length) items.push(
    <Box key="degraded" t={t} tone="warn" icon="⚠" testId="cov-warn-degraded">
      <strong>Degraded components.</strong> Results are less precise until these recover:
      <ul style={{ margin: "4px 0 0 18px" }}>{doc.flags.degraded.map((d) => <li key={d}>{d}</li>)}</ul>
    </Box>);
  if (doc.truncated || doc.targets_omitted) items.push(
    <Box key="trunc" t={t} tone="muted" icon="ℹ" testId="cov-warn-truncated">
      The coverage file hit its size limit: {doc.targets_omitted || 0} healthy targets were left out of the table (problems are always kept).
    </Box>);
  if (feedCap && feedCap.hidden > 0) items.push(
    <Box key="cap" t={t} tone="warn" icon="⚠" testId="cov-feedcap">
      <strong>Feed cap:</strong> {feedCap.total} active jobs tracked, only {feedCap.shown} shown in the Jobs feed.
      {" "}{feedCap.hidden} are invisible there. Direct PASS/MAYBE roles are listed without that cap.
    </Box>);
  if (source && source !== "live") items.push(
    <Box key="src" t={t} tone="muted" icon="ℹ" testId="cov-source">
      Showing the {source === "sample" ? "built-in sample" : "exported static"} coverage file, not the live server.
    </Box>);
  if (!items.length) return null;
  return <div data-testid="cov-warnings" style={{ display: "flex", flexDirection: "column", gap: 10 }}>{items}</div>;
}
