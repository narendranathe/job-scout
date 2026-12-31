import { useState, useMemo, useEffect, useCallback, useRef, memo } from "react";
// API helpers live in lib/api.js: apiUrl() builds every request URL and
// apiAvailable() is false only in static mode.
import { STATIC_URL, apiAvailable, apiUrl, apiTarget, authHeaders, failureText } from "./lib/api.js";
// Calls to the owner-only routes (tracker, resume versions): auth headers,
// encoded ids, and a result that says why a call failed.
import {
  listApplications, saveApplication, removeApplication, importApplications,
  listResumeVersions, saveResumeVersion, uploadResumeVersion,
  compareResumeVersions, removeResumeVersion, failureNotice,
} from "./lib/ownerApi.js";
import {
  mergeApplications, rowsToResend, chunkRows, parseBackup, restoredNotice, importedNotice,
} from "./lib/appsSync.js";
// Each job's status, from the owner's own tracker rows (never from the public feed).
import { jobStatuses } from "./lib/appStatus.js";
import { NoticeBanner } from "./components/NoticeBanner.jsx";
import { createFeedState, feedBadge } from "./lib/feed.js";
// The owner's private postings, asked for only with a saved token.
import { loadPrivateJobs, mergeJobs, NO_PRIVATE } from "./lib/privateJobs.js";
// Theme tokens (light + dark palettes) and font stacks live in lib/theme.js.
import { TH, FONT_DISPLAY, FONT_BODY } from "./lib/theme.js";
// Recency window measured from the data's own export time.
import { isWithinWindow } from "./lib/recency.js";
// "New since last visit": a visit is a stretch of activity with gaps under 30 minutes.
import { startVisit, touchVisit, isNewSince, countNew } from "./lib/visits.js";
// The priority list, its mode and the sliders, kept in this browser.
import {
  addCompany, copyServerPriority, defaultPriority, knownCompanies, priorityIndex, readPriority, writePriority,
} from "./lib/priority.js";
// Preferences kept between visits: theme, sort order, the tab in the URL hash
// and the switch that hides postings without sponsorship.
import {
  readTheme, saveTheme, readSort, saveSort, readTabFromLocation, writeTabHash, BASE_TABS, DEFAULT_TAB,
  readHideNoSponsorship, saveHideNoSponsorship,
} from "./lib/prefs.js";
// Display formatting helpers extracted to lib/format.js.
import { fmtSal } from "./lib/format.js";
// Small presentational components.
import { BrandLogo } from "./components/BrandLogo.jsx";
import { LogoImg, CO_DOMAINS, guessDomain } from "./components/LogoImg.jsx";
import { ScrapeProgressBar } from "./components/ScrapeProgressBar.jsx";
// First-run setup panel.
import { SetupPanel } from "./components/SetupPanel.jsx";
// Onboarding wizard. Full-page first-run flow that
// detects a fresh install via /api/profile + /api/vault/stats and
// blocks the dashboard until the user completes it (or skips into
// read-only preview mode).
import { OnboardingWizard } from "./tabs/OnboardingWizard.jsx";
import { detectOnboardingState, isSetupPath } from "./lib/wizard.js";
// Permanent banner shown when the user skipped PIN setup during the
// wizard. Self-decides whether to render based on profile.
import { MissingPinBanner } from "./components/MissingPinBanner.jsx";
// Login + preview mode + admin reset hook.
import { LoginScreen } from "./components/LoginScreen.jsx";
import { PreviewModeBanner } from "./components/PreviewModeBanner.jsx";
import { shouldShowLogin, deriveMode, setCsrf, logout } from "./lib/auth.js";
// Vault tab row (memoized).
import { VaultRow } from "./components/VaultRow.jsx";
// Shared job constants + helpers.
import {
  ATS_META,
  ROLE_CATS,
  EMPTY_OBJ,
  ST_COLOR,
  ST_LABEL,
  isInProcessStatus,
  JC_STYLES,
  isPlatinum,
  isHighComp,
  offersSponsorship,
  refusesSponsorship,
  applyScoreWeights,
} from "./lib/jobConstants.js";
// Pill + JobCard extracted.
import { Pill } from "./components/Pill.jsx";
import { JobCard } from "./components/JobCard.jsx";
// Small presentational components.
import { Chips } from "./components/Chips.jsx";
import { MRow, Chk } from "./components/MRow.jsx";
// Per-tab modules.
import { MonitorTab } from "./tabs/MonitorTab.jsx";
import { CoverageTab } from "./tabs/CoverageTab.jsx";
import { PipelineTab } from "./tabs/PipelineTab.jsx";
import { TrendsTab } from "./tabs/TrendsTab.jsx";
import { AnalyticsTab } from "./tabs/AnalyticsTab.jsx";
import { CompaniesTab } from "./tabs/CompaniesTab.jsx";
import { RareTab } from "./tabs/RareTab.jsx";
import { TrackerTab } from "./tabs/TrackerTab.jsx";
import { VaultTab } from "./tabs/VaultTab.jsx";
import { JobsTab } from "./tabs/JobsTab.jsx";
import { supabase, authEnabled } from './lib/supabase'
import LoginPage from './components/LoginPage'
import UserChip from './components/UserChip'
import { ProfileTab } from './tabs/ProfileTab'

// ATS_META imported from ./lib/jobConstants.js (top of file).

/* ═══ Dream-company set + company aliases ═══ */
const DREAM_COMPANIES_SET = new Set([
  "anthropic","openai","stripe","databricks","snowflake","goldman sachs","walmart",
  "apple","nvidia","google","microsoft","disney","citadel","aqr","hrt",
  "hudson river trading","netflix","meta","spotify","fidelity","uber","bloomberg",
  "grubhub","doordash","amazon","salesforce","jp morgan chase","two sigma",
]);
// Common abbreviations → full company name (lowercase)
const COMPANY_ALIASES = {
  "gs":"goldman sachs","goldman":"goldman sachs",
  "jpmc":"jp morgan chase","jpm":"jp morgan chase","chase":"jp morgan chase",
  "msft":"microsoft",
  "goog":"google","googl":"google",
  "fb":"meta","fbk":"meta",
  "amzn":"amazon",
  "aapl":"apple",
  "nvda":"nvidia","nv":"nvidia",
  "hrt":"hudson river trading",
  "tsla":"tesla",
  "ubs":"ubs",
  // Former names of companies that joined another one (backend/config/companies.py).
  "dbt labs":"fivetran",
  "dagster":"prefect",
};
// Target role keywords for boosting in sort
const TARGET_ROLE_KW = [
  "data engineer","ml engineer","ai engineer","analytics engineer",
  "analytical engineer","data platform","mlops engineer",
];
// Resume version presets for the tracker
const RESUME_VERSIONS = ["_DE","_data","_SWE","_SE","_AE","_AI","_ML","standard","custom"];

// BrandLogo, LogoImg/CO_DOMAINS/guessDomain, ScrapeProgressBar imported from ./components/*.


/* ═══ Role categories ═══ */
// ROLE_CATS imported from ./lib/jobConstants.js (top of file).
function catOf(title) {
  const t = (title||"").toLowerCase();
  for (const c of ROLE_CATS) if (c.kw.some(k => t.includes(k))) return c.id;
  return "other";
}

/* ═══ Location ═══ */
const US_STATES={"AL":"Alabama","AK":"Alaska","AZ":"Arizona","AR":"Arkansas","CA":"California","CO":"Colorado","CT":"Connecticut","DE":"Delaware","FL":"Florida","GA":"Georgia","HI":"Hawaii","ID":"Idaho","IL":"Illinois","IN":"Indiana","IA":"Iowa","KS":"Kansas","KY":"Kentucky","LA":"Louisiana","ME":"Maine","MD":"Maryland","MA":"Massachusetts","MI":"Michigan","MN":"Minnesota","MS":"Mississippi","MO":"Missouri","MT":"Montana","NE":"Nebraska","NV":"Nevada","NH":"New Hampshire","NJ":"New Jersey","NM":"New Mexico","NY":"New York","NC":"North Carolina","ND":"North Dakota","OH":"Ohio","OK":"Oklahoma","OR":"Oregon","PA":"Pennsylvania","RI":"Rhode Island","SC":"South Carolina","SD":"South Dakota","TN":"Tennessee","TX":"Texas","UT":"Utah","VT":"Vermont","VA":"Virginia","WA":"Washington","WV":"West Virginia","WI":"Wisconsin","WY":"Wyoming","DC":"District of Columbia"};
const ST_REV = Object.fromEntries(Object.entries(US_STATES).map(([k,v])=>[v.toLowerCase(),k]));
const HUBS={"San Francisco":"CA","San Jose":"CA","Palo Alto":"CA","Mountain View":"CA","Sunnyvale":"CA","Menlo Park":"CA","Cupertino":"CA","Santa Clara":"CA","Oakland":"CA","Redwood City":"CA","New York":"NY","Manhattan":"NY","Brooklyn":"NY","Seattle":"WA","Bellevue":"WA","Redmond":"WA","Austin":"TX","Dallas":"TX","Houston":"TX","Plano":"TX","Boston":"MA","Cambridge":"MA","Los Angeles":"CA","Santa Monica":"CA","Chicago":"IL","Denver":"CO","Boulder":"CO","Atlanta":"GA","Raleigh":"NC","Durham":"NC","Pittsburgh":"PA","Philadelphia":"PA","Portland":"OR","Salt Lake City":"UT","Miami":"FL","Washington":"DC","Arlington":"VA","McLean":"VA","San Diego":"CA","Irvine":"CA","Minneapolis":"MN","Detroit":"MI","Nashville":"TN"};
const REMOTE_WORDS=["remote","work from home","wfh","distributed","anywhere"];
const US_WORDS=["united states","usa","u.s.a.","u.s.","america"];
const PREFERRED_STATES=["TX","CA","NY","WA","CO","IL","GA","MA"];
const PREFERRED_CITIES=["Remote","Dallas","Austin","Plano","Houston","San Francisco","New York","Seattle"];

function normLoc(loc,isRemote){
  if(isRemote||(!loc&&isRemote))return{display:"Remote",city:"Remote",state:null,isRemote:true,isUS:true};
  if(!loc)return{display:"Unknown",city:null,state:null,isRemote:false,isUS:false};
  const raw=loc.trim(),low=raw.toLowerCase();
  if(REMOTE_WORDS.some(w=>low.includes(w)))return{display:"Remote",city:"Remote",state:null,isRemote:true,isUS:true};
  const isUS=US_WORDS.some(w=>low.includes(w))||/\b[A-Z]{2}\b/.test(raw);
  let state=null;
  const abbrM=raw.match(/\b([A-Z]{2})\b/);
  if(abbrM&&US_STATES[abbrM[1]])state=abbrM[1];
  if(!state)for(const[fn,ab]of Object.entries(ST_REV))if(low.includes(fn)){state=ab;break;}
  const parts=raw.split(",").map(s=>s.trim());
  let city=parts[0];
  if(HUBS[city]&&!state)state=HUBS[city];
  return{display:raw,city,state,isRemote:false,isUS:isUS||!!state};
}

function expOf(title){
  const t=(title||"").toLowerCase();
  if(/principal|distinguished|fellow/.test(t))return"Principal";
  if(/\bstaff\b/.test(t))return"Staff";
  if(/\blead\b|director|head of/.test(t))return"Lead";
  if(/senior|sr\b/.test(t))return"Senior";
  if(/junior|jr\b|associate|entry|intern/.test(t))return"Entry";
  return"Mid";
}

/* ═══ Dream-company helpers ═══ */
function isDreamCo(company) {
  return DREAM_COMPANIES_SET.has((company||"").toLowerCase());
}
function isTargetRoleFn(title) {
  const t = (title||"").toLowerCase();
  return TARGET_ROLE_KW.some(kw => t.includes(kw));
}
function isSeniorFn(title) {
  return /senior|sr\b|staff\b|lead\b|principal|distinguished/i.test(title||"");
}

// isPlatinum, isHighComp imported from ./lib/jobConstants.js (top).

/* ═══ Ranked search — alias-aware, with dream-company + role + seniority tiebreakers ═══
 *
 * Search quality tiers (primary sort):
 *   6 = exact title match
 *   5 = title starts with query
 *   4 = title contains query
 *   3 = company name or alias matches
 *   2 = matched skills
 *   1 = job description
 *
 * Within each tier the secondary ordering is:
 *   dream company first → target role first → senior+ first → relevance score
 *
 * Aliases: "GS" → Goldman Sachs, "Goldman" → Goldman Sachs,
 *          "JPMC"/"JPM"/"Chase" → JP Morgan Chase, "NVDA" → NVIDIA, etc.
 */
function searchRank(job, ql) {
  const title   = (job.title   || "").toLowerCase();
  const company = (job.company || "").toLowerCase();
  const skills  = (job.matched_skills || []).join(" ").toLowerCase();
  const desc    = (job.description || "").toLowerCase().slice(0, 600);
  // Expand alias: "GS" → "goldman sachs"
  const aliasExpanded = COMPANY_ALIASES[ql] || null;

  if (title === ql)                                                   return 6;
  if (title.startsWith(ql))                                          return 5;
  if (title.includes(ql))                                            return 4;
  if (company.includes(ql))                                          return 3;
  if (aliasExpanded && company.includes(aliasExpanded))              return 3; // alias hit
  if (skills.includes(ql))                                           return 2;
  if (desc.includes(ql))                                             return 1;
  return 0;
}

const NO_JOBS = [];

/* ═══ Data hook — dual source ═══ */
/* The API base comes from lib/api.js (saved setting, then VITE_API_URL, then
 * the page's own origin), so there is nothing to configure for the common
 * case of a backend served from the same origin.
 *
 * Two feeds can exist: the static snapshot and the live API answer. A small
 * live server can hold fewer jobs than the snapshot, so lib/feed.js picks:
 * the snapshot stays unless the live feed is newer AND not smaller. The
 * snapshot is fetched once (it only changes on a new deploy); each refresh
 * after that asks the live API again and picks again.
 */

