/**
 * Shared constants and helpers used by JobCard, JobsTab, and the
 * relevance/filtering logic. Extracted from App.jsx as part of the
 * App.jsx split so the per-tab modules can import without dragging in
 * the whole App.jsx surface.
 *
 * Pure data + pure functions only. No React, no DOM, no fetch.
 */
import { fmtSal } from "./format.js";

/**
 * ATS metadata: per-platform display label and color. Used by
 * JobCard chips and the ATS-distribution chart in Analytics.
 */
export const ATS_META = {
  greenhouse:      {l:"Greenhouse",    c:"#3D8B6E"},
  lever:           {l:"Lever",         c:"#6B5B8D"},
  ashby:           {l:"Ashby",         c:"#C0776E"},
  smartrecruiters: {l:"SmartRecr.",    c:"#5B7B8D"},
  bamboohr:        {l:"BambooHR",      c:"#73B761"},
  workday:         {l:"Workday",       c:"#E86339"},
  unknown:         {l:"Other",         c:"#7A7A7A"},
};

/**
 * Role categories — keyword-based bucketing for filter chips + the
 * per-card `_cat` annotation. Keep IDs short (used as data keys).
 */
export const ROLE_CATS = [
  {id:"de",  label:"Data Engineer",   kw:["data engineer","etl engineer","data pipeline","data infrastructure","big data","analytics platform"]},
  {id:"ml",  label:"ML / AI",         kw:["ml engineer","machine learning","ai engineer","ai platform","mlops","llm","generative ai"]},
  {id:"ae",  label:"Analytics Eng",   kw:["analytics engineer","business intelligence","bi engineer","bi developer"]},
  {id:"ds",  label:"Data Scientist",  kw:["data scientist","research scientist","applied scientist"]},
  {id:"pe",  label:"Platform / Infra",kw:["platform engineer","infrastructure engineer","cloud engineer","devops","sre","site reliability"]},
  {id:"swe", label:"Software Eng",    kw:["software engineer","backend engineer","full stack","fullstack"]},
  {id:"da",  label:"Data Architect",  kw:["data architect","solutions architect"]},
];

/**
 * Click-event helper: stops propagation so a button click inside an
 * expandable card doesn't also toggle the card open/close state.
 */
export function stopProp(e) { e.stopPropagation(); }

/**
 * Shared stable empty-object/array references for JobCards with no
 * expanded rows / no company history. Sharing identity across cards
 * keeps React.memo's shallow === happy — otherwise every card render
 * would get a fresh ``{}`` and the memoization would never engage.
 */
export const EMPTY_OBJ = Object.freeze({});
export const EMPTY_ARR = Object.freeze([]);

/**
 * Default-resume job-fit chip color scale. The score is 60% skill match and
 * 40% TF-IDF similarity. Real TF-IDF similarity between a resume and a job
 * post is low (about 0.02 to 0.27), so the combined score rarely goes above
 * about 71 percent. The bands reflect that: 60 and above is strong, 40 to 59
 * is moderate, below 40 is weak. Returns plain hex strings derived from
 * `pct` + the active theme so React.memo doesn't have to track new object
 * identities each render.
 *
 * Also returns a `label` ("Strong"/"Moderate"/"Weak") and `icon`
 * ("High"/"Mid"/"Low") so the chip carries non-color signals: WCAG 1.4.1
 * (use of color) requires that meaning isn't conveyed by color alone.
 * Screen readers and color-blind users see the same information.
 */
export function jobFitTone(pct, t) {
  if (pct >= 60) return { fg: t.ok, bg: `${t.ok}18`, bd: `${t.ok}40`, label: "Strong",   icon: "High" };
  if (pct >= 40) return { fg: t.wm, bg: `${t.wm}18`, bd: `${t.wm}40`, label: "Moderate", icon: "Mid" };
  return            { fg: t.er, bg: `${t.er}18`, bd: `${t.er}40`, label: "Weak",     icon: "Low" };
}

