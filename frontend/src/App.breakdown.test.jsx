// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { Simulate } from 'react-dom/test-utils'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

// The feed's score_rubric and score_detail reach the card and the sliders.

const RUBRIC = [
  { key: 'core', label: 'Core skills', max: 0.36, group: 'skills' },
  { key: 'location', label: 'Location', max: 0.1, group: 'logistics' },
]

function job(id, title, score, parts) {
  const posted = new Date().toISOString()
  return {
    external_id: id,
    title,
    company: `Company ${id}`,
    location: 'Remote',
    is_remote: 1,
    description: 'Pipelines.',
    url: `https://example.com/${id}`,
    ats: 'greenhouse',
    relevance_score: score,
    matched_skills: ['python'],
    posted_at: posted,
    first_seen_at: posted,
    effective_date: posted,
    is_active: 1,
    ...(parts ? { score_detail: { p: parts, core_n: 1, why: { location: 'remote' } } } : {}),
  }
}

// At the default sliders Skilled leads on score; with Skills at nothing only
// Location's points are left, and Located leads.
const newFeed = {
  jobs: [
    job('a', 'Role Located', 0.124, { core: 0.024, location: 0.1 }),
    job('b', 'Role Skilled', 0.36, { core: 0.36, location: 0 }),
  ],
  score_rubric: RUBRIC,
  total_active: 2,
  stats: { total_jobs: 2 },
  exported_at: new Date().toISOString(),
}

const oldFeed = {
  jobs: [job('a', 'Role Located', 0.6), job('b', 'Role Skilled', 0.55)],
  total_active: 2,
  stats: { total_jobs: 2 },
  exported_at: new Date().toISOString(),
}

function stubFetch(staticFeed) {
  const reply = (body, status = 200) =>
    Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })
  globalThis.fetch = vi.fn((url) => {
    const u = String(url)
    if (u.includes('api-data.json')) return reply(staticFeed)
    return reply({}, 404)
  })
}

async function settle() {
  for (let i = 0; i < 10; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 10)) })
  }
}

let cleanup = async () => {}

async function mountApp() {
  vi.resetModules()
  const { default: App } = await import('./App.jsx')
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  await act(async () => { root.render(React.createElement(App)) })
  cleanup = () => act(async () => root.unmount())
  await settle()
  return host
}

const click = async (el) => { await act(async () => { el.click() }); await settle() }
const title = (host, text) => [...host.querySelectorAll('span')].find((el) => el.textContent === text)
const order = (host) => {
  const at = (name) => host.textContent.indexOf(name)
  return ['Role Located', 'Role Skilled'].sort((a, b) => at(a) - at(b))
}

async function setSlider(host, index, value) {
  const slider = host.querySelectorAll('input[type="range"]')[index]
  await act(async () => { Simulate.change(slider, { target: { value: String(value) } }) })
  await settle()
}

describe('score parts from the feed (App with stubbed fetch)', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    localStorage.clear()
    window.location.hash = ''
    vi.spyOn(console, 'log').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
  })
  afterEach(async () => {
    await cleanup()
    cleanup = async () => {}
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    document.body.innerHTML = ''
  })

  it('opens a card with the rows of the feed', async () => {
    stubFetch(newFeed)
    const host = await mountApp()
    await click(title(host, 'Role Located'))
    expect(host.textContent).toContain('Score breakdown')
    expect(host.textContent).toContain('Not an ATS score.')
    const labels = [...host.querySelectorAll('[data-testid="score-row"]')].map((r) => r.firstElementChild.textContent)
    expect(labels).toEqual(['Core skills', 'Location'])
  })

  it('re-ranks with the feed parts when a slider moves', async () => {
    stubFetch(newFeed)
    const host = await mountApp()
    // The sliders sit in Filters, under Priority Companies.
    for (const label of ['Filters', 'Priority Companies', 'Tune score weights']) {
      await click([...host.querySelectorAll('button')].find((b) => b.textContent.includes(label)))
    }
    // Role Skilled has the higher score to begin with.
    expect(order(host)).toEqual(['Role Skilled', 'Role Located'])
    // Skills to nothing: only Location's points count.
    await setSlider(host, 0, 0)
    expect(order(host)).toEqual(['Role Located', 'Role Skilled'])
  })

  it('loads an old feed and says the breakdown is not available', async () => {
    stubFetch(oldFeed)
    const host = await mountApp()
    await click(title(host, 'Role Located'))
    expect(host.textContent).toContain('Breakdown not available for this job yet')
  })
})
