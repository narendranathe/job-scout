import { test } from "vitest";
import assert from "node:assert/strict";
import {
  DEFAULT_SCORE_WEIGHTS,
  applyScoreWeights,
  estimateScoreComponents,
  estimateScoreBreakdown,
  normalizeWeights,
} from "./jobConstants.js";

// A skills-heavy job in a weak location, and a skills-light job in a strong one.
const skillsHeavy = {
  title: "Data Engineer",
  location: "New York, NY",
  matched_skills: ["python", "sql", "spark", "kafka", "airflow", "etl", "aws", "databricks"],
  relevance_score: 0.6,
};
const logisticsHeavy = {
  title: "Software Engineer",
  location: "Remote",
  is_remote: 1,
  sponsorship: 1,
  salary_max: 320000,
  matched_skills: ["python"],
  relevance_score: 0.55,
};

const rank = (jobs, weights) =>
  jobs
    .map((j) => ({ j, s: applyScoreWeights(j, j.relevance_score, weights) }))
    .sort((a, b) => b.s - a.s)
    .map((x) => x.j);

test("default weights return the stored score unchanged", () => {
  for (const j of [skillsHeavy, logisticsHeavy]) {
    assert.equal(applyScoreWeights(j, j.relevance_score, { ...DEFAULT_SCORE_WEIGHTS }), j.relevance_score);
  }
});

test("a missing weights object is a no-op", () => {
  assert.equal(applyScoreWeights(skillsHeavy, 0.6, undefined), 0.6);
});

test("scaling every slider equally keeps the ranking (only shares matter)", () => {
  const doubled = Object.fromEntries(Object.entries(DEFAULT_SCORE_WEIGHTS).map(([k, v]) => [k, v * 2]));
  assert.equal(applyScoreWeights(skillsHeavy, 0.6, doubled), 0.6);
});

test("raising Skills from 53 to 80 raises a skills-heavy job and flips the ranking", () => {
  const jobs = [skillsHeavy, logisticsHeavy];
  // Make the logistics-heavy job lead at defaults so the flip is visible.
  const lead = { ...logisticsHeavy, relevance_score: 0.62 };
  const before = rank([skillsHeavy, lead], DEFAULT_SCORE_WEIGHTS);
  assert.equal(before[0], lead);
  const after = rank([skillsHeavy, lead], { ...DEFAULT_SCORE_WEIGHTS, skills: 80 });
  assert.equal(after[0], skillsHeavy);
  assert.ok(
    applyScoreWeights(skillsHeavy, 0.6, { ...DEFAULT_SCORE_WEIGHTS, skills: 80 }) > 0.6,
  );
  assert.ok(jobs.length === 2);
});

test("zeroing Skills removes exactly the skill contribution when nothing else scores", () => {
  const j = { title: "Analyst", location: "Berlin", matched_skills: ["python", "sql"], relevance_score: 0.2 };
  const c = estimateScoreComponents(j);
  assert.ok(c.coreEst + c.secEst > 0);
  assert.equal(c.titleEst + c.expEst + c.locEst + c.sponsEst + c.salEst + c.platEst, 0);
  const out = applyScoreWeights(j, 0.2, { skills: 0, role_fit: 25, logistics: 22, company_tier: 8 });
  assert.ok(Math.abs(out - Math.max(0, 0.2 - (c.coreEst + c.secEst))) < 1e-9);
});

test("the result never goes below zero", () => {
  const j = { ...skillsHeavy, relevance_score: 0.01 };
  assert.ok(applyScoreWeights(j, 0.01, { skills: 0, role_fit: 0, logistics: 0, company_tier: 100 }) >= 0);
});

test("all-zero sliders fall back to default shares", () => {
  const n = normalizeWeights({ skills: 0, role_fit: 0, logistics: 0, company_tier: 0 });
  assert.ok(Math.abs(n.skills - 53 / 108) < 1e-9);
  assert.equal(applyScoreWeights(skillsHeavy, 0.6, { skills: 0, role_fit: 0, logistics: 0, company_tier: 0 }), 0.6);
});

test("estimateScoreBreakdown still returns the 8 rows with the same shape", () => {
  const rows = estimateScoreBreakdown(skillsHeavy);
  assert.equal(rows.length, 8);
  assert.deepEqual(Object.keys(rows[0]), ["label", "maxPct", "estPct", "driver"]);
  assert.equal(rows[0].label, "Core skills");
});

test("the Company Tier slider moves platinum jobs up and down against others", () => {
  const plat = { title: "Data Engineer", location: "Berlin", tier: "platinum", matched_skills: [], relevance_score: 0.5 };
  const other = { title: "Data Engineer", location: "Berlin", tier: "tier2", matched_skills: [], relevance_score: 0.5 };
  const up = { ...DEFAULT_SCORE_WEIGHTS, company_tier: 60 };
  const down = { ...DEFAULT_SCORE_WEIGHTS, company_tier: 0 };
  assert.ok(applyScoreWeights(plat, 0.5, up) > applyScoreWeights(other, 0.5, up));
  assert.ok(applyScoreWeights(plat, 0.5, down) < applyScoreWeights(other, 0.5, down));
  // Non-platinum jobs have no tier component, so only the shares of the other groups move them.
  assert.equal(estimateScoreComponents(other).platEst, 0);
});