/**
 * "skills matched 4 of 6": how many of the skills named in the job post the
 * resume covers. Empty when the post names no known skills, so the caller
 * can skip the text.
 */
export function skillsMatchedText(matched, total) {
  if (!total || total < 1) return "";
  return `skills matched ${matched || 0} of ${total}`;
}

/**
 * Application status colors + labels. Shared between JobCard's status
 * pills, the Tracker tab's status column, and the Pipeline tab kanban.
 * Status keys map to DB column values; do not change keys without a
 * matching backend migration.
 */
export const ST_COLOR = {saved:"#4A7C9F",applied:"#3D8B6E",interview:"#C4A77D",offer:"#2D5A4A",rejected:"#B85450"};
export const ST_LABEL = {saved:"Save",applied:"Applied",interview:"Interview",offer:"Offer",rejected:"Pass"};

/**
 * True when the user is already in a hiring process for the job: applied,
 * interview or offer. Cards for these jobs are dimmed and sorted down so
 * fresh roles stay in view. `saved` and `rejected` are not in process.
 */
export const IN_PROCESS_STATUSES = Object.freeze(["applied", "interview", "offer"]);
export const isInProcessStatus = (status) => IN_PROCESS_STATUSES.includes(status);

/**
 * Pill shown on a job card for its tracker status, or null when the card
 * shows none. Saved jobs show no pill; a passed job shows "Pass".
 */
export function statusPill(status) {
  if (isInProcessStatus(status) || status === "rejected") {
    return { label: ST_LABEL[status], color: ST_COLOR[status] };
  }
  return null;
}

/**
 * "Platinum" tier check — jobs scraped from Tier 0 dream companies are
 * pre-tagged on the backend. Highlighted in the JobCard meta row.
 */
export const isPlatinum = (job) => job?.tier === 'platinum';

/**
 * High-comp filter — used by the rare-roles tab to surface FAANG-level
 * compensation. Either platinum tier OR explicit salary band over 220K.
 */
export const isHighComp = (job) => (job?.salary_max >= 220000) || isPlatinum(job);

/**
 * Heuristic visa-sponsorship signal for a job that has no explicit
 * sponsorship flag. Looks for the obvious "we sponsor" phrases in the
 * description. Cheap; runs on every JobCard render — keep it short.
 */
export function likelySponsor(job){
  const text=((job.description||"")+" "+(job.company||"")).toLowerCase();
  if(/no sponsorship|not sponsor|unable to sponsor|citizen only/.test(text))return false;
  if(/visa sponsor|h1b|h-1b|sponsorship available/.test(text))return true;
  return["uber","meta","google","amazon","apple","microsoft","netflix","stripe","anthropic","openai","datadog","snowflake","databricks","two sigma","citadel","bloomberg","capital one","palantir","coinbase"].includes((job.company||"").toLowerCase());
}

// ─── Dream company ranking (41 entries, personal priority order) ─────────────
export const DREAM_COMPANY_RANK = Object.freeze({
  "anthropic": 1, "openai": 2, "stripe": 3, "databricks": 4, "snowflake": 5,
  "goldman sachs": 6, "walmart": 7, "apple": 8, "nvidia": 9, "google": 10,
  "microsoft": 11, "disney": 12, "citadel": 13, "citadel securities": 14,
  "aqr capital": 15, "hudson river trading": 16, "jane street": 17,
  "two sigma": 18, "jump trading": 19, "sig": 20, "imc trading": 21,
  "bridgewater associates": 22, "flow traders": 23, "tower research capital": 24,
  "millennium management": 25, "point72": 26, "optiver": 27,
  "virtu financial": 28, "pimco": 29, "netflix": 30, "meta": 31,
  "spotify": 32, "fidelity": 33, "uber": 34, "bloomberg": 35,
  "morgan stanley": 36, "blackrock": 37, "doordash": 38, "amazon": 39,
  "salesforce": 40, "jp morgan chase": 41,
});

