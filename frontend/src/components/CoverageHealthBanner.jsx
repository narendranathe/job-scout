/**
 * Health banner: overall red/amber/green with icon + words, then the alarms
 * (alarms come first — they are what a human has to act on).
 */
import { ageLabel } from "../lib/directApi.js";
import { toneColor } from "./CoverageParts.jsx";

const LEVELS = {
  red: { icon: "X", title: "Coverage problems need attention", tone: "bad" },
  amber: { icon: "!", title: "Coverage is partly degraded", tone: "warn" },
  green: { icon: "OK", title: "Coverage is healthy", tone: "ok" },
};
const SEV = { critical: { icon: "X", label: "critical", tone: "bad" }, warning: { icon: "!", label: "warning", tone: "warn" },
  info: { icon: "ℹ", label: "info", tone: "muted" } };
const KIND = { new_failure: "Newly failing", count_drop: "Count dropped", tenant_migrated: "Tenant moved", token_404: "Dead board token",
  failing: "Still failing", stale_run: "Stale sweep", no_runs: "No sweep recorded" };

export function CoverageHealthBanner({ t, doc }) {
  const level = LEVELS[doc.health.level] || LEVELS.amber;
  const c = toneColor(t, level.tone);
  const run = doc.latest_run;
  return (
    <div data-testid="cov-health">
      <div role="status" style={{ display: "flex", gap: 14, alignItems: "flex-start", padding: "16px 20px", borderRadius: 14,
        background: `${c}1A`, border: `2px solid ${c}`, color: t.tx }}>
        <span aria-hidden="true" style={{ fontSize: 26, lineHeight: 1, color: c, fontWeight: 800 }}>{level.icon}</span>
        <div style={{ minWidth: 0 }}>
          <div style={{ fontSize: 18, fontWeight: 700 }}>
            <span style={{ textTransform: "uppercase", fontSize: 13, letterSpacing: ".08em", marginRight: 8 }}>{doc.health.level}</span>
            {level.title}
          </div>
          <div style={{ fontSize: 14, color: t.txS, marginTop: 4 }}>
            {(doc.health.reasons || []).join(" · ")}
            {run && <> · last sweep {ageLabel(run.finished_at || run.started_at)}{run.mode ? ` (${run.mode})` : ""}</>}
          </div>
        </div>
      </div>
      <div data-testid="cov-alarms" style={{ marginTop: 14 }}>
        <h3 style={{ margin: "0 0 10px", fontSize: 13, color: t.txM, fontWeight: 700, textTransform: "uppercase", letterSpacing: ".08em" }}>
          Alarms ({doc.alarms.length})
        </h3>
        {doc.alarms.length === 0 ? (
          <div style={{ fontSize: 14, color: t.txS }}>No alarms. Every collector that ran reported ok or empty.</div>
        ) : (
          <ul style={{ listStyle: "none", padding: 0, display: "flex", flexDirection: "column", gap: 8 }}>
            {doc.alarms.map((a) => {
              const s = SEV[a.severity] || SEV.info;
              const sc = toneColor(t, s.tone);
              return (
                <li key={a.key} style={{ display: "flex", gap: 10, alignItems: "flex-start", padding: "10px 14px", borderRadius: 10,
                  background: t.cd, border: `1px solid ${t.bd}`, borderLeft: `4px solid ${sc}`, color: t.tx, fontSize: 14 }}>
                  <span aria-hidden="true" style={{ color: sc, fontWeight: 800 }}>{s.icon}</span>
                  <span style={{ minWidth: 0 }}>
                    <strong>{s.label}</strong> · {KIND[a.kind] || a.kind}
                    {a.company && <> · <strong>{a.company}</strong>{a.ats ? ` (${a.ats})` : ""}</>}
                    {a.status && <span style={{ color: t.txS }}> — {a.status}</span>}
                    {a.detail && <div style={{ color: t.txS, fontSize: 13, marginTop: 2, overflowWrap: "anywhere" }}>{a.detail}</div>}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
