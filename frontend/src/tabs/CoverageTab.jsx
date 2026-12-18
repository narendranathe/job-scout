/**
 * CoverageTab — Direct Sourcing coverage: what is (and is not) being
 * collected, so a silent gap cannot hide again.
 *
 * Self-contained: it fetches its own data (live /api/direct/coverage, then the
 * static direct-coverage.json) and only needs the theme tokens plus, for the
 * feed-cap notice, the already-loaded api-data.json object.
 *
 * Props: state = { t, data?, initialDoc?, allowSample? }
 *   t           theme tokens (TH.light / TH.dark)
 *   data        api-data.json (optional) — feed-cap notice shows only when it carries a total
 *   initialDoc  pre-loaded coverage document (tests / harness; skips fetching)
 *   allowSample also try direct-coverage.sample.json (also enabled by ?coverage_sample=1)
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchCoverage, feedCapInfo, normalizeCoverage, schemaIsNewer } from "../lib/directApi.js";
import { CoverageHealthBanner } from "../components/CoverageHealthBanner.jsx";
import { CoverageTargetTable } from "../components/CoverageTargetTable.jsx";
import { CoverageFunnel } from "../components/CoverageFunnel.jsx";
import { CoverageFreshness } from "../components/CoverageFreshness.jsx";
import { CoverageNotCovered } from "../components/CoverageNotCovered.jsx";
import { CoverageNotices } from "../components/CoverageNotices.jsx";
import { FONT_DISPLAY } from "../lib/theme.js";

const wantsSample = () => {
  try { return new URLSearchParams(window.location.search).get("coverage_sample") === "1"; } catch { return false; }
};

export function CoverageTab({ state }) {
  const { t, data, initialDoc, allowSample } = state;
  const [doc, setDoc] = useState(() => normalizeCoverage(initialDoc));
  const [source, setSource] = useState(null);
  const [loading, setLoading] = useState(!initialDoc);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    try {
      const r = await fetchCoverage({ signal, allowSample: !!allowSample || wantsSample() });
      setDoc(r.doc); setSource(r.source); setError(r.error);
    } catch (e) {
      if (e && e.name !== "AbortError") setError(e.message);
    } finally { setLoading(false); }
  }, [allowSample]);

  useEffect(() => {
    if (initialDoc) return undefined;
    const ac = new AbortController();
    load(ac.signal);
    return () => ac.abort();
  }, [initialDoc, load]);

  const feedCap = useMemo(() => feedCapInfo(data), [data]);

  return (
    <div className="cov-root" style={{ display: "flex", flexDirection: "column", gap: 16, color: t.tx }}>
      <style>{`
        .cov-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
        .cov-funnel-row{display:grid;grid-template-columns:150px 1fr 56px;gap:4px 12px;align-items:center}
        .cov-funnel-note{grid-column:2 / 4;margin-top:-2px}
        .cov-hist{display:flex;align-items:flex-end;gap:10px;height:190px}
        .cov-hist-col{flex:1;min-width:0;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:center}
        .cov-hist-bar{width:100%;max-width:56px;min-height:0;border-radius:4px 4px 0 0;display:flex;flex-direction:column;justify-content:flex-start;overflow:hidden}
        @media(max-width:768px){
          .cov-grid{grid-template-columns:1fr}
          .cov-hide-sm{display:none}
        }
        @media(max-width:480px){
          .cov-funnel-row{grid-template-columns:1fr 48px}
          .cov-funnel-track{grid-column:1 / 3;grid-row:2}
          .cov-funnel-note{grid-column:1 / 3}
          .cov-hist{gap:4px;height:160px}
          .cov-hide-xs{display:none}
          .cov-root section{padding:16px!important}
        }
      `}</style>

      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <h2 style={{ margin: 0, fontSize: 22, fontFamily: FONT_DISPLAY, color: t.tx }}>Direct sourcing coverage</h2>
        <button type="button" onClick={() => load()} disabled={loading} data-testid="cov-refresh"
          style={{ marginLeft: "auto", padding: "8px 14px", borderRadius: 8, border: `1px solid ${t.bd}`, background: "transparent", color: t.txS, fontSize: 14, cursor: loading ? "wait" : "pointer", fontFamily: "inherit" }}>
          {loading ? "Loading…" : "↻ Refresh"}
        </button>
      </div>

      {!doc && (
        <div data-testid="cov-empty" role="status" style={{ padding: 24, borderRadius: 14, background: t.cd, border: `1px solid ${t.bd}`, color: t.tx }}>
          <strong>{loading ? "Loading coverage…" : "No coverage data available."}</strong>
          {!loading && (
            <div style={{ fontSize: 14, color: t.txS, marginTop: 8 }}>
              Run <code>cd backend &amp;&amp; python -m direct sweep</code>, then <code>python -m direct export-coverage</code>
              {" "}to write <code>direct-coverage.json</code>. {error && <span style={{ overflowWrap: "anywhere" }}>({error})</span>}
            </div>
          )}
          {feedCap && feedCap.hidden > 0 && !loading && (
            <div data-testid="cov-feedcap" style={{ marginTop: 12, fontSize: 14 }}>
              <strong>Feed cap:</strong> {feedCap.total} active jobs tracked, only {feedCap.shown} shown.
            </div>
          )}
        </div>
      )}

      {doc && (
        <>
          <CoverageHealthBanner t={t} doc={doc} />
          <CoverageNotices t={t} doc={doc} schemaNewer={schemaIsNewer(doc)} source={source} feedCap={feedCap} />
          <div className="cov-grid">
            <CoverageFunnel t={t} funnel={doc.funnel} />
            <CoverageFreshness t={t} freshness={doc.freshness} lag={doc.posted_lag} />
          </div>
          <CoverageTargetTable t={t} targets={doc.targets} />
          <CoverageNotCovered t={t} items={doc.not_covered} />
        </>
      )}
    </div>
  );
}