function useJobData() {
  const [data,setData]             = useState(null);
  const [loading,setLoading]       = useState(true);
  const [error,setError]           = useState(null);
  const [source,setSource]         = useState(null);
  const [feedNote,setFeedNote]     = useState("");
  const [health,setHealth]         = useState(null);
  const [lastUpdated,setLastUpdated] = useState(null);
  const [privateFeed,setPrivateFeed] = useState(NO_PRIVATE);
  const privateRef = useRef(NO_PRIVATE);
  const m = useRef(true);
  // Holds the snapshot and the live answer and decides what to show (lib/feed.js).
  const feeds = useRef(null);
  if (feeds.current === null) feeds.current = createFeedState({ liveEnabled: apiAvailable() });

  const publish = useCallback(() => {
    if (!m.current) return;
    const r = feeds.current.resolve();
    if (r.status === "waiting") return;
    if (r.status === "error") { setError(r.error); setLoading(false); return; }
    setData(r.feed); setSource(r.source); setFeedNote(r.note);
    setLastUpdated(r.feed.exported_at || null);
    setLoading(false); setError(null);
  }, []);

  const loadStatic = useCallback(async () => {
    if (feeds.current.hasStatic()) return;
    try {
      const r = await fetch(STATIC_URL,{cache:"no-cache"});
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      // A host that answers unknown paths with its index page returns HTML here.
      const j = await r.json().catch(() => { throw new Error("not valid JSON"); });
      feeds.current.setStatic(j);
    } catch(e) { feeds.current.setStatic(null, e.message); }
  }, []);

  const loadLive = useCallback(async () => {
    if (!apiAvailable()) { feeds.current.setLive(null); return; }
    try {
      const r = await fetch(apiUrl("/api/data"),{cache:"no-cache",signal:AbortSignal.timeout(20000)});
      feeds.current.setLive(r.ok ? await r.json() : null);
    } catch(e) { console.log("API unavailable:",e.message); feeds.current.setLive(null); }
  }, []);

  const loadPrivate = useCallback(async () => {
    privateRef.current = await loadPrivateJobs(privateRef.current);
    if (m.current) setPrivateFeed(privateRef.current);
  }, []);

  const fetchData = useCallback(async () => {
    // Asked on the side, so a slow answer does not hold up the public feed.
    loadPrivate();
    // Show the snapshot as soon as it is in; live may upgrade it later.
    await Promise.all([loadStatic().then(publish), loadLive()]);
    publish();
  }, [loadStatic, loadLive, loadPrivate, publish]);

  const fetchHealth = useCallback(async () => {
    if (!apiAvailable()) return;
    try {
      const r = await fetch(apiUrl("/api/health"),{signal:AbortSignal.timeout(5000)});
      if (r.ok && m.current) setHealth(await r.json());
    } catch { if (m.current) setHealth(null); }
  }, []);

  useEffect(() => {
    m.current = true;
    fetchData(); fetchHealth();
    // With no API to ask there is nothing new to find; skip polling.
    const d = setInterval(() => { if (apiAvailable()) fetchData(); }, 2*60*1000);
    const h = setInterval(fetchHealth, 30*1000);
    return () => { m.current=false; clearInterval(d); clearInterval(h); };
  }, [fetchData, fetchHealth]);

  return { data, loading, error, source, feedNote, health, lastUpdated, privateFeed, loadPrivate, refetch: fetchData };
}

/* ═══ Application tracker — localStorage + optional API sync ═══ */
const LS_KEY = "jobscout_apps";
// ST_COLOR + ST_LABEL imported from ./lib/jobConstants.js (top).

/**
 * Send rows to the import route, one batch at a time, and stop at the first
 * failure. Returns { ok: true, written } where ``written`` is what the server
 * inserted or updated, or { ok: false, result } with the failed call.
 */
async function sendRowsToServer(rows, timeoutMs) {
  let written = 0;
  for (const batch of chunkRows(rows)) {
    const r = await importApplications(batch, {signal: AbortSignal.timeout(timeoutMs)});
    if (!r.ok) return {ok: false, result: r};
    const d = r.data;
    written += typeof d?.inserted === "number" ? d.inserted + (d.updated || 0) : batch.length;
  }
  return {ok: true, written};
}

/**
 * The tracker row for ``job`` at ``status``. ``ex`` is the row the browser
 * already holds for it, if any. content_hash lets a republished posting be
 * recognised later; the server works out its own and ignores this one.
 */
function trackerRow(job, status, ex, now) {
  return {
    external_id: job.external_id,
    content_hash: job.content_hash || ex?.content_hash || "",
    title: job.title, company: job.company, url: job.url || "",
    status, relevance_score: job.relevance_score || 0,
    salary_min: job.salary_min || 0, salary_max: job.salary_max || 0,
    location: job.location || "", notes: ex?.notes || "",
    resume_version: ex?.resume_version || "",
    saved_at: ex?.saved_at || now,
    applied_at: status === "applied" ? (ex?.applied_at || now) : (ex?.applied_at || null),
    updated_at: now,
  };
}

// ``notify(text, tone)`` shows a short message; tone is "error" (default) or "ok".
function useApplications(notify, ready = true) {
  const [apps, setApps] = useState(() => {
    try { return JSON.parse(localStorage.getItem(LS_KEY) || "{}"); } catch { return {}; }
  });
  // The latest rows for callbacks that run after an await.
  const appsRef = useRef(apps);
  appsRef.current = apps;
  // The tracker is sent back to the server at most once per page load.
  const resentRef = useRef(false);

  useEffect(() => {
    try { localStorage.setItem(LS_KEY, JSON.stringify(apps)); } catch {}
  }, [apps]);

  // Sync from the API once the caller can be known (signed in, or sign-in is
  // off). Quiet on failure: the first screen explains a missing sign-in.
  // The newer updated_at wins for each job. After a successful list, the local
  // rows the server lacks (it may have been reset) or holds older go back
  // through the import route. A failed list never triggers a send.
  useEffect(() => {
    if (!apiAvailable() || !ready) return;
    listApplications({signal: AbortSignal.timeout(5000)})
      .then(async r => {
        const list = r.ok ? r.data?.applications : null;
        if (!Array.isArray(list)) return;
        const local = appsRef.current;
        setApps(prev => mergeApplications(prev, list));
        if (resentRef.current) return;
        resentRef.current = true;
        const missing = rowsToResend(local, list);
        if (!missing.length) return;
        const sent = await sendRowsToServer(missing, 5000);
        if (!sent.ok) {
          notify?.(failureNotice("restore your saved jobs to the server", sent.result));
        } else if (sent.written > 0) {
          notify?.(restoredNotice(sent.written), "ok");
        }
      });
  }, [ready, notify]);

  const saveApp = useCallback((job, status = "saved") => {
    setApps(prev => {
      const entry = trackerRow(job, status, prev[job.external_id], new Date().toISOString());
      if (apiAvailable()) {
        saveApplication(entry).then(r => {
          if (!r.ok) notify?.(failureNotice("save the job", r));
        });
      }
      return {...prev, [job.external_id]: entry};
    });
  }, [notify]);

  // A status the server has already accepted: keep it in the browser too, so
  // the card shows it at once and it survives a server reset. ``at`` is when
  // the request was sent, so the server's own row stays the newer one.
  const keepApp = useCallback((job, status, at) => {
    setApps(prev => ({
      ...prev,
      [job.external_id]: trackerRow(job, status, prev[job.external_id], at),
    }));
  }, []);

  const removeApp = useCallback((extId) => {
    setApps(prev => { const n = {...prev}; delete n[extId]; return n; });
    if (apiAvailable()) {
      removeApplication(extId).then(r => {
        if (!r.ok) notify?.(failureNotice("delete the job", r));
      });
    }
  }, [notify]);

  const updateField = useCallback((extId, field, value) => {
    setApps(prev => {
      if (!prev[extId]) return prev;
      const u = {...prev[extId], [field]: value, updated_at: new Date().toISOString()};
      if (apiAvailable()) {
        saveApplication(u).then(r => {
          if (!r.ok) notify?.(failureNotice("save your change", r));
        });
      }
      return {...prev, [extId]: u};
    });
  }, [notify]);

  // Every saved job, local plus whatever the server holds right now. If the
  // server cannot be reached the local rows alone are returned.
  const getBackupRows = useCallback(async () => {
    let merged = appsRef.current;
    if (apiAvailable()) {
      const r = await listApplications({signal: AbortSignal.timeout(5000)});
      const list = r.ok ? r.data?.applications : null;
      if (Array.isArray(list)) merged = mergeApplications(merged, list);
    }
    return Object.values(merged);
  }, []);

  // Load a backup file's text. A bad file changes nothing. A good one is merged
  // into the browser copy (newer wins) and, when the API is there, sent to the
  // import route, which applies the same rule. The notice counts the rows now
  // taken from the file and the rest as skipped.
  const importBackup = useCallback(async (text) => {
    const parsed = parseBackup(text);
    if (parsed.error) {
      notify?.(`Could not import the backup. ${parsed.error} Nothing was changed.`);
      return;
    }
    const {rows, rejected} = parsed;
    // The rows of the file that are new or newer than what the browser holds,
    // which are the ones the merge takes.
    const taken = rowsToResend(rows, appsRef.current).length;
    setApps(prev => mergeApplications(prev, rows));
    let message = importedNotice(taken, rejected + (rows.length - taken));
    let tone = "ok";
    if (apiAvailable() && rows.length > 0) {
      const sent = await sendRowsToServer(rows, 15000);
      if (!sent.ok) {
        message += ` ${failureNotice("send them to the server", sent.result)} They are saved in this browser.`;
        tone = "error";
      }
    }
    notify?.(message, tone);
  }, [notify]);

  return {apps, saveApp, keepApp, removeApp, updateField, getBackupRows, importBackup};
}

/* ═══ Helpers ═══ */
// fmtSal imported from ./lib/format.js (top of file).
// Pill imported from ./components/Pill.jsx (top).

/* ═══ Chips filter component ═══ */
// Chips, MRow, Chk imported from ./components/*.

// JC_STYLES + JobCard extracted to ./lib/jobConstants.js + ./components/JobCard.jsx.


// VaultRow extracted to ./components/VaultRow.jsx.


/* ═══════════════════════════════════════════════════════════════════
   MAIN DASHBOARD
   ═══════════════════════════════════════════════════════════════════ */
function getCompanyMultiplier(companyName, priorityCompanies, mode) {
  if (mode !== 'score_boost') return 1.0
  const idx = priorityIndex(companyName, priorityCompanies)
  if (idx === -1) return 1.0
  return ([1.5, 1.4, 1.3, 1.2, 1.1, 1.05][idx] ?? 1.05)
}

function getPriorityGroup(companyName, priorityCompanies, mode) {
  if (mode !== 'hard_sort') return 999
  const idx = priorityIndex(companyName, priorityCompanies)
  return idx === -1 ? 999 : idx
}