export function getDreamRank(company) {
  return DREAM_COMPANY_RANK[(company || "").toLowerCase()] ?? null;
}

// ─── Score parts ─────────────────────────────────────────────────────────────
// The scorer reports what each rule added to a job (job.score_detail) and which
// rules are switched on (the feed's score_rubric). The dashboard only shows and
// re-weights those numbers; it holds no scoring rules of its own.

/** A stored score as the whole percent a card shows. */
export const scorePercent = (score) => Math.round((score || 0) * 100);

/**
 * Whole numbers that add up to `total`, each within one of its value (largest
 * remainder). A value of zero stays zero when any other value can take the
 * spare point.
 */
export function roundToTotal(values, total) {
  // Float noise such as 28.999999999999996 must not decide who is rounded up.
  const exact = values.map(v => Math.round(v * 1e6) / 1e6);
  const out = exact.map(Math.floor);
  let left = total - out.reduce((a, b) => a + b, 0);
  const step = Math.sign(left);
  let order = exact.map((_, i) => i).filter(i => exact[i] !== 0);
  if (!order.length) order = exact.map((_, i) => i);
  order.sort((a, b) => step * ((exact[b] - out[b]) - (exact[a] - out[a])));
  for (let k = 0; left !== 0 && order.length; k++, left -= step) out[order[k % order.length]] += step;
  return out;
}

/** How far the parts of a score may be from the score itself. */
const PARTS_TOLERANCE = 0.0005;

/** The words under a row: what the run matched for that rule. */
function rowReason(key, value, job) {
  const { why = {}, core_n: coreCount = 0 } = job.score_detail;
  const skills = job.matched_skills || [];
  switch (key) {
    case "core":        return skills.slice(0, coreCount).join(", ") || "none matched";
    case "secondary":   return skills.slice(coreCount).join(", ") || "none matched";
    case "title":       return why.title || "no title match";
    case "location":    return why.location || "no match";
    case "experience":  return why.experience || "no match";
    case "sponsorship":
      if (!value) return "not mentioned";
      return value > 0 ? "posting mentions it" : "posting rules it out";
    case "salary": {
      const posted = job.salary_max || job.salary_min;
      return posted ? `${fmtSal(posted)} posted` : "no salary posted";
    }
    case "platinum":    return value ? "platinum company" : "not platinum";
    default:            return "";
  }
}

/**
 * The rows of an open card's score breakdown: one per rule in the feed's
 * rubric, plus one for what the 0 to 1 limit changed. Their percents add up to
 * the number on the card. Null when the feed cannot support that: no rubric, no
 * detail for this job, or parts that do not belong to its score.
 */
export function scoreBreakdownRows(job, rubric) {
  const parts = job?.score_detail?.p;
  if (!parts || !Array.isArray(rubric) || !rubric.length) return null;
  const listed = new Set(rubric.map(rule => rule.key));
  if (Object.keys(parts).some(key => !listed.has(key))) return null;

  const cap = job.score_detail.cap || 0;
  const rows = rubric.map(({ key, label, max }) => ({ key, label, max, value: parts[key] || 0 }));
  if (cap) rows.push({ key: "cap", label: "Score limit", max: 0, value: cap });
  const sum = rows.reduce((total, row) => total + row.value, 0);
  if (Math.abs(sum - (job.relevance_score || 0)) > PARTS_TOLERANCE) return null;

  const percents = roundToTotal(rows.map(row => row.value * 100), scorePercent(job.relevance_score));
  return rows.map(({ key, label, max, value }, i) => ({
    key,
    label,
    pct: percents[i],
    maxPct: Math.round(max * 100),
    // Share of the rule's most points, for the mini bar.
    fill: max > 0 ? Math.min(1, Math.max(0, value / max)) : 0,
    reason: key === "cap" ? "score stays within 0 to 100" : rowReason(key, value, job),
  }));
}

