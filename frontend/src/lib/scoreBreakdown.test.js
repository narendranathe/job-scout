import { describe, it, expect } from 'vitest'
import * as constants from './jobConstants.js'
import { roundToTotal, scoreBreakdownRows, scorePercent } from './jobConstants.js'

// The rule list as the feed sends it, with sponsorship scoring off.
const RUBRIC = [
  { key: 'core', label: 'Core skills', max: 0.36, group: 'skills' },
  { key: 'secondary', label: 'Secondary skills', max: 0.17, group: 'skills' },
  { key: 'title', label: 'Title relevance', max: 0.15, group: 'role_fit' },
  { key: 'location', label: 'Location', max: 0.1, group: 'logistics' },
  { key: 'experience', label: 'Experience level', max: 0.1, group: 'role_fit' },
  { key: 'salary', label: 'Salary tier', max: 0.04, group: 'logistics' },
  { key: 'platinum', label: 'Platinum boost', max: 0.08, group: 'company_tier' },
]
const SPONSORSHIP = { key: 'sponsorship', label: 'Sponsorship', max: 0.08, group: 'logistics' }
const WITH_SPONSORSHIP = [...RUBRIC.slice(0, 5), SPONSORSHIP, ...RUBRIC.slice(5)]

const NO_PARTS = { core: 0, secondary: 0, title: 0, location: 0, experience: 0, salary: 0, platinum: 0 }

/** A job whose stored score is the sum of its parts, to four places. */
function job(parts, extra = {}, detail = {}) {
  const p = { ...NO_PARTS, ...parts }
  const total = Object.values(p).reduce((a, b) => a + b, detail.cap || 0)
  return {
    relevance_score: Math.round(total * 1e4) / 1e4,
    matched_skills: [],
    ...extra,
    score_detail: { p, core_n: 0, why: {}, ...detail },
  }
}

const sum = (rows) => rows.reduce((s, r) => s + r.pct, 0)
const byKey = (rows) => Object.fromEntries(rows.map((r) => [r.key, r]))

describe('scorePercent', () => {
  it('is the whole number the card shows', () => {
    expect(scorePercent(0.6856)).toBe(69)
    expect(scorePercent(0.685)).toBe(69)
    expect(scorePercent(1)).toBe(100)
    expect(scorePercent(undefined)).toBe(0)
  })
})

describe('roundToTotal (largest remainder)', () => {
  it('gives the spare points to the largest remainders', () => {
    expect(roundToTotal([7.2, 0.386, 15, 10, 10], 43)).toEqual([7, 1, 15, 10, 10])
    expect(roundToTotal([16.8, 0.773, 15, 10, 10, -8, 1], 46)).toEqual([17, 1, 15, 10, 10, -8, 1])
  })

  it('is not misled by float noise', () => {
    expect(roundToTotal([0.14 * 100, 0.29 * 100, 0.5], 44)).toEqual([14, 29, 1])
  })

  it('never gives a spare point to a row that scored nothing', () => {
    expect(roundToTotal([0, 20, 30, 0], 51)).toEqual([0, 21, 30, 0])
  })
})

