// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const LS_KEY = 'jobscout_apps'
const NOW = new Date().toISOString()

// The public feed has no tracker fields. Jobs score the same, so only the
// status can change their order.
const job = (key, extra = {}) => ({
  external_id: `job-${key}`,
  content_hash: `hash-${key}`,
  title: `Data Engineer ${key}`,
  company: `Company ${key}`,
  location: 'Remote',
  is_remote: 1,
  description: 'Python SQL pipelines.',
  url: `https://example.com/${key}`,
  ats: 'greenhouse',
  relevance_score: 0.8,
  matched_skills: ['python'],
  posted_at: NOW,
  first_seen_at: NOW,
  effective_date: NOW,
  is_active: 1,
  ...extra,
})

const THREE = () => [job('alpha'), job('beta'), job('gamma')]

const row = (id, status, extra = {}) => ({
  external_id: id,
  title: `Role ${id}`,
  company: 'Acme Labs',
  status,
  saved_at: '2026-03-01T00:00:00.000Z',
  applied_at: null,
  updated_at: '2026-03-10T12:00:00.000Z',
  ...extra,
})

let jobs
// What the owner-only routes answer: 200 with these rows, or a refusal.
let ownerStatus
let listRows
let seen

function stubFetch() {
  const reply = (body, status = 200) =>
    Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })
  globalThis.fetch = vi.fn((url, init = {}) => {
    const u = String(url)
    const method = init.method || 'GET'
    const body = init.body ? JSON.parse(init.body) : null
    seen.push({ url: u, method, headers: init.headers || {}, body })
    if (u.includes('api-data.json')) {
      return reply({ jobs, total_active: jobs.length, stats: { total_jobs: jobs.length }, exported_at: NOW })
    }
    if (u.endsWith('/api/data')) return reply({}, 503)
    if (u.includes('/api/applications') || u.endsWith('/api/profile')) {
      if (ownerStatus !== 200) return reply({ error: 'unauthorized' }, ownerStatus)
      if (u.endsWith('/api/profile')) return reply({}, 404)
      if (method === 'GET') return reply({ applications: listRows })
      return reply({ status: 'saved', inserted: 0, updated: 0 })
    }
    return reply({}, 404)
  })
}

const seedLocal = (...rows) =>
  window.localStorage.setItem(LS_KEY, JSON.stringify(Object.fromEntries(rows.map((r) => [r.external_id, r]))))
const stored = () => JSON.parse(window.localStorage.getItem(LS_KEY) || '{}')

async function settle() {
  for (let i = 0; i < 10; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 10)) })
  }
}

async function mountApp() {
  vi.resetModules()
  const { default: App } = await import('./App.jsx')
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  await act(async () => { root.render(React.createElement(App)) })
  await settle()
  return { host, unmount: () => act(async () => root.unmount()) }
}

const STATUS_LABELS = ['Save', 'Applied', 'Interview', 'Offer', 'Pass']

/** What a job's card shows: the status pill (or null), dimming, and the element. */
function card(host, key) {
  const title = [...host.querySelectorAll('.job-card-top span')].find((el) => el.textContent === `Data Engineer ${key}`)
  expect(title, `card for ${key}`).toBeTruthy()
  let box = title
  while (box.style.opacity === '') box = box.parentElement
  const pill = [...title.parentElement.children].map((el) => el.textContent).find((x) => STATUS_LABELS.includes(x))
  return { title, box, pill: pill || null, dimmed: box.style.opacity === '0.45' }
}

/** The job keys in the order their cards are listed. */
const order = (host) =>
  [...host.querySelectorAll('.job-card-top')].map((el) => /Data Engineer ([a-z0-9]+?)(?=Applied|Interview|Offer|Pass|Data|$)/.exec(el.textContent)[1])