/** Default "Tune results" slider values. */
export const DEFAULT_SCORE_WEIGHTS = Object.freeze({ skills: 53, role_fit: 25, logistics: 22, company_tier: 8 });

/** Raw slider values -> fractions summing to 1 (defaults when all are 0). */
export function normalizeWeights(raw) {
  const total = Object.values(raw).reduce((a, b) => a + b, 0);
  if (!total) return normalizeWeights(DEFAULT_SCORE_WEIGHTS);
  return Object.fromEntries(Object.entries(raw).map(([k, v]) => [k, v / total]));
}

/**
 * Re-weight a job's stored relevance score by the user's slider values.
 *
 * The feed's rubric puts each rule in a slider group, and the job's detail says
 * what the rule added. A group is scaled by (slider share) / (default share),
 * and only that change is applied on top of the stored score:
 *
 *   adjusted = base + sum(group points * (ratio - 1))
 *
 * At default weights every ratio is 1, so the result equals `base` and the
 * ranking is unchanged. A job without detail keeps its score. Never below 0.
 */
export function applyScoreWeights(j, base, weights, rubric) {
  if (!weights) return base;
  const w = normalizeWeights({
    skills: weights.skills ?? 0, role_fit: weights.role_fit ?? 0,
    logistics: weights.logistics ?? 0, company_tier: weights.company_tier ?? 0,
  });
  const d = normalizeWeights(DEFAULT_SCORE_WEIGHTS);
  const ratio = Object.fromEntries(Object.keys(d).map(group => [group, w[group] / d[group]]));
  if (Object.values(ratio).every(r => r === 1)) return base;
  const parts = j.score_detail?.p;
  if (!parts || !Array.isArray(rubric)) return base;
  const delta = rubric.reduce(
    (sum, { key, group }) => sum + (parts[key] || 0) * ((ratio[group] ?? 1) - 1), 0);
  return Math.max(0, base + delta);
}

/**
 * JobCard's inline style record. Frozen so React.memo never gets a new
 * identity from a recompute — every card shares the same prototype.
 */
export const JC_STYLES = Object.freeze({
  topRow: {padding:"16px 20px",display:"flex",justifyContent:"space-between",alignItems:"center",gap:12},
  titleRow: {display:"flex",alignItems:"center",gap:14,flex:1,minWidth:0},
  titleInner: {flex:1,minWidth:0},
  titleLine: {display:"flex",alignItems:"center",gap:8,marginBottom:5,flexWrap:"wrap"},
  metaRow: {display:"flex",gap:12,fontSize:14,flexWrap:"wrap",alignItems:"center"},
  scoreCluster: {display:"flex",alignItems:"center",gap:10,flexShrink:0},
  platinum: {
    background:'linear-gradient(135deg, #b8860b, #ffd700)',
    color:'#1a1a1a',fontSize:'10px',fontWeight:'700',padding:'2px 6px',
    borderRadius:'4px',marginLeft:'6px',letterSpacing:'0.5px',textTransform:'uppercase',
  },
  appliedBtn: {
    background:'rgba(59,130,246,0.15)', color:'#3b82f6',
    border:'1px solid rgba(59,130,246,0.3)', borderRadius:'4px',
    padding:'3px 8px', fontSize:'11px', cursor:'pointer', marginLeft:'6px',
  },
  skillsRow: {display:"flex",gap:6,flexWrap:"wrap",margin:"14px 0 10px"},
  actionsRow: {display:"flex",alignItems:"center",gap:10,flexWrap:"wrap",marginTop:10},
  statusBtnsRow: {display:"flex",gap:6,flexWrap:"wrap"},
  rkBar: {flex:1,height:8,borderRadius:5,overflow:"hidden"},
  vdGrid: {display:"flex",flexDirection:"column",gap:4},
});
