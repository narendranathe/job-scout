/**
 * Freshness histogram of open roles by hours since OUR first_seen_at (never
 * posted_at — aggregator timestamps lag), plus the separate posted_at lag summary.
 */
import { CoverageCard } from "./CoverageParts.jsx";

const fmtH = (h) => (h == null ? "–" : h >= 48 ? `${Math.round(h / 24)}d` : `${h}h`);

export function CoverageFreshness({ t, freshness, lag }) {
  const buckets = freshness?.buckets || [];
  const max = Math.max(...buckets.map((b) => b.all), 1);
  return (
    <CoverageCard t={t} title="Freshness" testId="cov-freshness"
      hint="Open roles by time since first_seen_at (when this system first saw them), not the employer or aggregator posted date.">
      {buckets.length === 0 || !freshness.total ? (
        <div style={{ fontSize: 14, color: t.txM }}>No open roles recorded yet.</div>
      ) : (
        <div data-testid="cov-freshness-bars" role="list" className="cov-hist">
          {buckets.map((b) => (
            <div key={b.label} role="listitem" className="cov-hist-col" aria-label={`${b.label}: ${b.all} roles (${b.PASS} PASS, ${b.MAYBE} MAYBE)`}>
              <div style={{ fontSize: 13, fontWeight: 700, color: t.tx }}>{b.all}</div>
              <div className="cov-hist-bar" aria-hidden="true" style={{ height: `${Math.max(b.all / max * 100, b.all ? 3 : 0)}%`, background: t.ac, opacity: .85 }}>
                {b.PASS > 0 && <div style={{ height: `${b.PASS / b.all * 100}%`, background: t.ok, borderRadius: "4px 4px 0 0" }} />}
              </div>
              <div style={{ fontSize: 12, color: t.txM, marginTop: 6, textAlign: "center" }}>{b.label}</div>
            </div>
          ))}
        </div>
      )}
      {buckets.length > 0 && <div style={{ fontSize: 12, color: t.txM, marginTop: 10 }}>Bright segment = PASS roles. Total open: {freshness.total}.</div>}
      <div data-testid="cov-lag" style={{ marginTop: 18, paddingTop: 14, borderTop: `1px solid ${t.bd}` }}>
        <div style={{ fontSize: 13, fontWeight: 700, color: t.txM, textTransform: "uppercase", letterSpacing: ".06em", marginBottom: 6 }}>
          posted_at lag (first seen − posted)
        </div>
        {!lag || !lag.n ? (
          <div style={{ fontSize: 14, color: t.txS }}>No roles carry a posted_at yet{lag?.missing_posted_at ? ` (${lag.missing_posted_at} without one)` : ""}.</div>
        ) : (
          <div style={{ fontSize: 14, color: t.tx, display: "flex", gap: 16, flexWrap: "wrap" }}>
            <span>median <strong>{fmtH(lag.median_hours)}</strong></span>
            <span>p90 <strong>{fmtH(lag.p90_hours)}</strong></span>
            <span>max <strong>{fmtH(lag.max_hours)}</strong></span>
            <span>n <strong>{lag.n}</strong></span>
            {lag.missing_posted_at > 0 && <span>{lag.missing_posted_at} without posted_at</span>}
            {lag.negative > 0 && <span>{lag.negative} dated after first seen</span>}
          </div>
        )}
        {lag?.note && <div style={{ fontSize: 12, color: t.txM, marginTop: 6 }}>{lag.note}</div>}
      </div>
    </CoverageCard>
  );
}
