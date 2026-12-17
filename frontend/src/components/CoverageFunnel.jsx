/** Funnel bars for the latest sweep: collected -> deduped -> knockouts -> scored -> PASS/MAYBE -> reranked. */
import { CoverageCard } from "./CoverageParts.jsx";

export function CoverageFunnel({ t, funnel }) {
  const body = (() => {
    if (!funnel) return <div style={{ fontSize: 14, color: t.txM }}>No sweep recorded yet.</div>;
    const cuts = funnel.cuts || {};
    const steps = [
      { key: "collected", label: "Collected", n: funnel.collected, note: cuts.collect_dropped ? `${cuts.collect_dropped} dropped at collection` : "" },
      { key: "after_dedupe", label: "After dedupe", n: funnel.after_dedupe, note: `−${cuts.dedupe ?? 0} duplicates` },
      { key: "after_knockouts", label: "After knockouts", n: funnel.after_knockouts, note: `−${cuts.knockouts ?? 0} knocked out (reason kept)` },
      { key: "scored", label: "Scored", n: funnel.scored, note: funnel.unscored ? `${funnel.unscored} unscored (degraded stage?)` : "" },
      { key: "PASS", label: "PASS", n: funnel.PASS, accent: t.ok },
      { key: "MAYBE", label: "MAYBE", n: funnel.MAYBE, accent: t.wm },
      { key: "reranked", label: "Reranked (LLM)", n: funnel.reranked, note: funnel.reranked ? "" : "rerank did not run" },
    ];
    const max = Math.max(funnel.collected || 0, 1);
    return (
      <ol data-testid="cov-funnel-steps" style={{ listStyle: "none", padding: 0, display: "flex", flexDirection: "column", gap: 10 }}>
        {steps.map((s) => (
          <li key={s.key} className="cov-funnel-row">
            <div className="cov-funnel-label" style={{ fontSize: 14, color: t.tx, fontWeight: 600 }}>{s.label}</div>
            <div className="cov-funnel-track" style={{ background: t.bgS, borderRadius: 6, height: 22, overflow: "hidden" }} aria-hidden="true">
              <div style={{ width: `${Math.max((s.n || 0) / max * 100, s.n ? 1.5 : 0)}%`, height: "100%", background: s.accent || t.ac, opacity: .85 }} />
            </div>
            <div className="cov-funnel-n" style={{ fontSize: 14, color: t.tx, fontWeight: 700, textAlign: "right" }}>{s.n ?? 0}</div>
            <div className="cov-funnel-note" style={{ fontSize: 12, color: t.txM }}>{s.note}</div>
          </li>
        ))}
      </ol>
    );
  })();
  return (
    <CoverageCard t={t} title="Funnel (latest sweep)" testId="cov-funnel"
      hint={funnel ? `run #${funnel.run_id}${funnel.mode ? ` · ${funnel.mode}` : ""} — knockouts run before any score threshold` : undefined}>
      {body}
    </CoverageCard>
  );
}
