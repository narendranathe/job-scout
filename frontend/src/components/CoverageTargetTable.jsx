/** Per-target status table: sortable columns, text + status filter, last-ok age, delta badge. */
import { useMemo, useState } from "react";
import { ageLabel, hoursSince, safeHref, sortFilterTargets, STATUS_META } from "../lib/directApi.js";
import { CoverageCard, DeltaBadge, StatusChip } from "./CoverageParts.jsx";

const COLUMNS = [
  { key: "company", label: "Company" },
  { key: "ats", label: "ATS", cls: "cov-hide-sm" },
  { key: "status", label: "Status" },
  { key: "http_status", label: "HTTP", cls: "cov-hide-xs" },
  { key: "count", label: "Roles" },
  { key: "delta", label: "Δ" },
  { key: "last_ok_at", label: "Last ok" },
  { key: "detail", label: "Detail", cls: "cov-hide-sm", noSort: true },
];

export function CoverageTargetTable({ t, targets }) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [sort, setSort] = useState({ key: "status", dir: 1 });
  const rows = useMemo(() => sortFilterTargets(targets, { query, status, sort }), [targets, query, status, sort]);
  const present = useMemo(() => [...new Set(targets.map((r) => r.status))].sort(), [targets]);
  const inputStyle = { padding: "8px 12px", borderRadius: 8, border: `1px solid ${t.bd}`, background: t.inp, color: t.tx, fontSize: 14, fontFamily: "inherit" };
  const toggle = (key) => setSort((s) => (s.key === key ? { key, dir: -s.dir } : { key, dir: key === "count" || key === "last_ok_at" ? -1 : 1 }));
  return (
    <CoverageCard t={t} title={`Targets (${rows.length}/${targets.length})`} testId="cov-table"
      hint="Latest known result per employer. Rows not seen in the latest sweep are marked.">
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 12 }}>
        <label style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 12, color: t.txM }}>
          Filter
          <input data-testid="cov-filter" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="company, ATS, detail…" style={inputStyle} />
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 12, color: t.txM }}>
          Status
          <select data-testid="cov-status-filter" value={status} onChange={(e) => setStatus(e.target.value)} style={inputStyle}>
            <option value="all">All statuses</option>
            <option value="problems">Problems only</option>
            {present.map((s) => <option key={s} value={s}>{STATUS_META[s]?.label || s}</option>)}
          </select>
        </label>
      </div>
      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 14, color: t.tx }}>
          <thead>
            <tr>
              {COLUMNS.map((c) => (
                <th key={c.key} scope="col" className={c.cls} aria-sort={sort.key === c.key ? (sort.dir === 1 ? "ascending" : "descending") : "none"}
                  style={{ textAlign: "left", padding: "8px 10px", borderBottom: `2px solid ${t.bd}`, fontSize: 12, color: t.txM, textTransform: "uppercase", letterSpacing: ".05em", whiteSpace: "nowrap" }}>
                  {c.noSort ? c.label : (
                    <button type="button" onClick={() => toggle(c.key)} data-testid={`cov-sort-${c.key}`}
                      style={{ all: "unset", cursor: "pointer", fontWeight: 700 }}>
                      {c.label}{sort.key === c.key ? (sort.dir === 1 ? " ▲" : " ▼") : ""}
                    </button>
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const stale = r.last_ok_at ? hoursSince(r.last_ok_at) > 72 : true;
              const link = safeHref(r.careers_url);
              return (
                <tr key={`${r.company}|${r.ats}`} data-testid="cov-row" style={{ borderBottom: `1px solid ${t.bd}` }}>
                  <td style={{ padding: "8px 10px", fontWeight: 600 }}>
                    {link ? <a href={link} target="_blank" rel="noopener noreferrer" style={{ color: t.tx }}>{r.company}</a> : r.company}
                    {!r.in_latest_run && <div style={{ fontSize: 11, color: t.txM, fontWeight: 400 }}>last seen {ageLabel(r.observed_at)}</div>}
                  </td>
                  <td className="cov-hide-sm" style={{ padding: "8px 10px", color: t.txS }}>{r.ats}</td>
                  <td style={{ padding: "8px 10px" }}><StatusChip t={t} status={r.status} /></td>
                  <td className="cov-hide-xs" style={{ padding: "8px 10px", color: t.txS }}>{r.http_status ?? "–"}</td>
                  <td style={{ padding: "8px 10px", fontVariantNumeric: "tabular-nums" }}>{r.count}</td>
                  <td style={{ padding: "8px 10px" }}><DeltaBadge t={t} delta={r.delta} previous={r.previous_count} /></td>
                  <td style={{ padding: "8px 10px", whiteSpace: "nowrap", color: stale && r.status !== "ok" ? t.er : t.txS, fontWeight: stale && r.status !== "ok" ? 700 : 400 }}
                    title={r.last_ok_at || "never collected"}>
                    {ageLabel(r.last_ok_at)}
                  </td>
                  <td className="cov-hide-sm" style={{ padding: "8px 10px", color: t.txS, fontSize: 13, maxWidth: 260, overflowWrap: "anywhere" }}>
                    {r.tenant_used ? <span>tenant {r.tenant_used}. </span> : null}{r.detail}
                  </td>
                </tr>
              );
            })}
            {rows.length === 0 && (
              <tr><td colSpan={COLUMNS.length} style={{ padding: 16, color: t.txM }}>No targets match the filter.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </CoverageCard>
  );
}
