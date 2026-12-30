import { test } from "vitest";
import assert from "node:assert/strict";
import {
  DEFAULT_SCORE_WEIGHTS,
  applyScoreWeights,
  normalizeWeights,
} from "./jobConstants.js";

// The rule list as the feed sends it: each rule names its slider group.
const RUBRIC = [
  { key: "core", label: "Core skills", max: 0.36, group: "skills" },
  { key: "secondary", label: "Secondary skills", max: 0.17, group: "skills" },
  { key: "title", label: "Title relevance", max: 0.15, group: "role_fit" },
  { key: "location", label: "Location", max: 0.1, group: "logistics" },
  { key: "experience", label: "Experience level", max: 0.1, group: "role_fit" },
  { key: "sponsorship", label: "Sponsorship", max: 0.08, group: "logistics" },
  { key: "salary", label: "Salary tier", max: 0.04, group: "logistics" },
  { key: "platinum", label: "Platinum boost", max: 0.08, group: "company_tier" },
];

const job = (relevance_score, p, extra = {}) => ({
  relevance_score,
  score_detail: { p, core_n: 0, why: {} },
  ...extra,
});

// A job that is nearly all skills, and a skills-light job in a strong location.
const skillsHeavy = job(0.53, { core: 0.312, secondary: 0.068, title: 0.15 });
const logisticsHeavy = job(0.394, {
  core: 0.024, secondary: 0, title: 0.05, location: 0.1, experience: 0.1,
  sponsorship: 0.08, salary: 0.04,
});

const apply = (j, weights) => applyScoreWeights(j, j.relevance_score, weights, RUBRIC);

const rank = (jobs, weights) =>
  [...jobs].sort((a, b) => apply(b, weights) - apply(a, weights));

test("default weights return the stored score unchanged", () => {
  for (const j of [skillsHeavy, logisticsHeavy]) {
    assert.equal(apply(j, { ...DEFAULT_SCORE_WEIGHTS }), j.relevance_score);
  }
});

test("a missing weights object is a no-op", () => {
  assert.equal(apply(skillsHeavy, undefined), 0.53);
});

test("scaling every slider equally keeps the ranking (only shares matter)", () => {
  const doubled = Object.fromEntries(Object.entries(DEFAULT_SCORE_WEIGHTS).map(([k, v]) => [k, v * 2]));
  assert.equal(apply(skillsHeavy, doubled), 0.53);
});

test("raising Skills from 53 to 80 raises a skills-heavy job and flips the ranking", () => {
  // Leads at defaults on location, sponsorship and salary.
  const lead = job(0.566, {
    core: 0.096, title: 0.15, location: 0.1, experience: 0.1, sponsorship: 0.08, salary: 0.04,
  });
  assert.equal(rank([skillsHeavy, lead], DEFAULT_SCORE_WEIGHTS)[0], lead);
  const more = { ...DEFAULT_SCORE_WEIGHTS, skills: 80 };
  assert.equal(rank([skillsHeavy, lead], more)[0], skillsHeavy);
  assert.ok(apply(skillsHeavy, more) > 0.53);
});

test("the change is each group's points times (ratio - 1)", () => {
  const weights = { skills: 10, role_fit: 40, logistics: 30, company_tier: 20 };
  const w = normalizeWeights(weights);
  const d = normalizeWeights(DEFAULT_SCORE_WEIGHTS);
  const ratio = (g) => w[g] / d[g];
  const expected = 0.394
    + 0.024 * (ratio("skills") - 1)
    + 0.15 * (ratio("role_fit") - 1)
    + 0.22 * (ratio("logistics") - 1);
  assert.ok(Math.abs(apply(logisticsHeavy, weights) - expected) < 1e-9);
});

test("zeroing Skills removes exactly the skill points when nothing else scores", () => {
  const j = job(0.2, { core: 0.048, secondary: 0 });
  const out = apply(j, { skills: 0, role_fit: 25, logistics: 22, company_tier: 8 });
  assert.ok(Math.abs(out - (0.2 - 0.048)) < 1e-9);
});

test("the result never goes below zero", () => {
  const j = { ...skillsHeavy, relevance_score: 0.01 };
  assert.equal(apply(j, { skills: 0, role_fit: 0, logistics: 0, company_tier: 100 }), 0);
});

test("all-zero sliders fall back to default shares", () => {
  const zero = { skills: 0, role_fit: 0, logistics: 0, company_tier: 0 };
  assert.ok(Math.abs(normalizeWeights(zero).skills - 53 / 108) < 1e-9);
  assert.equal(apply(skillsHeavy, zero), 0.53);
});

test("a job without detail keeps its score, whatever the sliders say", () => {
  const old = { title: "Data Engineer", tier: "platinum", matched_skills: ["python"], relevance_score: 0.5 };
  const weights = { skills: 90, role_fit: 0, logistics: 0, company_tier: 10 };
  assert.equal(apply(old, weights), 0.5);
  assert.equal(applyScoreWeights(skillsHeavy, 0.53, weights, undefined), 0.53);
});

test("the Company Tier slider moves platinum jobs up and down against others", () => {
  const plat = job(0.5, { title: 0.15, platinum: 0.08 });
  const other = job(0.5, { title: 0.15, platinum: 0 });
  const up = { ...DEFAULT_SCORE_WEIGHTS, company_tier: 60 };
  const down = { ...DEFAULT_SCORE_WEIGHTS, company_tier: 0 };
  assert.ok(apply(plat, up) > apply(other, up));
  assert.ok(apply(plat, down) < apply(other, down));
});