describe('scoreBreakdownRows', () => {
  it('lists the rubric rows with the card number as their total', () => {
    // Rounding each row on its own would give 42.
    const j = job({ core: 0.072, secondary: 0.00386, title: 0.15, location: 0.1, experience: 0.1 })
    const rows = scoreBreakdownRows(j, RUBRIC)
    expect(rows.map((r) => r.label)).toEqual(RUBRIC.map((r) => r.label))
    expect(sum(rows)).toBe(scorePercent(j.relevance_score))
    expect(sum(rows)).toBe(43)
  })

  it('adds up with a penalty row', () => {
    const j = job({ core: 0.168, secondary: 0.00773, title: 0.15, location: 0.1, experience: 0.1,
      sponsorship: -0.08, salary: 0.01 })
    const rows = scoreBreakdownRows(j, WITH_SPONSORSHIP)
    expect(byKey(rows).sponsorship.pct).toBe(-8)
    expect(byKey(rows).sponsorship.fill).toBe(0)
    expect(sum(rows)).toBe(scorePercent(j.relevance_score))
  })

  it('shows what the 0 to 1 limit changed as its own row', () => {
    const j = job({ core: 0.36, secondary: 0.17, title: 0.15, location: 0.1, experience: 0.1,
      sponsorship: 0.08, salary: 0.04, platinum: 0.08 }, {}, { cap: -0.08 })
    const rows = scoreBreakdownRows(j, WITH_SPONSORSHIP)
    expect(rows.at(-1)).toMatchObject({ key: 'cap', label: 'Score limit', pct: -8 })
    expect(sum(rows)).toBe(100)
  })

  it('adds up for any mix of parts', () => {
    let seed = 7
    const next = () => (seed = (seed * 48271) % 2147483647) / 2147483647
    for (let i = 0; i < 500; i++) {
      const j = job({
        core: Math.round(next() * 15) * 0.024 * (0.85 + 0.15 * next()),
        secondary: Math.round(next() * 44) * (0.17 / 44),
        title: [0, 0.05, 0.07, 0.08, 0.12, 0.13, 0.14, 0.15][Math.floor(next() * 8)],
        location: next() > 0.5 ? 0.1 : 0,
        experience: next() > 0.5 ? 0.1 : 0,
        salary: [0, 0.01, 0.02, 0.03, 0.04][Math.floor(next() * 5)],
        platinum: next() > 0.5 ? 0.08 : 0,
      })
      const rows = scoreBreakdownRows(j, RUBRIC)
      expect(sum(rows)).toBe(scorePercent(j.relevance_score))
      for (const r of rows) expect(Math.abs(r.pct - j.score_detail.p[r.key] * 100)).toBeLessThan(1)
    }
  })

  it('has a row only for a rule the feed lists', () => {
    const j = job({ title: 0.15, sponsorship: 0.08 })
    expect(byKey(scoreBreakdownRows(j, WITH_SPONSORSHIP)).sponsorship.pct).toBe(8)
    const off = job({ title: 0.15 })
    expect(byKey(scoreBreakdownRows(off, RUBRIC)).sponsorship).toBeUndefined()
  })

  it('takes labels and sizes of rows from the feed', () => {
    const rubric = [...RUBRIC, { key: 'fresh', label: 'Freshness', max: 0.05, group: 'logistics' }]
    const row = byKey(scoreBreakdownRows(job({ fresh: 0.025 }), rubric)).fresh
    expect(row).toMatchObject({ label: 'Freshness', pct: 3, maxPct: 5, fill: 0.5 })
  })

  it('gives each row the reason the run reported', () => {
    const j = job(
      { core: 0.048, secondary: 0.00386, title: 0.15, location: 0.1, experience: 0.1,
        sponsorship: -0.08, salary: 0.03, platinum: 0.08 },
      { matched_skills: ['python', 'sql', 'dbt'], salary_max: 250000 },
      { core_n: 2, why: { title: 'data engineer', location: 'new york', experience: 'senior' } },
    )
    const rows = byKey(scoreBreakdownRows(j, WITH_SPONSORSHIP))
    expect(Object.fromEntries(Object.entries(rows).map(([k, r]) => [k, r.reason]))).toEqual({
      core: 'python, sql',
      secondary: 'dbt',
      title: 'data engineer',
      location: 'new york',
      experience: 'senior',
      sponsorship: 'posting rules it out',
      salary: '$250K posted',
      platinum: 'platinum company',
    })
  })

  it('says so when a rule matched nothing', () => {
    const rows = byKey(scoreBreakdownRows(job({}), WITH_SPONSORSHIP))
    expect(Object.values(rows).map((r) => r.reason)).toEqual([
      'none matched', 'none matched', 'no title match', 'no match', 'no match',
      'not mentioned', 'no salary posted', 'not platinum',
    ])
  })

  it('gives nothing when the feed cannot support a breakdown', () => {
    const j = job({ title: 0.15 })
    expect(scoreBreakdownRows(j, undefined)).toBeNull()
    expect(scoreBreakdownRows(j, [])).toBeNull()
    expect(scoreBreakdownRows({ relevance_score: 0.5 }, RUBRIC)).toBeNull()
    expect(scoreBreakdownRows({ relevance_score: 0.5, score_detail: '{"p":{}}' }, RUBRIC)).toBeNull()
    // Parts for a rule the list lacks, or parts of another score.
    expect(scoreBreakdownRows(job({ sponsorship: 0.08 }), RUBRIC)).toBeNull()
    expect(scoreBreakdownRows({ ...j, relevance_score: 0.4 }, RUBRIC)).toBeNull()
  })
})

describe('the dashboard keeps no copy of the scoring rules', () => {
  it('exports no skill lists and no estimator', () => {
    for (const name of ['CORE_SKILLS', 'SECONDARY_SKILLS', 'estimateScoreComponents', 'estimateScoreBreakdown']) {
      expect(constants).not.toHaveProperty(name)
    }
  })
})