async function openCardAndClick(host, key, label) {
  await act(async () => { card(host, key).title.click() })
  const btn = [...card(host, key).box.querySelectorAll('button')].find((b) => b.textContent.trim() === label)
  expect(btn, `button ${label}`).toBeTruthy()
  await act(async () => { btn.click() })
  await settle()
}

describe('job status comes from the owner\'s applications (App with stubbed fetch)', () => {
  beforeEach(() => {
    jobs = THREE()
    ownerStatus = 200
    listRows = []
    seen = []
    window.localStorage.clear()
    window.localStorage.setItem('vault_token', 'saved-owner-token')
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    vi.spyOn(console, 'log').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    stubFetch()
  })
  afterEach(() => {
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    document.body.innerHTML = ''
    window.localStorage.clear()
  })

  it.each([
    ['applied', 'Applied', true],
    ['interview', 'Interview', true],
    ['offer', 'Offer', true],
    ['rejected', 'Pass', false],
    ['saved', null, false],
  ])('a job the browser holds as %s shows pill %s, dimmed: %s', async (status, pill, dimmed) => {
    seedLocal(row('job-alpha', status))
    const { host, unmount } = await mountApp()
    expect(card(host, 'alpha').pill).toBe(pill)
    expect(card(host, 'alpha').dimmed).toBe(dimmed)
    expect(card(host, 'beta').pill).toBeNull()
    expect(card(host, 'beta').dimmed).toBe(false)
    // Jobs in process are listed after the fresh ones.
    expect(order(host)).toEqual(dimmed ? ['beta', 'gamma', 'alpha'] : ['alpha', 'beta', 'gamma'])
    await unmount()
  })

  it('finds a republished posting, under a new external_id, by its content_hash', async () => {
    seedLocal(row('the-old-posting-id', 'interview', { content_hash: 'hash-alpha' }))
    const { host, unmount } = await mountApp()
    expect(card(host, 'alpha').pill).toBe('Interview')
    expect(card(host, 'alpha').dimmed).toBe(true)
    expect(order(host)).toEqual(['beta', 'gamma', 'alpha'])
    await unmount()
  })

  it('takes the strongest status when several rows match one job', async () => {
    seedLocal(
      row('job-alpha', 'saved'),
      row('old-1', 'rejected', { content_hash: 'hash-alpha' }),
      row('old-2', 'offer', { content_hash: 'hash-alpha' }),
      row('old-3', 'applied', { content_hash: 'hash-alpha' }),
    )
    const { host, unmount } = await mountApp()
    expect(card(host, 'alpha').pill).toBe('Offer')
    await unmount()
  })

  it('shows the status the token protected server list holds', async () => {
    listRows = [row('job-beta', 'offer')]
    const { host, unmount } = await mountApp()
    expect(card(host, 'beta').pill).toBe('Offer')
    expect(card(host, 'beta').dimmed).toBe(true)
    expect(order(host)).toEqual(['alpha', 'gamma', 'beta'])
    await unmount()
  })

  it('does not mark a job because an old cached feed still carries a status', async () => {
    jobs = [
      job('alpha', { application_status: 'applied', application_applied_at: NOW }),
      job('beta', { application_status: 'offer' }),
      job('gamma'),
    ]
    const { host, unmount } = await mountApp()
    for (const key of ['alpha', 'beta', 'gamma']) {
      expect(card(host, key).pill).toBeNull()
      expect(card(host, key).dimmed).toBe(false)
    }
    expect(order(host)).toEqual(['alpha', 'beta', 'gamma'])
    await unmount()
  })

  it.each([
    ['no token', null],
    ['a token the server refuses', 'wrong-token'],
  ])('still shows statuses from the browser with %s (the list answers 401)', async (_name, token) => {
    window.localStorage.removeItem('vault_token')
    if (token) window.localStorage.setItem('vault_token', token)
    ownerStatus = 401
    seedLocal(row('job-alpha', 'applied'))
    const { host, unmount } = await mountApp()
    expect(seen.some((c) => c.method === 'GET' && c.url.endsWith('/api/applications'))).toBe(true)
    expect(card(host, 'alpha').pill).toBe('Applied')
    expect(card(host, 'alpha').dimmed).toBe(true)
    await unmount()
  })

  it('keeps the content_hash on a row saved from a card', async () => {
    const { host, unmount } = await mountApp()
    await openCardAndClick(host, 'alpha', 'Interview')
    expect(stored()['job-alpha']).toMatchObject({ status: 'interview', content_hash: 'hash-alpha' })
    expect(card(host, 'alpha').pill).toBe('Interview')
    await unmount()
  })

  it('keeps the content_hash when a newer server row without one is merged in', async () => {
    seedLocal(row('job-alpha', 'saved', { content_hash: 'hash-alpha' }))
    listRows = [row('job-alpha', 'applied', { content_hash: null, updated_at: '2026-04-01T00:00:00+00:00' })]
    const { unmount } = await mountApp()
    expect(stored()['job-alpha']).toMatchObject({ status: 'applied', content_hash: 'hash-alpha' })
    await unmount()
  })

  it('marks the card as soon as the server accepts the Applied button', async () => {
    const { host, unmount } = await mountApp()
    await openCardAndClick(host, 'alpha', 'Applied')
    expect(card(host, 'alpha').pill).toBe('Applied')
    expect(card(host, 'alpha').dimmed).toBe(true)
    expect(stored()['job-alpha']).toMatchObject({ status: 'applied', content_hash: 'hash-alpha' })
    expect(stored()['job-alpha'].applied_at).toBeTruthy()
    // One write to the server, not two.
    expect(seen.filter((c) => c.method === 'POST' && c.url.endsWith('/api/applications'))).toHaveLength(1)
    await unmount()
  })

  it('leaves the server row the newer one after the Applied button, so its notes survive', async () => {
    // A server that stamps the row when the request reaches it, with time on
    // the wire both ways.
    const plain = globalThis.fetch
    const wire = () => new Promise((r) => setTimeout(r, 10))
    globalThis.fetch = vi.fn(async (url, init = {}) => {
      if (String(url).endsWith('/api/applications') && init.method === 'POST') {
        await wire()
        listRows = [{ ...JSON.parse(init.body), notes: 'written on another device', updated_at: new Date().toISOString() }]
        await wire()
      }
      return plain(url, init)
    })
    const first = await mountApp()
    await openCardAndClick(first.host, 'alpha', 'Applied')
    await first.unmount()
    document.body.innerHTML = ''

    seen = []
    const second = await mountApp()
    expect(seen.filter((c) => c.url.endsWith('/api/applications/import'))).toHaveLength(0)
    expect(stored()['job-alpha']).toMatchObject({ notes: 'written on another device', content_hash: 'hash-alpha' })
    await second.unmount()
  })

  it('leaves the card alone when the server refuses the Applied button', async () => {
    const { host, unmount } = await mountApp()
    ownerStatus = 401
    await openCardAndClick(host, 'alpha', 'Applied')
    expect(card(host, 'alpha').pill).toBeNull()
    expect(stored()['job-alpha']).toBeUndefined()
    await unmount()
  })

  it('keeps the extra cards from Load More on screen when a job is marked', async () => {
    jobs = Array.from({ length: 65 }, (_, i) => job(`n${i}`))
    const { host, unmount } = await mountApp()
    const cards = () => host.querySelectorAll('.job-card-top').length
    expect(cards()).toBe(60)
    const more = [...host.querySelectorAll('button')].find((b) => b.textContent.startsWith('Load More'))
    await act(async () => { more.click() })
    expect(cards()).toBe(65)
    await openCardAndClick(host, 'n62', 'Applied')
    expect(cards()).toBe(65)
    expect(card(host, 'n62').dimmed).toBe(true)
    await unmount()
  })
})
