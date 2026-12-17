/** Explicit gaps: targets nobody is collecting from, with careers links so a human can look. */
import { safeHref } from "../lib/directApi.js";
import { CoverageCard, StatusChip } from "./CoverageParts.jsx";

export function CoverageNotCovered({ t, items }) {
  return (
    <CoverageCard t={t} title={`Not covered (${items.length})`} testId="cov-not-covered"
      hint="These employers return no roles to this system. That is a gap, not an empty result.">
      {items.length === 0 ? (
        <div style={{ fontSize: 14, color: t.txS }}>Every configured target is being collected.</div>
      ) : (
        <ul style={{ listStyle: "none", padding: 0, display: "flex", flexDirection: "column", gap: 8, maxHeight: 420, overflowY: "auto" }}>
          {items.map((g) => {
            const href = safeHref(g.careers_url);
            return (
              <li key={`${g.company}|${g.ats}`} className="cov-gap" style={{ padding: "10px 12px", borderRadius: 10, background: t.bgS, border: `1px solid ${t.bd}`, color: t.tx }}>
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <strong style={{ fontSize: 14 }}>{g.company}</strong>
                  <span style={{ fontSize: 12, color: t.txM }}>{g.ats}</span>
                  <StatusChip t={t} status={g.status} />
                  {href ? (
                    <a href={href} target="_blank" rel="noopener noreferrer" style={{ fontSize: 13, color: t.ac, fontWeight: 600, marginLeft: "auto" }}>
                      Careers page ↗
                    </a>
                  ) : (
                    <span style={{ fontSize: 12, color: t.txM, marginLeft: "auto" }}>no careers link</span>
                  )}
                </div>
                <div style={{ fontSize: 13, color: t.txS, marginTop: 4 }}>{g.reason}{g.detail ? ` — ${g.detail}` : ""}</div>
              </li>
            );
          })}
        </ul>
      )}
    </CoverageCard>
  );
}