export default function App() {
  // Saved theme first, else the system setting. Only a click on the toggle saves it.
  const [mode,setMode] = useState(readTheme);
  const toggleMode = () => {
    const next = mode === "light" ? "dark" : "light";
    setMode(next);
    saveTheme(next);
  };
  const [user, setUser] = useState(null)
  const [authLoading, setAuthLoading] = useState(authEnabled)

  useEffect(() => {
    // Sign-in is optional: without Supabase settings there is nothing to wait for.
    if (!authEnabled) return
    supabase.auth.getSession()
      .then(({ data }) => {
        setUser(data?.session?.user ?? null)
        setAuthLoading(false)
      })
      .catch(() => setAuthLoading(false))
    const { data: { subscription } } = supabase.auth.onAuthStateChange((_e, session) => {
      setUser(session?.user ?? null)
    })
    return () => subscription.unsubscribe()
  }, [])

  const t = TH[mode];
  const {data,loading,error,source,feedNote,health,lastUpdated,privateFeed,loadPrivate,refetch} = useJobData();
  // A sign-in that arrives after the first load asks for the private list again.
  useEffect(() => { if (user) loadPrivate(); }, [user, loadPrivate]);
  // The open tab lives in the URL hash (#tracker). An unknown hash is ignored.
  const [tab,setTab] = useState(() => readTabFromLocation() || DEFAULT_TAB);
  const shownTabRef = useRef(tab);
  useEffect(() => {
    if (shownTabRef.current === tab) return;
    shownTabRef.current = tab;
    writeTabHash(tab);
  }, [tab]);
  const [xJ,setXJ] = useState(null);
  const [savedPriority] = useState(() => readPriority() || defaultPriority())
  const [priorityCompanies, setPriorityCompanies] = useState(savedPriority.companies)
  const [priorityMode, setPriorityMode] = useState(savedPriority.mode)
  const [scoreWeights, setScoreWeights] = useState(savedPriority.weights)
  const [companiesRoster, setCompaniesRoster] = useState([])
  // Server settings panel: closed by default, opened from the header
  // settings button.
  const [setupOpen, setSetupOpen] = useState(false);

  // ── Onboarding wizard gate ─────────────────────
  // First-run detection runs once on mount when the API is available.
  // Possible states:
  //   "loading"        — probe in flight
  //   "first-run"      — show wizard (blocking)
  //   "force"          — ?force=1 / /setup path → show wizard
  //   "login-required" — /api/profile returned 401/403; we can't tell
  //                      first-run vs onboarded until the user logs in.
  //                      Render a login affordance (LoginScreen,
  //                      or the SetupPanel fallback below) and re-probe
  //                      via redetectOnboarding() once auth succeeds.
  //   "onboarded" / "unknown" — render dashboard normally
  // The wizard's onComplete callback flips this to "onboarded" without
  // re-probing, so a successful completion doesn't bounce the user.
  const [onboardingState, setOnboardingState] = useState(
    apiAvailable() ? "loading" : "unknown"
  );
  // Re-runnable detection — LoginScreen calls this from
  // its onSuccess handler so the dashboard transitions straight into
  // the wizard (or skips it) without a full page reload.
  const redetectOnboarding = useCallback(() => {
    if (!apiAvailable()) {
      setOnboardingState("unknown");
      return;
    }
    setOnboardingState("loading");
    detectOnboardingState().then((s) => setOnboardingState(s));
  }, []);
  useEffect(() => {
    if (!apiAvailable()) {
      setOnboardingState("unknown");
      return;
    }
    let cancelled = false;
    detectOnboardingState().then((s) => {
      if (!cancelled) setOnboardingState(s);
    });
    return () => {
      cancelled = true;
    };
  }, []);
  const wizardActive =
    onboardingState === "first-run" || onboardingState === "force";
  // PIN/Bearer-protected deployment with no valid credentials yet. The
  // wizard MUST stay hidden here — we genuinely don't know whether the
  // user is first-run or already onboarded. LoginScreen covers the
  // PIN case; this banner is the fallback when no PIN exists.
  const loginRequired = onboardingState === "login-required";

  // Best-match vault integration on job cards
  const [bestMatchByJob, setBestMatchByJob] = useState({});
  const [versionDetails, setVersionDetails] = useState({});
  const [expandedVersionRow, setExpandedVersionRow] = useState({});
  // Per-version-key PDF download state: { [versionKey]: {loading, error} }
  const [pdfDownloadState, setPdfDownloadState] = useState({});

  // ── Default-resume → per-card job-fit chip (Issue #39 part A) ────
  // `defaultResumeVersion` is the user's chosen "main" resume, fetched
  // from /api/profile on mount. When null, no chip is rendered and we
  // never fire job-fit calls. `jobFitByJob` caches per-card results
  // {loading, error, pct, versionKey} so the parent batch effect can
  // tell which jobs still need a fetch for the current default.
  // `jobFitInflightRef` caps concurrency at MAX_JOB_FIT_CONCURRENCY.
  // `jobFitPendingRef` tracks "we're about to fetch this id" so two
  // pump() ticks can't queue the same id before fetchJobFit() bumps
  // the inflight counter.
  const [defaultResumeVersion, setDefaultResumeVersion] = useState(null);
  const [defaultUpdating, setDefaultUpdating] = useState(false);
  const [defaultMsg, setDefaultMsg] = useState(null);
  // Full /api/profile response — keep around so MissingPinBanner can
  // self-decide whether to render (has_pin + skip_pin_acknowledged).
  // Also used for read-only preview enforcement.
  const [profile, setProfile] = useState(null);
  // Empty-state hint banner above the Jobs list when no default
  // resume is configured. Persisted dismissal in localStorage so users
  // who've already seen the hint don't get pestered every reload.
  const [defaultHintDismissed, setDefaultHintDismissed] = useState(() => {
    try { return localStorage.getItem("jobscout_default_hint_dismissed") === "1"; }
    catch { return false; }
  });
  const dismissDefaultHint = useCallback(() => {
    setDefaultHintDismissed(true);
    try { localStorage.setItem("jobscout_default_hint_dismissed", "1"); } catch {}
  }, []);
  const [jobFitByJob, setJobFitByJob] = useState({});
  const jobFitInflightRef = useRef(0);
  const jobFitPendingRef = useRef(new Set());
  // Event-driven re-pump replaces the old setInterval(250ms). The
  // batch effect below installs its `pump` function into this ref so
  // fetchJobFit()'s finally block can immediately try to fill the
  // freshly-vacated slot. Mutating a ref doesn't trigger a re-render.
  const jobFitPumpRef = useRef(() => {});
  const [dreamRoleKeywords, setDreamRoleKeywords] = useState([])
  const [preferredLocations, setPreferredLocations] = useState([])
  const rolesTimer = useRef(null)
  const locationsTimer = useRef(null)

  // Fetch the profile once on mount so we know whether to render chips.
  // No retry/backoff — if /api/profile is offline, we just don't show
  // chips, which is the same as "no default configured".
  useEffect(() => {
    if (!apiAvailable()) return;
    if (authEnabled && !user) return;
    let cancelled = false;
    (async () => {
      try {
        const r = await fetch(apiUrl("/api/profile"), {
          headers: authHeaders(),
          signal: AbortSignal.timeout(8000),
        });
        if (!r.ok || cancelled) return;
        const d = await r.json();
        if (cancelled) return;
        setDefaultResumeVersion(d.default_resume_version || null);
        setProfile(d);
        const drk = d.dream_role_keywords
        if (drk) {
          setDreamRoleKeywords(Array.isArray(drk) ? drk : (typeof drk === 'string' ? (() => { try { return JSON.parse(drk) } catch { return [] } })() : []))
        }
        const pl = d.preferred_locations
        if (pl) {
          setPreferredLocations(Array.isArray(pl) ? pl : (typeof pl === 'string' ? (() => { try { return JSON.parse(pl) } catch { return [] } })() : []))
        }
      } catch (_e) { /* offline / 5xx — silently no chip */ }
    })();
    return () => { cancelled = true; };
  }, [user]);

  // Fetch companies roster for autocomplete suggestions
  useEffect(() => {
    if (!apiAvailable()) return
    fetch(apiUrl("/api/companies-roster"))
      .then(r => r.ok ? r.json() : null)
      .then(d => d?.companies && setCompaniesRoster(d.companies))
      .catch(() => {})
  }, [])

  // Wipe the job-fit cache when the user changes default resume — stale
  // percentages against the OLD resume would mislead. The parent batch
  // effect re-queues every visible card after this clears.
  useEffect(() => {
    setJobFitByJob({});
    jobFitPendingRef.current = new Set();
  }, [defaultResumeVersion]);

  // Companies with tracked jobs: those in the feed, plus the roster.
  const knownList = useMemo(() => knownCompanies(data?.jobs, companiesRoster), [data, companiesRoster])

  // Copy an older server list once, into a browser that has nothing saved.
  // A change made on this page wins over a slow answer from the server.
  const priorityChanged = useRef(false)
  useEffect(() => {
    if (priorityChanged.current) return
    const copy = copyServerPriority(profile)
    if (!copy) return
    setPriorityCompanies(copy.companies)
    setPriorityMode(copy.mode)
    setScoreWeights(copy.weights)
  }, [profile])

  const savePriority = (companies, mode, weights) => {
    priorityChanged.current = true
    writePriority({ companies, mode, weights })
  }
  const handleCompaniesChange = (next) => {
    setPriorityCompanies(next)
    savePriority(next, priorityMode, scoreWeights)
  }
  const handleModeChange = (next) => {
    setPriorityMode(next)
    savePriority(priorityCompanies, next, scoreWeights)
  }
  const handleWeightsChange = (next) => {
    setScoreWeights(next)
    savePriority(priorityCompanies, priorityMode, next)
  }
  // The one way to add, for the panel and the search box.
  const handleAddCompany = (name) => {
    const result = addCompany(priorityCompanies, name, knownList)
    if (result.added) handleCompaniesChange(result.companies)
    return result
  }

  const handleLogout = async () => {
    await logout().catch(() => {})
    await supabase?.auth.signOut().catch(() => {})
  }

  const handleRolesChange = (next) => {
    setDreamRoleKeywords(next)
    clearTimeout(rolesTimer.current)
    rolesTimer.current = setTimeout(async () => {
      if (!apiAvailable()) return
      await fetch(apiUrl("/api/profile"), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ dream_role_keywords: JSON.stringify(next) }),
      }).catch(() => {})
    }, 300)
  }

  const handleLocationsChange = (next) => {
    setPreferredLocations(next)
    clearTimeout(locationsTimer.current)
    locationsTimer.current = setTimeout(async () => {
      if (!apiAvailable()) return
      await fetch(apiUrl("/api/profile"), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ preferred_locations: JSON.stringify(next) }),
      }).catch(() => {})
    }, 300)
  }

  useEffect(() => {
    return () => {
      clearTimeout(rolesTimer.current)
      clearTimeout(locationsTimer.current)
    }
  }, [])

  const fetchBestMatch = useCallback(async (job) => {
    const key = job.external_id;
    if (!key) return;
    if (!apiAvailable()) {
      setBestMatchByJob(prev => ({...prev, [key]: {loading:false, error:"No API configured", data:null}}));
      return;
    }
    let already = false;
    setBestMatchByJob(prev => {
      if (prev[key]?.loading) { already = true; return prev; }
      return {...prev, [key]: {loading:true, error:null, data:prev[key]?.data || null}};
    });
    if (already) return;
    const jd = (job.description || job.title || "").trim().slice(0, 20000);
    if (!jd) {
      setBestMatchByJob(prev => ({...prev, [key]: {loading:false, error:"No job description", data:null}}));
      return;
    }
    try {
      const r = await fetch(apiUrl("/api/vault/best-match"), {
        method:"POST",
        headers:{"Content-Type":"application/json", ...authHeaders()},
        body: JSON.stringify({job_description: jd, top_n: 5}),
        signal: AbortSignal.timeout(15000),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      const rankings = Array.isArray(d.rankings) ? d.rankings : [];
      setBestMatchByJob(prev => ({...prev, [key]: {loading:false, error:null, data:{count:d.count||0, rankings}}}));
    } catch (e) {
      const msg = (e?.name === "TimeoutError" || /timed out/i.test(e?.message||""))
        ? "Match timed out — try again"
        : (e?.message === "HTTP 404" ? "Vault endpoint not found" : (e?.message||"Failed"));
      setBestMatchByJob(prev => ({...prev, [key]: {loading:false, error:msg, data:null}}));
    }
  }, []);

  // Tunables for the per-card job-fit fetcher. Grouped + named so reviewers
  // don't have to grep two unrelated literals (5 and 60) across this file.
  //  - MAX_JOB_FIT_CONCURRENCY: enough that the top of a freshly-mounted
  //    Jobs tab fills in within ~2-3 seconds, low enough that we don't
  //    trip Render's free-tier worker pool.
  //  - PAGE_SIZE / visibleCount: how many job cards are rendered at once.
  //    PAGE_SIZE is the initial value; visibleCount grows via Load More.
  //    The prefetch batch uses visibleCount so new cards get chips too.
  const MAX_JOB_FIT_CONCURRENCY = 5;
  const PAGE_SIZE = 60;
  const [visibleCount, setVisibleCount] = useState(PAGE_SIZE);

  // Fetches a single job-fit result. Designed to be invoked from the
  // batch effect — pre-checks cache + inflight set so the effect can
  // fire-and-forget. The inflight counter is decremented in `finally`
  // so a thrown error doesn't permanently park the slot.
  const fetchJobFit = useCallback(async (extId, jobDescription, versionKey) => {
    if (!apiAvailable() || !extId || !versionKey) {
      jobFitPendingRef.current.delete(extId);
      return;
    }
    const jd = (jobDescription || "").trim().slice(0, 20000);
    if (!jd) {
      setJobFitByJob(prev => ({...prev, [extId]: {loading:false, error:"No JD", pct:null, versionKey}}));
      jobFitPendingRef.current.delete(extId);
      return;
    }
    jobFitInflightRef.current += 1;
    setJobFitByJob(prev => {
      const cur = prev[extId];
      if (cur && cur.versionKey === versionKey && cur.pct != null) return prev;
      return {...prev, [extId]: {loading:true, error:null, pct:null, versionKey}};
    });
    try {
      const r = await fetch(apiUrl("/api/vault/job-fit"), {
        method: "POST",
        headers: {"Content-Type":"application/json", ...authHeaders()},
        body: JSON.stringify({version_key: versionKey, job_description: jd}),
        signal: AbortSignal.timeout(12000),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      // A reply without a numeric combined_score is a failure, not a 0% match.
      if (typeof d.combined_score !== "number") throw new Error("no score");
      const pct = Math.round(d.combined_score * 100);
      const matchedN = Array.isArray(d.matched_skills) ? d.matched_skills.length : 0;
      const missingN = Array.isArray(d.missing_skills) ? d.missing_skills.length : 0;
      setJobFitByJob(prev => ({...prev, [extId]: {
        loading:false, error:null, pct, versionKey,
        skillsMatched: matchedN, skillsTotal: matchedN + missingN,
      }}));
    } catch (e) {
      const msg = (e?.name === "TimeoutError") ? "timeout" : (e?.message || "failed");
      setJobFitByJob(prev => ({...prev, [extId]: {loading:false, error:msg, pct:null, versionKey}}));
    } finally {
      jobFitInflightRef.current = Math.max(0, jobFitInflightRef.current - 1);
      jobFitPendingRef.current.delete(extId);
      // Immediately try to refill the slot we just freed. The
      // batch effect installs the live pump function into this ref; if
      // we're not on the Jobs tab anymore (or the effect cleaned up),
      // the ref still points to a no-op so this is safe.
      jobFitPumpRef.current();
    }
  }, []);

  const fetchVersionDetails = useCallback(async (versionKey) => {
    if (!apiAvailable() || !versionKey) return;
    let skip = false;
    setVersionDetails(prev => {
      if (prev[versionKey]?.data || prev[versionKey]?.loading) { skip = true; return prev; }
      return {...prev, [versionKey]: {loading:true, error:null, data:null}};
    });
    if (skip) return;
    try {
      const r = await fetch(apiUrl(`/api/vault/version/${encodeURIComponent(versionKey)}`), {
        headers: { ...authHeaders() },
        signal: AbortSignal.timeout(10000),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      setVersionDetails(prev => ({...prev, [versionKey]: {loading:false, error:null, data:d}}));
    } catch (e) {
      setVersionDetails(prev => ({...prev, [versionKey]: {loading:false, error:e.message||"Failed", data:null}}));
    }
  }, []);

  // One-click PDF download for a vault resume version. Uses fetch+blob
  // instead of `<a href>` because the vault endpoints require a Bearer
  // header (set when API_SECRET is configured) — anchor downloads can't
  // send custom headers. A query-token fallback would leak the secret
  // into server logs / browser history, so we deliberately avoid that.
  // The blob URL is revoked after the click to release the memory.
  const downloadResumePdf = useCallback(async (versionKey, fallbackName) => {
    if (!apiAvailable() || !versionKey) return;
    let inFlight = false;
    setPdfDownloadState(prev => {
      if (prev[versionKey]?.loading) { inFlight = true; return prev; }
      return {...prev, [versionKey]: {loading:true, error:null}};
    });
    if (inFlight) return;
    let blobUrl = null;
    try {
      const r = await fetch(
        apiUrl(`/api/vault/version/${encodeURIComponent(versionKey)}/pdf`),
        { headers: { ...authHeaders() }, signal: AbortSignal.timeout(20000) },
      );
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const blob = await r.blob();
      // Prefer the server-supplied filename from Content-Disposition; fall
      // back to "<version_key>.pdf" so the download still works if the
      // header is stripped by a proxy.
      const cd = r.headers.get("Content-Disposition") || "";
      const m = /filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?/i.exec(cd);
      const filename = (m && m[1]) || fallbackName || `${versionKey}.pdf`;
      blobUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = blobUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setPdfDownloadState(prev => ({...prev, [versionKey]: {loading:false, error:null}}));
    } catch (e) {
      const msg = (e?.name === "TimeoutError" || /timed out/i.test(e?.message||""))
        ? "Download timed out — try again"
        : (e?.message === "HTTP 404" ? "Resume PDF not found"
          : (e?.message === "HTTP 401" ? "Auth required — set vault_token"
            : (e?.message || "Download failed")));
      setPdfDownloadState(prev => ({...prev, [versionKey]: {loading:false, error:msg}}));
    } finally {
      // Revoke after a tick so the click handler has a chance to fire.
      if (blobUrl) setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
    }
  }, []);

  // Stable callback passed into <JobCard/>. Toggling card N's "open" only
  // mutates the single `xJ` string, which we then compare per-card via
  // `open === (xJ === j.external_id)` so unaffected cards skip re-render.
  const toggleCardOpen = useCallback((extId) => {
    setXJ(prev => prev === extId ? null : extId);
  }, []);

  // Per-card "Find Best Resume → version row View ▾" toggle. Mutates only
  // the `[extId]:[versionKey]:bool` slice so other cards' expanded state
  // is untouched.
  const toggleVersionRow = useCallback((extId, versionKey) => {
    const rowKey = `${extId}:${versionKey}`;
    let wasOpen = false;
    setExpandedVersionRow(prev => {
      wasOpen = !!prev[rowKey];
      return {...prev, [rowKey]: !wasOpen};
    });
    if (!wasOpen) fetchVersionDetails(versionKey);
  }, [fetchVersionDetails]);

  // Filters
  const [q,sQ]             = useState("");
  const [selRoles,setSelRoles]     = useState([]);
  const [selExp,setSelExp]         = useState([]);
  const [selStates,setSelStates]   = useState([]);
  const [selCities,setSelCities]   = useState([]);
  const [selATS,setSelATS]         = useState([]);
  const [selSalary,setSelSalary]   = useState("All");
  const [selPosted,setSelPosted]   = useState("All");
  const [remoteOnly,setRemoteOnly]       = useState(false);
  const [h1bOnly,setH1bOnly]             = useState(false);
  const [platinumOnly,setPlatinumOnly]   = useState(false);
  const [highCompOnly,setHighCompOnly]   = useState(false);
  // "New since last visit": visitPrev is when the previous visit ended (null on
  // the first ever visit). The chip flag is not saved between visits.
  const [visitPrev,setVisitPrev]         = useState(null);
  const [newOnly,setNewOnly]             = useState(false);
  useEffect(() => {
    setVisitPrev(startVisit(Date.now()).prev);
    const touch = () => touchVisit(Date.now());
    // A tab left open in the background is not activity, so the timer skips it.
    const tick = () => { if (document.visibilityState !== "hidden") touch(); };
    const onVisibility = () => { if (document.visibilityState === "hidden") touch(); };
    const timer = setInterval(tick, 60 * 1000);
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", touch);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", touch);
    };
  }, []);
  const [showFilters,setShowFilters] = useState(false);
  const [so,sSo]           = useState(readSort);
  const changeSort = (value) => { sSo(value); saveSort(value); };
  const [cq,sCq]           = useState("");
  // "Hide no-sponsorship jobs": a lasting choice kept in this browser, so it is
  // not one of the filters and "Clear" leaves it alone.
  const [hideRefusals,setHideRefusals] = useState(readHideNoSponsorship);
  const changeHideRefusals = (on) => { setHideRefusals(on); saveHideNoSponsorship(on); };

  // Short visible message when a save or delete fails (see NoticeBanner).
  const [notice, setNotice] = useState("");
  const [noticeTone, setNoticeTone] = useState("error");
  const showNotice = useCallback((text, tone = "error") => { setNotice(text); setNoticeTone(tone); }, []);
  const closeNotice = useCallback(() => setNotice(""), []);
  // The owner-only routes can be called once we know who is calling: signed
  // in, or sign-in is off and the saved token / session cookie applies.
  const callerReady = !authEnabled || !!user;

  // Application tracker
  const {apps, saveApp, keepApp, removeApp, updateField, getBackupRows, importBackup} = useApplications(showNotice, callerReady);
  const [trackerFilter, setTrackerFilter]  = useState("All");
  const [editingNotes, setEditingNotes]    = useState(null);
  const [editingResume, setEditingResume]  = useState(null);

  // Resume Version Manager
  const [showResumeManager, setShowResumeManager] = useState(false);
  const [resumeVersions, setResumeVersions]       = useState([]);
  const [addingVersion, setAddingVersion]         = useState(false);
  const [rvForm, setRvForm]   = useState({version_key:"", display_name:"", resume_text:"", notes:""});
  const [rvResult, setRvResult] = useState(null);
  const [rvFile, setRvFile]     = useState(null);
  const [rvUploading, setRvUploading] = useState(false);
  const [compareA, setCompareA]   = useState("");
  const [compareB, setCompareB]   = useState("");
  const [compareResult, setCompareResult] = useState(null);

  // Pipeline kanban — API-backed application list
  const [applications, setApplications] = useState([]);
  const [appLoading, setAppLoading] = useState(false);

  // Resume Vault tab
  const [vaultStats, setVaultStats]         = useState(null);
  const [vaultFiles, setVaultFiles]         = useState([]);
  const [vaultLoading, setVaultLoading]     = useState(false);
  const [vaultError, setVaultError]         = useState("");
  const [vaultSearch, setVaultSearch]       = useState("");
  const [vaultSort, setVaultSort]           = useState("company");
  const [vaultExpanded, setVaultExpanded]   = useState(null);
  const [vaultDetails, setVaultDetails]     = useState({});
  const [vaultCmpA, setVaultCmpA]           = useState("");
  const [vaultCmpB, setVaultCmpB]           = useState("");
  const [vaultCmpResult, setVaultCmpResult] = useState(null);
  const [vaultCmpLoading, setVaultCmpLoading] = useState(false);
  const [vaultUpFile, setVaultUpFile]       = useState(null);
  const [vaultUpCompany, setVaultUpCompany] = useState("");
  const [vaultUpRole, setVaultUpRole]       = useState("");
  const [vaultUpStatus, setVaultUpStatus]   = useState(null);
  const [vaultUpLoading, setVaultUpLoading] = useState(false);
  const vaultFileInputRef = useRef(null);
  const filteredVaultFiles = useMemo(() => {
    const q = vaultSearch.toLowerCase();
    const arr = q
      ? vaultFiles.filter(f => [f.version_key, f.company, f.role, f.filename, f.display_name]
          .filter(Boolean).some(v => String(v).toLowerCase().includes(q)))
      : vaultFiles.slice();
    const k = vaultSort;
    arr.sort((a, b) => {
      if (k === "size_bytes") return (b.size_bytes || 0) - (a.size_bytes || 0);
      return String(a[k] || "").toLowerCase().localeCompare(String(b[k] || "").toLowerCase());
    });
    return arr;
  }, [vaultFiles, vaultSearch, vaultSort]);

  // Manual scrape trigger + live progress polling (#19, #20).
  // `scraping` reflects "we should keep polling the status endpoint at the
  // fast cadence" — set when the POST returns 202 or 409, or when the slow
  // passive poller notices a background scrape running. Cleared once
  // snapshot.is_running flips false. `scrapeProgress` is the latest snapshot
  // from /api/scrape/status.
  const [scraping,setScraping]         = useState(false);
  const [scrapeMsg,setScrapeMsg]       = useState(null);
  const [scrapeProgress,setScrapeProgress] = useState(null);

  // Show the progress bar when we're actively polling OR the snapshot says
  // a scrape is in flight (covers the background scrape thread case where
  // the user never clicked the button).
  const barVisible = !!(scrapeProgress && scrapeProgress.is_running);

  useEffect(() => {
    if (!scraping || !apiAvailable()) return;
    let cancelled = false;
    const tick = async () => {
      // Skip polling while the tab is in the background — saves ~40 req/min
      // per backgrounded tab on a free-tier Render instance.
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const r = await fetch(apiUrl("/api/scrape/status"),
                              { headers: {...authHeaders()}, signal: AbortSignal.timeout(5000) });
        if (!r.ok) return;
        const snap = await r.json();
        if (cancelled) return;
        // Guard against stale-response reordering: if a later poll arrives
        // before an earlier one, drop the older snapshot so the bar can't
        // jump backwards. Snapshots from the same run carry monotonic
        // started_at; companies_done is also monotonic within a run.
        setScrapeProgress(prev => {
          if (!prev) return snap;
          if (prev.started_at && snap.started_at && snap.started_at < prev.started_at) {
            return prev;  // older run, ignore
          }
          if (prev.started_at === snap.started_at &&
              (snap.companies_done ?? 0) < (prev.companies_done ?? 0)) {
            return prev;  // out-of-order poll within same run
          }
          return snap;
        });
        if (snap && snap.is_running === false) {
          setScraping(false);
          const s = snap.final_stats || {};
          const totals = `companies=${s.companies ?? snap.companies_done ?? "?"} · `
                       + `found=${s.found ?? snap.found ?? 0} · `
                       + `new=${s.new ?? snap.new ?? 0}`;
          setScrapeMsg(`Scrape complete — ${totals}`);
        }
      } catch (_e) { /* transient — keep polling */ }
    };
    tick();
    const id = setInterval(tick, 1500);
    return () => { cancelled = true; clearInterval(id); };
  }, [scraping]);

  // Passive low-rate poll for background-scrape progress (#20). When the
  // Monitor tab is mounted but we haven't manually triggered a scrape, ping
  // the status endpoint every 10s. If it reports is_running=true, flip into
  // the fast-poll branch above so the bar appears for the background thread
  // too. Auto-pauses when the tab is hidden.
  useEffect(() => {
    if (!apiAvailable() || scraping || tab !== "monitor") return;
    let cancelled = false;
    const passive = async () => {
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const r = await fetch(apiUrl("/api/scrape/status"),
                              { headers: {...authHeaders()}, signal: AbortSignal.timeout(5000) });
        if (!r.ok || cancelled) return;
        const snap = await r.json();
        if (cancelled) return;
        if (snap && snap.is_running) {
          setScrapeProgress(snap);
          setScraping(true);  // hand off to the fast poller
        }
      } catch (_e) { /* network hiccup, retry next tick */ }
    };
    passive();
    const id = setInterval(passive, 10000);
    return () => { cancelled = true; clearInterval(id); };
  }, [scraping, tab]);

  // Auto-clear the result toast 3s after a scrape finishes.
  useEffect(() => {
    if (!scrapeMsg || scraping) return;
    if (!scrapeMsg.startsWith("Scrape complete")) return;
    const id = setTimeout(() => setScrapeMsg(null), 3000);
    return () => clearTimeout(id);
  }, [scrapeMsg, scraping]);

  const triggerScrape = async () => {
    if (!apiAvailable()) {
      setScrapeMsg("The API is not available in static mode.");
      return;
    }
    setScrapeMsg(null);
    try {
      const resp = await fetch(apiUrl("/api/scrape"), {
        method:"POST", headers:{"Content-Type":"application/json", ...authHeaders()},
        signal: AbortSignal.timeout(12000),
      });
      // 202 (new run) and 409 (already running) both transition us into the
      // polling state — the snapshot endpoint is the single source of truth.
      if (resp.status === 202 || resp.status === 409) {
        const d = await resp.json().catch(() => ({}));
        if (d && d.snapshot) setScrapeProgress(d.snapshot);
        setScraping(true);
        if (resp.status === 202) setScrapeMsg("Scrape started — live progress below.");
        return;
      }
      const d = await resp.json().catch(() => ({}));
      setScrapeMsg(`Error: ${failureText(resp.status, d.error)}`);
    } catch(e) {
      setScrapeMsg(`Could not reach the API at ${apiTarget()}: ${e.message}`);
    }
  };

  // Doctor health-check
  const [doctorLoading,setDoctorLoading] = useState(false);
  const [doctorResult,setDoctorResult]   = useState(null);
  const [doctorErr,setDoctorErr]         = useState(null);

  const runDoctor = async () => {
    if (!apiAvailable()) {
      setDoctorErr("The API is not available in static mode.");
      return;
    }
    setDoctorLoading(true); setDoctorErr(null); setDoctorResult(null);
    try {
      const resp = await fetch(apiUrl("/api/admin/doctor"), {
        headers: {...authHeaders()},
        signal: AbortSignal.timeout(15000),
      });
      const d = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setDoctorErr(failureText(resp.status, d.error));
      } else {
        setDoctorResult(d);
      }
    } catch(e) {
      setDoctorErr(`Could not reach the API at ${apiTarget()}: ${e.message}`);
    } finally {
      setDoctorLoading(false);
    }
  };

  // Purge stale jobs (#23) — destructive, scrape-gated.
  const [purgeDays,setPurgeDays]       = useState(4);
  const [purgeLoading,setPurgeLoading] = useState(false);
  const [purgeMsg,setPurgeMsg]         = useState(null);
  const [purgeIsErr,setPurgeIsErr]     = useState(false);

  const runPurgeStale = async () => {
    if (!apiAvailable()) {
      setPurgeIsErr(true);
      setPurgeMsg("The API is not available in static mode.");
      return;
    }
    const days = Number(purgeDays);
    if (!Number.isFinite(days) || days < 1) {
      setPurgeIsErr(true);
      setPurgeMsg("Days inactive must be a positive integer (≥ 1).");
      return;
    }
    const ok = window.confirm(
      `Permanently delete jobs inactive for ${days} day${days===1?"":"s"}? This cannot be undone.`
    );
    if (!ok) return;
    setPurgeLoading(true); setPurgeMsg(null); setPurgeIsErr(false);
    try {
      const resp = await fetch(apiUrl("/api/admin/purge-stale"), {
        method: "POST",
        headers: {"Content-Type": "application/json", ...authHeaders()},
        body: JSON.stringify({hours: days * 24}),
        signal: AbortSignal.timeout(30000),
      });
      const d = await resp.json().catch(() => ({}));
      if (resp.status === 409) {
        setPurgeIsErr(true);
        setPurgeMsg("Cannot purge while scrape is running. Retry in a few minutes.");
      } else if (!resp.ok) {
        setPurgeIsErr(true);
        setPurgeMsg(failureText(resp.status, d.error));
      } else {
        setPurgeIsErr(false);
        setPurgeMsg(`Purged ${d.purged} jobs (threshold: ${d.hours_threshold}h).`);
      }
    } catch(e) {
      setPurgeIsErr(true);
      setPurgeMsg(`Could not reach the API at ${apiTarget()}: ${e.message}`);
    } finally {
      setPurgeLoading(false);
    }
  };

  // Clear DB cache (VACUUM) — destructive, scrape-gated.
  const [vacuumLoading,setVacuumLoading] = useState(false);
  const [vacuumMsg,setVacuumMsg]         = useState(null);
  const [vacuumIsErr,setVacuumIsErr]     = useState(false);

  const runClearCache = async () => {
    if (!apiAvailable()) {
      setVacuumIsErr(true);
      setVacuumMsg("The API is not available in static mode.");
      return;
    }
    const ok = window.confirm(
      "Run VACUUM on the database? This reclaims unused space and may take a few seconds."
    );
    if (!ok) return;
    setVacuumLoading(true); setVacuumMsg(null); setVacuumIsErr(false);
    try {
      const resp = await fetch(apiUrl("/api/admin/clear-cache"), {
        method: "POST",
        headers: {"Content-Type": "application/json", ...authHeaders()},
        signal: AbortSignal.timeout(60000),
      });
      const d = await resp.json().catch(() => ({}));
      if (resp.status === 409) {
        setVacuumIsErr(true);
        setVacuumMsg("Cannot clear cache while scrape is running. Retry in a few minutes.");
      } else if (!resp.ok) {
        setVacuumIsErr(true);
        setVacuumMsg(failureText(resp.status, d.error));
      } else {
        const mb = (d.bytes_reclaimed / 1024 / 1024).toFixed(2);
        setVacuumIsErr(false);
        setVacuumMsg(`Reclaimed ${mb} MB (${d.db_size_before} → ${d.db_size_after} bytes).`);
      }
    } catch(e) {
      setVacuumIsErr(true);
      setVacuumMsg(`Could not reach the API at ${apiTarget()}: ${e.message}`);
    } finally {
      setVacuumLoading(false);
    }
  };

  // Re-extract skills across all resume_versions rows (#24)
  const [reextractLoading,setReextractLoading] = useState(false);
  const [reextractMsg,setReextractMsg]         = useState(null);

  const runReextract = async () => {
    if (!apiAvailable()) {
      setReextractMsg({type:"err", text:"The API is not available in static mode."});
      return;
    }
    setReextractLoading(true); setReextractMsg(null);
    try {
      const resp = await fetch(apiUrl("/api/admin/reextract-skills"), {
        method: "POST",
        headers: {...authHeaders()},
        signal: AbortSignal.timeout(60000),
      });
      const d = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setReextractMsg({type:"err", text:failureText(resp.status, d.error)});
      } else {
        setReextractMsg({type:"ok",
          text:`Updated ${d.updated}/${d.total} resume versions (${d.errors} errors)`});
      }
    } catch(e) {
      setReextractMsg({type:"err", text:`Could not reach the API at ${apiTarget()}: ${e.message}`});
    } finally {
      setReextractLoading(false);
    }
  };

  // Vault re-index from disk (#24)
  const [reindexLoading,setReindexLoading] = useState(false);
  const [reindexMsg,setReindexMsg]         = useState(null);

  const runReindex = async () => {
    if (!apiAvailable()) {
      setReindexMsg({type:"err", text:"The API is not available in static mode."});
      return;
    }
    setReindexLoading(true); setReindexMsg(null);
    try {
      const resp = await fetch(apiUrl("/api/admin/vault-reindex"), {
        method: "POST",
        headers: {...authHeaders()},
        signal: AbortSignal.timeout(60000),
      });
      const d = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setReindexMsg({type:"err", text:failureText(resp.status, d.error)});
      } else {
        setReindexMsg({type:"ok",
          text:`Indexed ${d.indexed} files in ${d.duration_ms}ms`});
      }
    } catch(e) {
      setReindexMsg({type:"err", text:`Could not reach the API at ${apiTarget()}: ${e.message}`});
    } finally {
      setReindexLoading(false);
    }
  };

  // Reset onboarding — clears onboarded_at +
  // skip_pin_acknowledged so the wizard re-fires on next page load.
  // Preserves roles, dream_companies, vault, and PIN.
  const [resetOnboardingLoading, setResetOnboardingLoading] = useState(false);
  const [resetOnboardingMsg, setResetOnboardingMsg] = useState(null);
  const runResetOnboarding = async () => {
    if (!apiAvailable()) {
      setResetOnboardingMsg({type: "err", text: "The API is not available in static mode."});
      return;
    }
    if (!window.confirm("This will return you to the setup wizard. Continue?")) return;
    setResetOnboardingLoading(true);
    setResetOnboardingMsg(null);
    try {
      const resp = await fetch(apiUrl("/api/admin/reset-onboarding"), {
        method: "POST",
        headers: {...authHeaders()},
        credentials: "include",
        signal: AbortSignal.timeout(10000),
      });
      if (!resp.ok) {
        const d = await resp.json().catch(() => ({}));
        setResetOnboardingMsg({type:"err", text: failureText(resp.status, d.error)});
      } else {
        setResetOnboardingMsg({type:"ok", text:"Onboarding reset — reload to see the wizard."});
      }
    } catch (e) {
      setResetOnboardingMsg({type:"err", text:`Could not reach the API at ${apiTarget()}: ${e.message}`});
    } finally {
      setResetOnboardingLoading(false);
    }
  };

  // ``notify`` is true for the Refresh button: a failure the person asked for
  // gets a message. The automatic load on start stays quiet.
  const loadApplications = useCallback(async (notify) => {
    setAppLoading(true);
    try {
      if (!apiAvailable()) return;
      const r = await listApplications({signal: AbortSignal.timeout(8000)});
      if (r.ok) {
        const data = r.data;
        setApplications(Array.isArray(data) ? data : (data?.applications || []));
      } else {
        console.warn('Could not fetch applications:', r.message);
        if (notify) showNotice(failureNotice("load your applications", r));
      }
    } finally {
      setAppLoading(false);
    }
  }, [showNotice]);

  useEffect(() => {
    if (callerReady) loadApplications(false);
  }, [loadApplications, callerReady]);
  const fetchApplications = useCallback(() => loadApplications(true), [loadApplications]);

  // Stable "Applied" callback for <JobCard/>. POSTs to the pipeline API
  // and merges the response into the applications list. Takes the job at
  // call time so memoized JobCards don't capture stale closures.
  const markApplied = useCallback(async (job) => {
    if (!apiAvailable()) return;
    const entry = {
      external_id: job.external_id,
      title: job.title,
      company: job.company,
      url: job.url || '',
      status: 'applied',
      relevance_score: job.relevance_score || 0,
      salary_min: job.salary_min || 0,
      salary_max: job.salary_max || 0,
      location: job.location || '',
    };
    const sentAt = new Date().toISOString();
    const r = await saveApplication(entry);
    if (!r.ok) {
      console.warn('Mark applied failed:', r.message);
      showNotice(failureNotice("mark the job as applied", r));
      return;
    }
    // The server answers with {status, external_id} only, so show the row we
    // sent instead of that short reply.
    const now = new Date().toISOString();
    setApplications(prev => {
      const filtered = prev.filter(a => a.external_id !== job.external_id);
      return [...filtered, {...entry, applied_at: now, updated_at: now}];
    });
    keepApp(job, "applied", sentAt);
  }, [showNotice, keepApp]);

  const fetchResumeVersions = useCallback(async () => {
    if (!apiAvailable()) return;
    const r = await listResumeVersions({signal: AbortSignal.timeout(5000)});
    if (r.ok) setResumeVersions(r.data);
    else showNotice(failureNotice("load your resume versions", r));
  }, [showNotice]);

  const submitResumeVersion = async () => {
    if (!apiAvailable() || !rvForm.version_key.trim()) return;
    setRvUploading(true);
    try {
      let r;
      if (rvFile) {
        // PDF upload path — use FormData
        const fd = new FormData();
        fd.append("file", rvFile);
        fd.append("version_key", rvForm.version_key);
        fd.append("display_name", rvForm.display_name || rvForm.version_key);
        fd.append("notes", rvForm.notes);
        r = await uploadResumeVersion(fd);
      } else {
        // Text paste path — use JSON
        r = await saveResumeVersion(rvForm);
      }
      if (r.ok) {
        const d = r.data;
        const preview = d.skills.slice(0,5).join(", ") + (d.skills.length > 5 ? "…" : "");
        setRvResult({ok:true, msg:`Saved! ${d.skills_extracted} skills found: ${preview}`});
        setRvForm({version_key:"", display_name:"", resume_text:"", notes:""});
        setRvFile(null);
        setAddingVersion(false);
        fetchResumeVersions();
      } else {
        // 401 and 403 read "Sign-in with the owner account is needed."; other
        // failures keep the server's own text, as before.
        const owner = r.status === 401 || r.status === 403;
        setRvResult({ok:false, msg: owner ? r.message : `Error: ${r.data?.error || r.message}`});
      }
    } catch(e) { setRvResult({ok:false, msg:`Error: ${e.message}`}); }
    finally { setRvUploading(false); }
  };

  const compareVersions = async () => {
    if (!apiAvailable() || !compareA || !compareB || compareA === compareB) return;
    const r = await compareResumeVersions(compareA, compareB);
    if (r.ok) setCompareResult(r.data);
    else showNotice(failureNotice("compare the resume versions", r));
  };

  const deleteResumeVersion = async (vk) => {
    if (!apiAvailable()) return;
    const r = await removeResumeVersion(vk);
    if (!r.ok) {
      showNotice(failureNotice("delete the resume version", r));
      return;
    }
    fetchResumeVersions();
  };

  const fetchVault = useCallback(async () => {
    if (!apiAvailable()) return;
    setVaultLoading(true);
    setVaultError("");
    try {
      const [sr, lr] = await Promise.all([
        fetch(apiUrl("/api/vault/stats"), {headers: {...authHeaders()}, signal: AbortSignal.timeout(8000)}),
        fetch(apiUrl("/api/vault/list"),  {headers: {...authHeaders()}, signal: AbortSignal.timeout(8000)}),
      ]);
      if (sr.ok) setVaultStats(await sr.json());
      else setVaultStats(null);
      if (lr.ok) {
        const j = await lr.json();
        setVaultFiles(j.files || []);
      } else {
        setVaultFiles([]);
      }
      if (!sr.ok || !lr.ok) {
        setVaultError(`Vault load failed: stats HTTP ${sr.status}, list HTTP ${lr.status}`);
      }
    } catch (e) {
      setVaultError(e.message || "Failed to load vault");
    } finally {
      setVaultLoading(false);
    }
  }, []);

  useEffect(() => {
    if (tab === "vault" && apiAvailable() && !vaultStats && !vaultLoading) fetchVault();
  }, [tab, fetchVault, vaultStats, vaultLoading]);

  // useCallback-wrapped so <VaultRow/> memoization isn't busted by a new
  // function identity on every parent render. Uses the functional
  // setVaultDetails form for the "already loaded?" short-circuit so we
  // don't need vaultDetails in the deps array.
  const fetchVaultVersionDetails = useCallback(async (vk) => {
    if (!apiAvailable()) return;
    let skip = false;
    setVaultDetails(prev => {
      if (prev[vk]) { skip = true; return prev; }
      return {...prev, [vk]: {__loading:true}};
    });
    if (skip) return;
    try {
      const r = await fetch(apiUrl(`/api/vault/version/${encodeURIComponent(vk)}`), {headers: {...authHeaders()}, signal: AbortSignal.timeout(8000)});
      if (r.ok) {
        const d = await r.json();
        setVaultDetails(prev => ({...prev, [vk]: d}));
      } else {
        let msg = `HTTP ${r.status}`;
        try { const j = await r.json(); if (j?.error) msg = j.error; } catch {}
        setVaultDetails(prev => ({...prev, [vk]: {error: msg}}));
      }
    } catch (e) {
      setVaultDetails(prev => ({...prev, [vk]: {error: e.message || "Failed to load details"}}));
    }
  }, []);

  const deleteVaultVersion = useCallback(async (vk) => {
    if (!apiAvailable()) return;
    if (!window.confirm(`Delete vault version "${vk}"? This removes the DB record AND the PDF file from the server.`)) return;
    try {
      const r = await fetch(apiUrl(`/api/vault/version/${encodeURIComponent(vk)}`), {method:"DELETE", headers: {...authHeaders()}, signal: AbortSignal.timeout(8000)});
      if (!r.ok) {
        let msg = `HTTP ${r.status}`;
        try { const j = await r.json(); if (j?.error) msg = j.error; } catch {}
        setVaultError(`Delete failed: ${msg}`);
        return;
      }
      setVaultDetails(prev => { const n = {...prev}; delete n[vk]; return n; });
      fetchVault();
    } catch (e) {
      setVaultError(`Delete failed: ${e.message || "network error"}`);
    }
  }, [fetchVault]);

  // Stable toggle for <VaultRow/>: opens the row, closes any other, fires
  // details fetch on first open. Passing this single callback (instead of
  // a fresh arrow per row) is what lets React.memo skip re-rendering rows
  // unrelated to the click.
  const toggleVaultRow = useCallback((versionKey, isOpen) => {
    if (isOpen) {
      setVaultExpanded(null);
    } else {
      setVaultExpanded(versionKey);
      fetchVaultVersionDetails(versionKey);
    }
  }, [fetchVaultVersionDetails]);

  // Set a vault version as the user's default resume (Issue #39 part A).
  // Round-trips through POST /api/profile so the backend validates the
  // key exists; on success we mirror the new value into local state to
  // flip the badge instantly. Pass empty string to clear the default.
  const setAsDefaultResume = useCallback(async (versionKey) => {
    if (!apiAvailable()) return;
    setDefaultUpdating(true);
    setDefaultMsg(null);
    try {
      const r = await fetch(apiUrl("/api/profile"), {
        method: "POST",
        headers: {"Content-Type": "application/json", ...authHeaders()},
        body: JSON.stringify({default_resume_version: versionKey || ""}),
        signal: AbortSignal.timeout(8000),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        setDefaultMsg({ok:false, text: d.error || `HTTP ${r.status}`});
        return;
      }
      setDefaultResumeVersion(versionKey || null);
      setDefaultMsg({ok:true, text: versionKey
        ? `Default resume set to ${versionKey}`
        : "Default resume cleared"});
    } catch (e) {
      setDefaultMsg({ok:false, text: e.message || "Network error"});
    } finally {
      setDefaultUpdating(false);
    }
  }, []);

  // Auto-clear the toast 4s after a successful set so it doesn't hang
  // around as visual noise.
  useEffect(() => {
    if (!defaultMsg || !defaultMsg.ok) return;
    const id = setTimeout(() => setDefaultMsg(null), 4000);
    return () => clearTimeout(id);
  }, [defaultMsg]);

  const compareVaultVersions = async () => {
    if (!apiAvailable() || !vaultCmpA || !vaultCmpB || vaultCmpA === vaultCmpB) return;
    setVaultCmpLoading(true);
    setVaultCmpResult(null);
    try {
      const r = await fetch(apiUrl("/api/vault/compare"), {
        method:"POST", headers:{"Content-Type":"application/json", ...authHeaders()},
        body: JSON.stringify({version_a: vaultCmpA, version_b: vaultCmpB}),
      });
      const d = await r.json();
      setVaultCmpResult(d);
    } catch (e) {
      setVaultCmpResult({error: e.message || "Compare failed"});
    } finally {
      setVaultCmpLoading(false);
    }
  };

  const uploadVaultPdf = async () => {
    if (!apiAvailable() || !vaultUpFile || !vaultUpCompany.trim()) {
      setVaultUpStatus({ok:false, msg:"PDF file and company name required"});
      return;
    }
    // Mirrors MAX_PDF_BYTES in backend/storage/resume_vault.py:337 and
    // backend/routes/vault_routes.py:69. Frontend was artificially rejecting
    // 5–10 MB PDFs that the server would have accepted.
    const MAX_UPLOAD_BYTES = 10_000_000;
    if (vaultUpFile.size > MAX_UPLOAD_BYTES) {
      setVaultUpStatus({ok:false, msg:`Error: File too large (${(vaultUpFile.size/1024/1024).toFixed(1)} MB) — max 10 MB`});
      return;
    }
    setVaultUpLoading(true);
    setVaultUpStatus(null);
    try {
      const b64 = await new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onload = () => {
          const res = fr.result || "";
          const idx = String(res).indexOf("base64,");
          resolve(idx >= 0 ? String(res).slice(idx + 7) : "");
        };
        fr.onerror = () => reject(new Error("Failed to read file"));
        fr.readAsDataURL(vaultUpFile);
      });
      const r = await fetch(apiUrl("/api/vault/upload"), {
        method:"POST", headers:{"Content-Type":"application/json", ...authHeaders()},
        body: JSON.stringify({
          pdf_base64: b64,
          company: vaultUpCompany.trim(),
          role: vaultUpRole.trim() || undefined,
          filename: vaultUpFile.name,
        }),
      });
      const d = await r.json();
      if (r.ok) {
        setVaultUpStatus({ok:true, msg:`Uploaded as ${d.version_key} (${d.skill_count||0} skills)`});
        setVaultUpFile(null);
        setVaultUpCompany("");
        setVaultUpRole("");
        if (vaultFileInputRef.current) vaultFileInputRef.current.value = "";
        setVaultDetails(prev => { const n = {...prev}; delete n[d.version_key]; return n; });
        setVaultCmpResult(null);
        fetchVault();
      } else {
        setVaultUpStatus({ok:false, msg:`Error: ${d.error || "Upload failed"}`});
      }
    } catch (e) {
      setVaultUpStatus({ok:false, msg:`Error: ${e.message}`});
    } finally {
      setVaultUpLoading(false);
    }
  };

  // The public feed, plus the private postings when a token is saved.
  const allJobs = useMemo(() => mergeJobs(data?.jobs || NO_JOBS, privateFeed.jobs), [data, privateFeed]);
  const exportedAt = data?.exported_at;
  // The scoring rules that are switched on, as the feed lists them.
  const scoreRubric = data?.score_rubric;
  // Private postings are scored by the server, with its own rules.
  const privateRubric = privateFeed.rubric;
  const stats   = data?.stats  || {};
  const dist    = data?.distributions || {};

  // Enrich jobs with derived fields. `_age_days` is computed from
  // effective_date (posted_at || first_seen_at, from the backend) and used by
  // the date filter AND the display-time relevance decay. Null when neither
  // field is set — those jobs are treated as age-unknown and slip through the
  // 30-day cap so we don't accidentally hide fresh ATS posts that lack dates.
  const enriched = useMemo(() => allJobs.map(j => {
    const eff = j.effective_date || j.posted_at || j.first_seen_at || "";
    let ageDays = null;
    if (eff) {
      const t = new Date(eff).getTime();
      if (!Number.isNaN(t)) {
        ageDays = Math.max(0, (Date.now() - t) / 864e5);
      }
    }
    // Display-only relevance: linear decay past day 14, floor at 0.5×.
    // Original relevance_score is preserved for tracker/applications usage.
    // The Tune results sliders re-weight the stored score (no-op at defaults).
    const base = applyScoreWeights(j, j.relevance_score || 0, scoreWeights, j.private ? privateRubric : scoreRubric);
    const decay = ageDays == null ? 1 : Math.max(0.5, 1 - Math.max(0, ageDays - 14) / 60);
    const _display_score = base * decay;
    const multiplier = getCompanyMultiplier(j.company, priorityCompanies, priorityMode);
    return {
      ...j,
      _loc: normLoc(j.location, j.is_remote),
      _cat: catOf(j.title),
      _exp: expOf(j.title),
      _age_days: ageDays,
      _display_score,
      _boosted_score: _display_score * multiplier,
      _priority_group: getPriorityGroup(j.company, priorityCompanies, priorityMode),
    };
  }), [allJobs, priorityCompanies, priorityMode, scoreWeights, scoreRubric, privateRubric]);

  // Status per job, for the card's pill and dimming and for the sort below.
  const statusByJob = useMemo(() => jobStatuses(allJobs, apps), [allJobs, apps]);

  // Build company → applications map for "already applied here" intelligence
  const companyApps = useMemo(() => {
    const m = {};
    Object.values(apps).forEach(a => {
      const key = (a.company || "").toLowerCase();
      if (!m[key]) m[key] = [];
      m[key].push(a);
    });
    return m;
  }, [apps]);

  // Pre-filter the company-history list so the JobCard call site doesn't
  // do an inline `.filter()` per render (fresh array → React.memo would
  // see a new prop identity on every parent render even when nothing
  // about that company actually changed). One memo keyed on the already-
  // memoized companyApps gives every card a stable === reference.
  const coHistoryByCompany = useMemo(() => {
    const m = {};
    for (const k in companyApps) {
      m[k] = companyApps[k].filter(a => a.status !== "saved");
    }
    return m;
  }, [companyApps]);

  // Group expanded "View ▾" rows by job external_id so each <JobCard/>
  // can receive only its own slice. Without this every card would see
  // the full map and React.memo's shallow `===` would break whenever any
  // other card toggled a sub-row. Cards with zero expanded rows share the
  // single EMPTY_OBJ identity to stay referentially stable across renders.
  const expandedByJob = useMemo(() => {
    const m = {};
    for (const k of Object.keys(expandedVersionRow)) {
      if (!expandedVersionRow[k]) continue;
      const i = k.indexOf(":");
      if (i < 0) continue;
      const extId = k.slice(0, i);
      const vk = k.slice(i + 1);
      if (!m[extId]) m[extId] = {};
      m[extId][vk] = true;
    }
    return m;
  }, [expandedVersionRow]);

  // Per-card slice of versionDetails. Without this every JobCard would
  // receive the full versionDetails map; any setVersionDetails(prev =>
  // ({...prev, [vk]: ...})) call from ANY card would produce a new map
  // identity and React.memo's shallow `vdMap !== nextVdMap` would force
  // every card to re-render. Build a slice keyed on each card's
  // expandedByJob entries — cards with no expanded rows share the frozen
  // EMPTY_OBJ identity so === stays stable.
  const vdMapByJob = useMemo(() => {
    const m = {};
    for (const extId in expandedByJob) {
      const rows = expandedByJob[extId];
      const slice = {};
      for (const vk in rows) {
        if (versionDetails[vk] !== undefined) slice[vk] = versionDetails[vk];
      }
      m[extId] = slice;
    }
    return m;
  }, [expandedByJob, versionDetails]);

  // Per-job slice of pdfDownloadState. Same memoization rationale as
  // vdMapByJob: each JobCard only sees download state for version_keys
  // in its own rankings, so a download triggered on card A never
  // invalidates card B's React.memo shallow check. Cards with no
  // download activity share the EMPTY_OBJ identity.
  const pdfStateByJob = useMemo(() => {
    const m = {};
    for (const extId in bestMatchByJob) {
      const rankings = bestMatchByJob[extId]?.data?.rankings;
      if (!Array.isArray(rankings) || rankings.length === 0) continue;
      const slice = {};
      for (const rk of rankings) {
        const vk = rk?.version_key;
        if (vk && pdfDownloadState[vk] !== undefined) slice[vk] = pdfDownloadState[vk];
      }
      if (Object.keys(slice).length > 0) m[extId] = slice;
    }
    return m;
  }, [bestMatchByJob, pdfDownloadState]);

  // Build filter option lists
  const opts = useMemo(() => {
    const rc={},sc={},cc={},ac={},ec={};
    enriched.forEach(j => {
      rc[j._cat]=(rc[j._cat]||0)+1;
      if (j._loc.state) sc[j._loc.state]=(sc[j._loc.state]||0)+1;
      const ck=j._loc.isRemote?"Remote":(j._loc.city&&j._loc.city!=="Unknown"?j._loc.city:null);
      if (ck) cc[ck]=(cc[ck]||0)+1;
      ac[j.ats||"unknown"]=(ac[j.ats||"unknown"]||0)+1;
      ec[j._exp]=(ec[j._exp]||0)+1;
    });
    return {
      roles:  ROLE_CATS.map(r=>({id:r.id,label:r.label,count:rc[r.id]||0})).filter(r=>r.count>0).concat(rc["other"]?[{id:"other",label:"Other",count:rc["other"]}]:[]),
      states: Object.entries(sc).sort((a,b)=>b[1]-a[1]).map(([k,v])=>({id:k,label:`${US_STATES[k]||k} (${k})`,count:v})),
      cities: Object.entries(cc).sort((a,b)=>b[1]-a[1]).slice(0,30).map(([k,v])=>({id:k,label:k,count:v})),
      ats:    Object.entries(ac).sort((a,b)=>b[1]-a[1]).map(([k,v])=>({id:k,label:(ATS_META[k]||ATS_META.unknown).l,count:v})),
      exp:    ["Entry","Mid","Senior","Staff","Lead","Principal"].filter(e=>ec[e]).map(e=>({id:e,label:e,count:ec[e]})),
    };
  }, [enriched]);

  // The postings the Jobs and Rare lists may show.
  const listable = useMemo(
    () => (hideRefusals ? enriched.filter(x => !refusesSponsorship(x)) : enriched),
    [enriched, hideRefusals]
  );

  // New since the last visit, counted over every job the list can show. The
  // other filters do not change this number; the 30 day cap below does, so the
  // chip never promises a job the list would hide anyway.
  const newCount = useMemo(
    () => countNew(listable.filter(x => isWithinWindow(x, exportedAt, 30) || isPlatinum(x)), visitPrev),
    [listable, exportedAt, visitPrev]
  );
  // With nothing new the chip is hidden, so the filter must not stay on.
  const newOn = newOnly && newCount > 0;

  // What decides which jobs the list shows. A tracker change is left out: it
  // re-sorts the list but must not fold the extra "Load More" cards away.
  const viewInputs = [enriched,exportedAt,selRoles,selExp,selStates,selCities,selATS,remoteOnly,h1bOnly,platinumOnly,highCompOnly,newOn,visitPrev,selSalary,selPosted,q,so,hideRefusals];

  // Apply filters + ranked search
  const matching = useMemo(() => {
    let j = [...enriched];
    if (selRoles.length) j = j.filter(x=>selRoles.includes(x._cat));
    if (selExp.length)   j = j.filter(x=>selExp.includes(x._exp));
    if (selStates.length) j=j.filter(x=>selStates.includes(x._loc.state)||(selStates.includes("Remote")&&x._loc.isRemote));
    if (selCities.length) j=j.filter(x=>selCities.includes(x._loc.city)||(selCities.includes("Remote")&&x._loc.isRemote));
    if (selATS.length)   j = j.filter(x=>selATS.includes(x.ats));
    if (remoteOnly)      j = j.filter(x=>x._loc.isRemote||x.is_remote);
    if (h1bOnly)         j = j.filter(offersSponsorship);
    if (platinumOnly)    j = j.filter(x=>isPlatinum(x));
    if (highCompOnly)    j = j.filter(x=>isHighComp(x));
    if (newOn)           j = j.filter(x=>isNewSince(x, visitPrev));
    if (selSalary!=="All") {
      const mins={"$100K+":1e5,"$130K+":13e4,"$160K+":16e4,"$200K+":2e5,"$250K+":25e4};
      j = j.filter(x=>(x.salary_max||0)>=(mins[selSalary]||0));
    }
    if (selPosted!=="All") {
      const d={"24h":1,"3d":3,"7d":7,"14d":14,"30d":30}[selPosted]||9999;
      // Age uses effective_date (posted_at || first_seen_at). Jobs with no
      // date signal at all (_age_days === null) are excluded from explicit
      // recency filters — we can't honestly claim they're under 7 days old.
      j = j.filter(x => x._age_days != null && x._age_days < d);
    }
    // Hard recency cap: hide jobs older than 30 days unless they're platinum
    // tier (dream companies — keep them visible even if stale). Jobs with no
    // effective_date pass through (we don't know they're old). The window is
    // measured from when the data was exported, so a saved snapshot still
    // shows its own contents.
    j = j.filter(x => isWithinWindow(x, exportedAt, 30) || isPlatinum(x));

    if (q.trim()) {
      const ql = q.trim().toLowerCase();
      // Filter to only matching jobs (including alias hits)
      j = j.filter(x => searchRank(x, ql) > 0);
      // Multi-level sort:
      // 1. Search quality tier (6→1)
      // 2. Dream company first within same tier
      // 3. Target role (data/ml/ai engineer) first
      // 4. Senior+ first
      // 5. Relevance score as tiebreak
      j.sort((a,b) => {
        const aR = searchRank(a,ql), bR = searchRank(b,ql);
        if (bR !== aR) return bR - aR;
        const aDream = isDreamCo(a.company)?1:0, bDream = isDreamCo(b.company)?1:0;
        if (bDream !== aDream) return bDream - aDream;
        const aTarget = isTargetRoleFn(a.title)?1:0, bTarget = isTargetRoleFn(b.title)?1:0;
        if (bTarget !== aTarget) return bTarget - aTarget;
        const aSr = isSeniorFn(a.title)?1:0, bSr = isSeniorFn(b.title)?1:0;
        if (bSr !== aSr) return bSr - aSr;
        if (a._priority_group !== b._priority_group) return a._priority_group - b._priority_group;
        return (b._boosted_score||0)-(a._boosted_score||0);
      });
    } else {
      // Default browse: salary/date as selected, or relevance with dream-company boost
      j.sort((a,b) => {
        // No hard "platinum first" rule: the platinum tier list changes with the
        // market, so Platinum jobs rank by score. They already carry the +8%
        // boost from the backend, and the Company Tier slider scales it.
        if (so==="salary") return (b.salary_max||0)-(a.salary_max||0);
        if (so==="date")   return new Date(b.effective_date||b.posted_at||0)-new Date(a.effective_date||a.posted_at||0);
        // Relevance sort: dream company gets +0.06 invisible boost so they surface first
        // among jobs with nearly identical scores. Uses the decayed display score
        // so stale jobs sink even when nominally scored identically to fresh ones.
        const aScore = (a._display_score||0) + (isDreamCo(a.company)?0.06:0)
                                               + (isTargetRoleFn(a.title)?0.03:0)
                                               + (isSeniorFn(a.title)?0.01:0);
        const bScore = (b._display_score||0) + (isDreamCo(b.company)?0.06:0)
                                               + (isTargetRoleFn(b.title)?0.03:0)
                                               + (isSeniorFn(b.title)?0.01:0);
        // Within a 0.05-wide score band, applied jobs drop to the bottom so
        // the user's eye lands on fresh roles first without losing context.
        const aBand = Math.floor(aScore * 20);
        const bBand = Math.floor(bScore * 20);
        if (aBand !== bBand) return bBand - aBand;
        const aApplied = isInProcessStatus(statusByJob.get(a.external_id)) ? 1 : 0;
        const bApplied = isInProcessStatus(statusByJob.get(b.external_id)) ? 1 : 0;
        if (aApplied !== bApplied) return aApplied - bApplied;
        if (a._priority_group !== b._priority_group) return a._priority_group - b._priority_group;
        return (b._boosted_score||0)-(a._boosted_score||0);
      });
    }
    return j;
  }, [...viewInputs, statusByJob]);

  // The switch comes last, so the page can say how many of the matching
  // postings it holds back.
  const fj = useMemo(
    () => (hideRefusals ? matching.filter(x => !refusesSponsorship(x)) : matching),
    [matching, hideRefusals]
  );
  const hiddenCount = matching.length - fj.length;

  // Reset visible card count when filters change so rank #1 is always at the top.
  useEffect(() => { setVisibleCount(PAGE_SIZE); }, viewInputs);

  // Latest-cache ref so the batch effect below can read the current
  // jobFitByJob without subscribing to it as a dep (which would tear
  // down + rebuild the interval on every single fit result writing
  // back into state — 60 cards × one fit each = 60 effect rebuilds).
  const jobFitCacheRef = useRef(jobFitByJob);
  useEffect(() => { jobFitCacheRef.current = jobFitByJob; }, [jobFitByJob]);

  // Parent-level batch fetcher for the per-card job-fit chips (Issue
  // #39 part A). Walks the *visible* slice of `fj` (the same 60 cards
  // we actually render) and queues fetches for any job that doesn't
  // already have a fresh cached score for the current
  // `defaultResumeVersion`. Concurrency-capped by
  // `MAX_JOB_FIT_CONCURRENCY` via a useRef counter — the queue drains
  // itself as in-flight requests finish.
  //
  // Event-driven refill replaces the old 250ms setInterval. We
  // install `pump` into `jobFitPumpRef`, and fetchJobFit()'s finally
  // block invokes the ref to retry immediately when a slot frees up.
  // No more wasted timer ticks while the queue is idle and steady.
  //
  // Critical: this effect intentionally OMITS `jobFitByJob` from its
  // deps and reads through `jobFitCacheRef` instead. Including it
  // would rebuild the effect on every result write-back.
  useEffect(() => {
    if (!apiAvailable() || !defaultResumeVersion || tab !== "jobs") {
      // Make absolutely sure stale pump from a previous effect run
      // doesn't keep dequeuing after we navigated away.
      jobFitPumpRef.current = () => {};
      return;
    }
    const visible = fj.slice(0, visibleCount);
    let cancelled = false;
    const pump = () => {
      if (cancelled) return;
      const cache = jobFitCacheRef.current;
      for (const j of visible) {
        if (jobFitInflightRef.current >= MAX_JOB_FIT_CONCURRENCY) break;
        const extId = j.external_id;
        if (!extId) continue;
        if (jobFitPendingRef.current.has(extId)) continue;
        const existing = cache[extId];
        // skip if already fetched (or in flight) for the current default
        if (existing && existing.versionKey === defaultResumeVersion) continue;
        // mark pending BEFORE fetchJobFit() reads inflight to avoid two
        // pump() ticks queuing the same id while the first call hasn't
        // yet bumped the counter.
        jobFitPendingRef.current.add(extId);
        fetchJobFit(extId, j.description || j.title || "", defaultResumeVersion);
      }
    };
    jobFitPumpRef.current = pump;
    pump();
    return () => {
      cancelled = true;
      // Restore no-op so a late finally() from a request we're
      // abandoning doesn't trigger queueing into the wrong context.
      jobFitPumpRef.current = () => {};
    };
  }, [fj, visibleCount, defaultResumeVersion, tab, fetchJobFit]);

  const activeN = [selRoles,selStates,selCities,selATS,selExp].reduce((n,a)=>n+a.length,0)
    +(remoteOnly?1:0)+(h1bOnly?1:0)+(platinumOnly?1:0)+(highCompOnly?1:0)+(newOn?1:0)+(selSalary!=="All"?1:0)+(selPosted!=="All"?1:0);
  const clearAll = () => {
    setSelRoles([]);setSelExp([]);setSelStates([]);setSelCities([]);
    setSelATS([]);setRemoteOnly(false);setH1bOnly(false);setPlatinumOnly(false);setHighCompOnly(false);setNewOnly(false);
    setSelSalary("All");setSelPosted("All");sQ("");
  };

  const iS={width:"100%",padding:"12px 16px",borderRadius:9,border:`1px solid ${t.bd}`,background:t.inp,color:t.tx,fontSize:15,fontFamily:FONT_BODY,outline:"none"};
  const selS={...iS,cursor:"pointer",width:"auto",minWidth:130,appearance:"none",WebkitAppearance:"none",MozAppearance:"none",paddingRight:32,backgroundImage:"url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6'%3E%3Cpath d='M0 0l5 6 5-6z' fill='%23888'/%3E%3C/svg%3E\")",backgroundRepeat:"no-repeat",backgroundPosition:"right 10px center",backgroundSize:"10px 6px"};
  const ttS={background:t.cd,border:`1px solid ${t.bd}`,borderRadius:8,fontSize:13,color:t.tx,boxShadow:t.sh};

  const SourceBadge = () => {
    const isLive=source==="api";
    const badge=feedBadge(source,feedNote,lastUpdated);
    // Old data gets a warning colour plus the words "old data", so the
    // warning does not depend on colour alone.
    const color=badge.stale?t.er:isLive?t.ok:source==="static"?t.wm:t.txM;
    return (
      <div title={badge.title}
        style={{display:"flex",alignItems:"center",gap:6,fontSize:13,color:badge.stale?t.er:t.txM,
          ...(badge.stale?{padding:"2px 8px",borderRadius:6,background:`${t.er}14`,border:`1px solid ${t.er}40`}:null)}}>
        <div style={{width:8,height:8,borderRadius:"50%",background:color,boxShadow:isLive&&!badge.stale?`0 0 8px ${color}`:"none",animation:isLive&&!badge.stale?"pulse 2s infinite":"none"}}/>
        <span style={{fontWeight:600}}>{badge.label}</span>
        <span style={{opacity:badge.stale?1:.7,fontWeight:badge.stale?700:400}}>· {badge.stale?"old data, ":""}{badge.age}</span>
      </div>
    );
  };

  /* Loading / Error screens */
  if (loading) return (
    <div style={{minHeight:"100vh",display:"flex",alignItems:"center",justifyContent:"center",background:t.bg,fontFamily:FONT_BODY}}>
      <div style={{textAlign:"center"}}>
        <BrandLogo size={56} t={t}/>
        <div style={{fontSize:18,color:t.txS,marginTop:14,animation:"pulse 1.5s infinite"}}>Loading jobs...</div>
      </div>
    </div>
  );

  // Shared by the nav bar and the empty state so the settings control is
  // always reachable, even before any data has loaded.
  const settingsButton = (
    <button onClick={() => setSetupOpen(true)} aria-label="Server settings"
      title={apiAvailable() ? `API: ${apiTarget()}` : "Static mode: no API"}
      style={{padding:"8px 12px",borderRadius:8,border:`1px solid ${t.bd}`,background:"transparent",color:t.txS,fontSize:16,cursor:"pointer",flexShrink:0}}>
      Settings
    </button>
  );

  // No data from any source (or none worth showing): keep the page shell
  // and say so, rather than covering the page.
  if ((error && !data) || allJobs.length===0) return (
    <div style={{minHeight:"100vh",background:t.bg,fontFamily:FONT_BODY,color:t.tx,fontSize:16}}>
      <nav style={{borderBottom:`1px solid ${t.bd}`,background:t.nav}}>
        <div style={{display:"flex",alignItems:"center",gap:10,flexWrap:"wrap",padding:"12px 24px"}}>
          <div style={{display:"flex",alignItems:"center",gap:12,flex:1}}>
            <BrandLogo size={30} t={t}/>
            <h1 style={{fontSize:22,fontWeight:700,color:t.ac,fontFamily:FONT_DISPLAY,margin:0,letterSpacing:"-0.02em"}}>JobScout</h1>
          </div>
          {settingsButton}
          <button onClick={toggleMode}
            style={{padding:"8px 14px",borderRadius:8,border:`1px solid ${t.bd}`,background:"transparent",color:t.txS,fontSize:16,cursor:"pointer",flexShrink:0}}>
            {mode==="light"?"Dark":"Light"}
          </button>
        </div>
      </nav>
      <div role="status" style={{textAlign:"center",maxWidth:480,margin:"0 auto",padding:"64px 36px"}}>
        <BrandLogo size={56} t={t}/>
        <h2 style={{fontSize:26,fontWeight:700,color:t.tx,fontFamily:FONT_DISPLAY,margin:"16px 0 10px"}}>Nothing to show yet</h2>
        <p style={{fontSize:16,color:t.txS,lineHeight:1.7}}>No postings loaded yet. See the README to load data.</p>
        {error && <p style={{fontSize:13,color:t.txM,marginTop:10}}>{`Could not load the data file (${error}).`}</p>}
        {source && <div style={{marginTop:16,display:"flex",justifyContent:"center"}}><SourceBadge/></div>}
      </div>
      {setupOpen && (
        <SetupPanel onClose={() => setSetupOpen(false)} t={t} />
      )}
    </div>
  );

  const trackerCount = Object.keys(apps).length;
  // Without sign-in there is no user menu, so Profile gets a tab of its own.
  const TABS = [...BASE_TABS, ...(authEnabled ? [] : ["profile"])];

  // Login gate: returning user with a PIN but no session cookie →
  // full-page LoginScreen blocking everything else. We skip this when
  // the wizard is active (the wizard owns the no-cookie flow itself).
  const loginNeeded = !wizardActive && shouldShowLogin(profile);
  const dashboardMode = deriveMode(profile);

  if (authEnabled && authLoading) return (
    <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh' }}>
      Loading…
    </div>
  )
  if (authEnabled && !user) return <LoginPage />

  return (
    <div style={{minHeight:"100vh",background:t.bg,fontFamily:FONT_BODY,color:t.tx,fontSize:16}}>

      {loginNeeded && (
        <LoginScreen
          t={t}
          onLoggedIn={(csrf) => {
            setCsrf(csrf);
            // Refetch profile so the LoginScreen unmounts and the rest
            // of the dashboard sees the authenticated state.
            if (apiAvailable()) {
              fetch(apiUrl("/api/profile"), { headers: authHeaders() })
                .then((r) => (r.ok ? r.json() : null))
                .then((d) => d && setProfile(d))
                .catch(() => {});
            }
          }}
        />
      )}

      <PreviewModeBanner t={t} profile={profile} />
      <MissingPinBanner t={t} profile={profile} />
      <NoticeBanner t={t} text={notice} tone={noticeTone} onClose={closeNotice} />

      {/* ═══ NAV ═══ */}
      <nav style={{position:"sticky",top:0,zIndex:50,background:t.nav,backdropFilter:"blur(20px)",borderBottom:`1px solid ${t.bd}`}}>
        <div className="nav-wrap" style={{padding:"12px 24px"}}>
          {/* Logo + source */}
          <div style={{display:"flex",alignItems:"center",gap:12,flexShrink:0}}>
            <BrandLogo size={30} t={t}/>
            <h1 style={{fontSize:22,fontWeight:700,color:t.ac,fontFamily:FONT_DISPLAY,margin:0,letterSpacing:"-0.02em"}}>JobScout</h1>
            <SourceBadge/>
          </div>
          {/* Tabs — horizontally scrollable on mobile */}
          <div className="nav-tabs">
            {TABS.map(tb => (
              <button key={tb} onClick={()=>setTab(tb)}
                style={{padding:"8px 16px",borderRadius:8,border:"none",
                  background:tab===tb?t.gP:"transparent",
                  color:tab===tb?"#fff":t.txM,
                  fontSize:14,fontWeight:600,cursor:"pointer",fontFamily:"inherit",
                  textTransform:"capitalize",transition:"all .15s",flexShrink:0}}>
                {tb==="monitor"?"Monitor":tb==="tracker"?`Tracker${trackerCount?" ("+trackerCount+")":""}`:tb==="pipeline"?`Pipeline${applications.length?" ("+applications.length+")":""}`:tb==="rare"?`Rare${stats.rare_skills?" ("+stats.rare_skills+")":""}`:tb==="vault"?`Vault${vaultFiles.length?" ("+vaultFiles.length+")":""}`:tb==="profile"?"Profile":tb}
              </button>
            ))}
          </div>
          {/* Server settings */}
          {settingsButton}
          {/* Theme toggle */}
          <button onClick={toggleMode}
            style={{padding:"8px 14px",borderRadius:8,border:`1px solid ${t.bd}`,background:"transparent",color:t.txS,fontSize:16,cursor:"pointer",flexShrink:0}}>
            {mode==="light"?"Dark":"Light"}
          </button>
          <UserChip user={user} onLogout={handleLogout} onOpenProfile={() => setTab('profile')} t={t} />
        </div>
      </nav>
      {setupOpen && (
        <SetupPanel onClose={() => setSetupOpen(false)} t={t} />
      )}
      {wizardActive && (
        <OnboardingWizard
          mode={mode}
          onComplete={() => {
            // Wizard's interim commit succeeded — strip ?force=1 from
            // the URL so a reload doesn't bounce back into the wizard.
            setOnboardingState("onboarded");
            if (typeof window !== "undefined") {
              const u = new URL(window.location.href);
              u.searchParams.delete("force");
              if (isSetupPath(u.pathname, import.meta.env.BASE_URL)) {
                u.pathname = import.meta.env.BASE_URL;
              }
              window.history.replaceState({}, "", u.toString());
            }
            // Refetch profile so the rest of the dashboard sees the new
            // tracked_companies / dream_role_keywords / etc. — and so
            // MissingPinBanner appears if PIN was skipped.
            refetch?.();
            if (apiAvailable()) {
              fetch(apiUrl("/api/profile"), { headers: authHeaders() })
                .then((r) => (r.ok ? r.json() : null))
                .then((d) => {
                  if (d) {
                    setProfile(d);
                    setDefaultResumeVersion(d.default_resume_version || null);
                  }
                })
                .catch(() => {});
            }
          }}
          onSkip={() => {
            // Preview mode: drop the wizard and let the user browse.
            setOnboardingState("onboarded");
            if (typeof window !== "undefined") {
              const u = new URL(window.location.href);
              u.searchParams.delete("force");
              if (isSetupPath(u.pathname, import.meta.env.BASE_URL)) {
                u.pathname = import.meta.env.BASE_URL;
              }
              window.history.replaceState({}, "", u.toString());
            }
          }}
        />
      )}
      {loginRequired && !setupOpen && (
        // Fallback when <LoginScreen> does not apply. The wizard can't render
        // (we don't know if first-run yet) and the dashboard would be
        // useless without an auth token, so block with a banner that
        // points the user at the SetupPanel for token entry.
        <div role="dialog" aria-modal="true" aria-labelledby="login-required-title"
          style={{
            position:"fixed", inset:0, background:"rgba(0,0,0,0.6)", zIndex:9998,
            display:"flex", alignItems:"center", justifyContent:"center", padding:"20px",
          }}>
          <div style={{
            background:t.cd, color:t.tx, border:`1px solid ${t.bd}`, borderRadius:14,
            padding:"28px", maxWidth:480, width:"100%",
            boxShadow:t.shL || "0 12px 40px rgba(0,0,0,0.35)",
            fontFamily:"inherit",
          }}>
            <h2 id="login-required-title" style={{
              margin:"0 0 10px", fontSize:20, fontWeight:700,
              fontFamily:FONT_DISPLAY,
            }}>
              Login required
            </h2>
            <p style={{margin:"0 0 18px", fontSize:14, color:t.txM, lineHeight:1.55}}>
              Your JobScout server is PIN/token protected. Sign in to
              continue — the dashboard needs your profile before it can
              decide whether to show the onboarding wizard.
            </p>
            <div style={{display:"flex", gap:10, justifyContent:"flex-end", flexWrap:"wrap"}}>
              <button type="button" onClick={redetectOnboarding}
                style={{
                  padding:"10px 16px", borderRadius:8, fontSize:14, fontWeight:600,
                  cursor:"pointer", fontFamily:"inherit", border:`1px solid ${t.bd}`,
                  background:"transparent", color:t.txM,
                }}>
                Retry
              </button>
              <button type="button" onClick={() => setSetupOpen(true)}
                style={{
                  padding:"10px 16px", borderRadius:8, fontSize:14, fontWeight:600,
                  cursor:"pointer", fontFamily:"inherit", border:"none",
                  background:t.gP || t.ac, color:"#fff",
                }}>
                Open server settings
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="page-pad">

        {/* ═══ STATS ═══ */}
        <div className="stats-grid">
          {[
            [stats.total_jobs||0,       "Total Jobs",    t.ac],
            [stats.high_match||0,       "High Match",    t.ok],
            [`${stats.remote_pct||0}%`, "Remote",        t.bl],
            [stats.avg_salary?fmtSal(stats.avg_salary):"—","Avg Salary",t.wm],
            [stats.rare_skills||0,      "Rare Skills",t.vi],
            [stats.companies_tracked||0,"Companies",     t.acS],
          ].map(([v,l,c]) => (
            <div key={l} style={{background:t.cd,borderRadius:12,padding:"16px 12px",textAlign:"center",border:`1px solid ${t.bd}`,boxShadow:t.shS}}>
              <div style={{fontSize:28,fontWeight:700,color:c,fontFamily:FONT_DISPLAY}}>{v}</div>
              <div style={{fontSize:11,color:t.txM,fontWeight:600,textTransform:"uppercase",letterSpacing:".05em",marginTop:4}}>{l}</div>
            </div>
          ))}
        </div>

        {/* ════════════ JOBS TAB ════════════ */}
        {tab==='jobs' && (
          <JobsTab state={{
            t, iS, selS,
            scoreRubric, privateRubric,
            q, sQ,
            remoteOnly, setRemoteOnly, h1bOnly, setH1bOnly,
            platinumOnly, setPlatinumOnly, highCompOnly, setHighCompOnly,
            newOn, setNewOnly, newCount,
            selPosted, setSelPosted, selSalary, setSelSalary, so, sSo: changeSort,
            showFilters, setShowFilters, activeN, clearAll,
            opts, selRoles, setSelRoles, selExp, setSelExp,
            selStates, setSelStates, selCities, setSelCities, selATS, setSelATS,
            defaultResumeVersion, defaultHintDismissed, dismissDefaultHint, setTab,
            fj, listableCount: listable.length, xJ, visibleCount, setVisibleCount, PAGE_SIZE,
            hideRefusals, changeHideRefusals, hiddenCount,
            apps, statusByJob, coHistoryByCompany, bestMatchByJob, jobFitByJob,
            vdMapByJob, expandedByJob, pdfStateByJob,
            toggleCardOpen, saveApp, removeApp, markApplied,
            fetchBestMatch, toggleVersionRow, downloadResumePdf,
            knownCompanies: knownList,
            priorityCompanies,
            onCompaniesChange: handleCompaniesChange,
            onAddCompany: handleAddCompany,
            priorityMode,
            onModeChange: handleModeChange,
            scoreWeights,
            onWeightsChange: handleWeightsChange,
          }} />
        )}

        {/* ════════════ PROFILE ════════════ */}
        {tab==='profile' && (
          <ProfileTab state={{
            t, user, onLogout: handleLogout,
            knownCompanies: knownList,
            priorityCompanies, onCompaniesChange: handleCompaniesChange,
            onAddCompany: handleAddCompany,
            priorityMode, onModeChange: handleModeChange,
            scoreWeights, onWeightsChange: handleWeightsChange,
            dreamRoleKeywords, onRolesChange: handleRolesChange,
            preferredLocations, onLocationsChange: handleLocationsChange,
          }} />
        )}

        {/* ════════════ RARE SKILLS ════════════ */}
        {tab==="rare" && (
          <RareTab state={{ t, data, enriched, hideRefusals, changeHideRefusals }} />
        )}

        {/* ════════════ ANALYTICS ════════════ */}
        {tab==="analytics" && (
          <AnalyticsTab state={{ t, data, dist, stats, ttS }} />
        )}

        {/* ════════════ COMPANIES ════════════ */}
        {tab==="companies" && (
          <CompaniesTab state={{ t, data, enriched, cq, sCq, iS }} />
        )}

        {/* ════════════ TRENDS ════════════ */}
        {tab==="trends" && (
          <TrendsTab state={{ t, data, dist, ttS }} />
        )}

        {/* ════════════ TRACKER ════════════ */}
        {tab==='tracker' && (
          <TrackerTab state={{
            t, apps, enriched,
            trackerFilter, setTrackerFilter,
            resumeVersions, showResumeManager, setShowResumeManager, fetchResumeVersions, deleteResumeVersion,
            compareA, setCompareA, compareB, setCompareB, compareVersions, compareResult, setCompareResult,
            addingVersion, setAddingVersion, rvForm, setRvForm, rvFile, setRvFile, rvResult, setRvResult, rvUploading, submitResumeVersion,
            editingNotes, setEditingNotes, editingResume, setEditingResume,
            removeApp, saveApp, updateField, getBackupRows, importBackup, showNotice,
          }} />
        )}

        {/* ════════════ VAULT ════════════ */}
        {tab==='vault' && (
          <VaultTab state={{
            t, iS,
            vaultLoading, vaultError, fetchVault,
            vaultStats, vaultFiles, filteredVaultFiles,
            vaultSearch, setVaultSearch, vaultSort, setVaultSort,
            vaultExpanded, vaultDetails, toggleVaultRow, deleteVaultVersion,
            defaultResumeVersion, setAsDefaultResume, defaultUpdating, defaultMsg,
            vaultFileInputRef, vaultUpFile, setVaultUpFile,
            vaultUpCompany, setVaultUpCompany, vaultUpRole, setVaultUpRole,
            uploadVaultPdf, vaultUpLoading, vaultUpStatus,
            vaultCmpA, setVaultCmpA, vaultCmpB, setVaultCmpB,
            compareVaultVersions, vaultCmpLoading, vaultCmpResult,
          }} />
        )}

        {/* ════════════ PIPELINE ════════════ */}
        {tab==='pipeline' && (
          <PipelineTab state={{ t, applications, appLoading, fetchApplications, setApplications, showNotice }} />
        )}

        {tab==='coverage' && <CoverageTab state={{ t, data }} />}

        {/* ════════════ MONITOR ════════════ */}
        {tab==='monitor' && (
          <MonitorTab state={{
            t,
            source, lastUpdated, health, data, allJobs,
            barVisible, scrapeProgress, scrapeMsg, triggerScrape,
            doctorLoading, doctorErr, doctorResult, runDoctor,
            purgeDays, setPurgeDays, purgeLoading, purgeMsg, purgeIsErr, runPurgeStale,
            reextractLoading, reextractMsg, runReextract,
            vacuumLoading, vacuumMsg, vacuumIsErr, runClearCache,
            reindexLoading, reindexMsg, runReindex,
            resetOnboardingLoading, resetOnboardingMsg, runResetOnboarding,
          }} />
        )}
      </div>

      <style>{`
        *{box-sizing:border-box;margin:0}
        html,body{font-size:16px}

        /* ── Responsive layouts ── */
        .page-pad{max-width:1320px;margin:0 auto;padding:20px 28px}
        .stats-grid{display:grid;grid-template-columns:repeat(6,1fr);gap:14px;margin-bottom:22px}
        .nav-wrap{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
        .nav-tabs{display:flex;align-items:center;gap:6px;overflow-x:auto;-webkit-overflow-scrolling:touch;scrollbar-width:none;flex:1}
        .nav-tabs::-webkit-scrollbar{display:none}
        .two-col{display:grid;grid-template-columns:1fr 1fr;gap:16px}
        .trends-col{display:grid;grid-template-columns:2fr 1fr;gap:16px}
        .filter-bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px;align-items:center}
        .filter-bar input,.filter-bar select,.filter-bar button{height:46px;box-sizing:border-box;}

        @media(max-width:768px){
          .load-more-btn{max-width:none !important}
        }
        @media(max-width:1024px){
          .two-col{grid-template-columns:1fr}
          .trends-col{grid-template-columns:1fr}
          .stats-grid{grid-template-columns:repeat(3,1fr)}
        }
        @media(max-width:640px){
          .page-pad{padding:12px 12px}
          .stats-grid{grid-template-columns:repeat(2,1fr);gap:10px}
          .nav-wrap{padding:10px 14px!important}
          .nav-tabs button{padding:7px 11px!important;font-size:13px!important}
          .filter-bar select,.filter-bar input{font-size:14px}
          .job-card-top{flex-wrap:wrap}
          .job-meta{gap:8px!important}
          .vault-cmp-grid{grid-template-columns:1fr!important}
          .vault-row{flex-direction:column;align-items:stretch!important}
          .vault-row button{width:100%}
        }

        /* ── Scrollbar ── */
        ::-webkit-scrollbar{width:6px}
        ::-webkit-scrollbar-track{background:${t.bgS}}
        ::-webkit-scrollbar-thumb{background:${t.acS};border-radius:3px}
        ::selection{background:${t.acL};color:${t.ac}}

        /* ── Focus ── */
        input:focus,select:focus{border-color:${t.acS}!important;box-shadow:0 0 0 3px ${t.ac}12!important}

        @keyframes pulse{0%,100%{opacity:1}50%{opacity:.4}}
      `}</style>
    </div>
  );
}
