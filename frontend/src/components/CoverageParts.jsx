/**
 * Small shared pieces for the Coverage tab: card wrapper, status chip,
 * delta badge. Colour is never the only signal (WCAG 1.4.1): every state
 * carries an icon glyph AND a text label, mirroring the Jobs match chips.
 */
import { statusMeta } from "../lib/directApi.js";

export const toneColor = (t, tone) =>
  tone === "ok" ? t.ok : tone === "bad" ? t.er : tone === "warn" ? t.wm : t.txM;

export function CoverageCard({ t, title, hint, testId, children, style }) {
  return (
    <section data-testid={testId} aria-label={title}
      style={{ background: t.cd, borderRadius: 14, padding: 24, border: `1px solid ${t.bd}`, boxShadow: t.shS, minWidth: 0, ...style }}>
      <h3 style={{ margin: hint ? "0 0 4px" : "0 0 18px", fontSize: 13, color: t.txM, fontWeight: 700, textTransform: "uppercase", letterSpacing: ".08em" }}>
        {title}
      </h3>
      {hint && <div style={{ fontSize: 13, color: t.txM, margin: "0 0 16px" }}>{hint}</div>}
      {children}
    </section>
  );
}

export function StatusChip({ t, status }) {
  const m = statusMeta(status);
  const c = toneColor(t, m.tone);
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 13, fontWeight: 600, padding: "3px 9px",
      borderRadius: 6, background: `${c}1F`, color: t.tx, border: `1px solid ${c}`, whiteSpace: "nowrap" }}>
      <span aria-hidden="true" style={{ color: c, fontWeight: 800 }}>{m.icon}</span>{m.label}
    </span>
  );
}

export function DeltaBadge({ t, delta, previous }) {
  if (typeof delta !== "number") {
    return <span style={{ color: t.txM }} title={previous == null ? "no previous count" : "not comparable"}>–</span>;
  }
  const up = delta > 0, down = delta < 0;
  const c = up ? t.ok : down ? t.er : t.txM;
  const text = `${up ? "▲ +" : down ? "▼ −" : "= "}${Math.abs(delta)}`;
  return (
    <span title={`previous count ${previous}`} aria-label={`${up ? "up" : down ? "down" : "unchanged"} ${Math.abs(delta)}`}
      style={{ fontSize: 13, fontWeight: 700, padding: "2px 8px", borderRadius: 6, background: `${c}1F`, color: t.tx, border: `1px solid ${c}`, whiteSpace: "nowrap" }}>
      <span style={{ color: c }}>{text}</span>
    </span>
  );
}
