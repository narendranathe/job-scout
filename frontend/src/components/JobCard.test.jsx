// @vitest-environment jsdom
import { describe, it, expect, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { JobCard } from './JobCard.jsx'
import { TH } from '../lib/theme.js'

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const RUBRIC = [
  { key: 'core', label: 'Core skills', max: 0.36, group: 'skills' },
  { key: 'secondary', label: 'Secondary skills', max: 0.17, group: 'skills' },
  { key: 'title', label: 'Title relevance', max: 0.15, group: 'role_fit' },
  { key: 'location', label: 'Location', max: 0.1, group: 'logistics' },
  { key: 'experience', label: 'Experience level', max: 0.1, group: 'role_fit' },
  { key: 'salary', label: 'Salary tier', max: 0.04, group: 'logistics' },
  { key: 'platinum', label: 'Platinum boost', max: 0.08, group: 'company_tier' },
]

// A posting as an older export or API sends it: no score detail.
const oldJob = {
  external_id: 'job-1',
  title: 'Senior Data Engineer',
  company: 'Acme',
  ats: 'greenhouse',
  url: 'https://example.com/1',
  description: 'Python, SQL and dbt.',
  relevance_score: 0.4259,
  matched_skills: ['python', 'sql', 'spark', 'dbt'],
  _loc: { display: 'Remote', isRemote: true },
  _cat: 'de',
}

const newJob = {
  ...oldJob,
  score_detail: {
    p: { core: 0.072, secondary: 0.00386, title: 0.15, location: 0.1, experience: 0.1, salary: 0, platinum: 0 },
    core_n: 3,
    why: { title: 'data engineer', location: 'remote', experience: 'senior' },
  },
}

const noop = () => {}
let cleanup = noop

async function render(j, rubric) {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  await act(async () => {
    root.render(
      <JobCard j={j} rubric={rubric} t={TH.light} open coHistory={[]} vdMap={{}} expandedRows={{}}
        pdfState={{}} onToggleOpen={noop} onSave={noop} onRemove={noop} onMarkApplied={noop}
        onFetchBestMatch={noop} onToggleVersionRow={noop} onDownloadResumePdf={noop} />,
    )
  })
  cleanup = () => act(async () => root.unmount())
  return host
}

const rows = (host) => [...host.querySelectorAll('[data-testid="score-row"]')]
const percents = (host) =>
  [...host.querySelectorAll('[data-testid="score-pct"]')].map((el) => Number(el.textContent.replace('%', '')))

describe('the open job card', () => {
  afterEach(async () => {
    await cleanup()
    cleanup = noop
    document.body.innerHTML = ''
  })

  it('shows the breakdown of a job from a new feed, adding up to the card number', async () => {
    const host = await render(newJob, RUBRIC)
    const text = host.textContent
    expect(text).toContain('Score breakdown')
    expect(text).not.toContain('Estimated')
    expect(text).toContain('Keyword and rule match to your profile. Not an ATS score.')
    expect(rows(host).map((r) => r.firstElementChild.textContent)).toEqual(RUBRIC.map((r) => r.label))
    expect(text).toContain('43%')
    expect(percents(host).reduce((a, b) => a + b, 0)).toBe(43)
    expect(rows(host)[0].textContent).toContain('python, sql, spark')
    expect(rows(host)[2].textContent).toContain('data engineer')
  })

  it('keeps the rest of the card below the breakdown', async () => {
    const host = await render(newJob, RUBRIC)
    const text = host.textContent
    expect(text.indexOf('Not an ATS score')).toBeLessThan(text.indexOf('Python, SQL and dbt.'))
    expect(text).toContain('Apply')
    expect(text).toContain('Find Best Resume')
  })

  it.each([
    ['an old feed', oldJob, undefined],
    ['a job without detail', oldJob, RUBRIC],
    ['a feed without a rubric', newJob, undefined],
  ])('says the breakdown is not available for %s', async (_, j, rubric) => {
    const host = await render(j, rubric)
    expect(host.textContent).toContain('Breakdown not available for this job yet')
    expect(rows(host)).toHaveLength(0)
    expect(host.textContent).not.toContain('Not an ATS score')
    expect(host.textContent).toContain('43%')
    expect(host.textContent).toContain('dbt')
  })
})

describe('a private posting', () => {
  afterEach(async () => {
    await cleanup()
    cleanup = noop
    document.body.innerHTML = ''
  })

  it('is marked "Private" on its card, and a public one is not', async () => {
    const host = await render({ ...newJob, private: true }, RUBRIC)
    expect(host.textContent).toContain('Private')
    expect(host.querySelector('[title="Only you see this. It is not in the public feed."]')).not.toBeNull()
    await cleanup()
    const open = await render(newJob, RUBRIC)
    expect(open.textContent).not.toContain('Private')
  })
})
