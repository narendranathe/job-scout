// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const LS_KEY = 'jobscout_apps'

const feed = {
  jobs: [{
    external_id: 'feed-job-1',
    title: 'Data Engineer Zeta',
    company: 'Acme',
    location: 'Remote',
    is_remote: 1,
    description: 'Python SQL pipelines.',
    url: 'https://example.com/zeta',
    ats: 'greenhouse',
    relevance_score: 0.8,
    matched_skills: ['python'],
    posted_at: new Date().toISOString(),
    first_seen_at: new Date().toISOString(),
    effective_date: new Date().toISOString(),
    is_active: 1,
  }],
  total_active: 1,
  stats: { total_jobs: 1 },
  exported_at: new Date().toISOString(),
}

const row = (id, extra = {}) => ({
  external_id: id,
  title: `Role ${id}`,
  company: 'Acme Labs',
  url: `https://example.com/${id}`,
  status: 'saved',
  relevance_score: 0.5,
  salary_min: 0,
  salary_max: 0,
  location: 'Remote',
  notes: '',
  saved_at: '2026-03-01T00:00:00.000Z',
  applied_at: null,
  updated_at: '2026-03-10T12:00:00.000Z',
  ...extra,
})

// What the stubbed API answers, and what it was asked.
let listReply
let importReply
let seen

function stubFetch() {
  const reply = (body, status = 200) =>
    Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })
  globalThis.fetch = vi.fn((url, init = {}) => {
    const u = String(url)
    const method = init.method || 'GET'
    const body = init.body ? JSON.parse(init.body) : null
    seen.push({ url: u, method, headers: init.headers || {}, body })
    if (u.includes('api-data.json')) return reply(feed)
    if (u.endsWith('/api/data')) return reply({}, 503)
    if (u.endsWith('/api/applications/import') && method === 'POST') {
      if (importReply.throws) return Promise.reject(new Error('network down'))
      if (importReply.status !== 200) return reply({ error: 'import failed' }, importReply.status)
      const n = body.applications.length
      return reply({ inserted: n, updated: 0, skipped: 0, errors: [] })
    }
    if (u.endsWith('/api/applications') && method === 'GET') {
      if (listReply.throws) return Promise.reject(new Error('network down'))
      return listReply.status === 200
        ? reply({ applications: listReply.rows })
        : reply({ error: 'refused' }, listReply.status)
    }
    return reply({}, 404)
  })
}

const imports = () => seen.filter((c) => c.method === 'POST' && c.url.endsWith('/api/applications/import'))
const lists = () => seen.filter((c) => c.method === 'GET' && c.url.endsWith('/api/applications'))
const stored = () => JSON.parse(window.localStorage.getItem(LS_KEY) || '{}')
const seedLocal = (...rows) => window.localStorage.setItem(LS_KEY, JSON.stringify(Object.fromEntries(rows.map((r) => [r.external_id, r]))))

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

// The message itself, without the close button's text.
const alertText = (host) => host.querySelector('[role="alert"] span')?.textContent || ''

describe('the tracker restores itself to a reset server (App with stubbed fetch)', () => {
  beforeEach(() => {
    listReply = { status: 200, rows: [] }
    importReply = { status: 200 }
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

  it('sends the rows the server lacks, once, and says so', async () => {
    seedLocal(row('a'), row('b'), row('c'))
    listReply.rows = [row('a')]
    const { host, unmount } = await mountApp()
    expect(imports()).toHaveLength(1)
    const sent = imports()[0]
    expect(sent.body.applications.map((r) => r.external_id).sort()).toEqual(['b', 'c'])
    expect(sent.headers.Authorization).toBe('Bearer saved-owner-token')
    expect(alertText(host)).toBe('Restored 2 saved jobs to the server.')
    await unmount()
  })

  it('uses the singular for one job', async () => {
    seedLocal(row('a'))
    const { host, unmount } = await mountApp()
    expect(imports()).toHaveLength(1)
    expect(alertText(host)).toBe('Restored 1 saved job to the server.')
    await unmount()
  })

  it('sends nothing when the server already has every row', async () => {
    seedLocal(row('a'), row('b'))
    listReply.rows = [row('a'), row('b')]
    const { host, unmount } = await mountApp()
    expect(imports()).toHaveLength(0)
    expect(host.querySelector('[role="alert"]')).toBeNull()
    await unmount()
  })

  it('sends nothing when there are no local rows', async () => {
    listReply.rows = [row('a')]
    const { unmount } = await mountApp()
    expect(imports()).toHaveLength(0)
    // The server row still lands in the browser.
    expect(Object.keys(stored())).toEqual(['a'])
    await unmount()
  })

  it.each([401, 403, 500])('sends nothing after the list call answers %i', async (status) => {
    seedLocal(row('a'), row('b'))
    listReply = { status, rows: [] }
    const { host, unmount } = await mountApp()
    expect(lists().length).toBeGreaterThan(0)
    expect(imports()).toHaveLength(0)
    expect(host.querySelector('[role="alert"]')).toBeNull()
    expect(Object.keys(stored()).sort()).toEqual(['a', 'b'])
    await unmount()
  })

  it('sends nothing when the list call cannot reach the server', async () => {
    seedLocal(row('a'))
    listReply = { throws: true }
    const { unmount } = await mountApp()
    expect(imports()).toHaveLength(0)
    await unmount()
  })

  it('sends nothing in static mode, where there is no API', async () => {
    vi.stubEnv('VITE_STATIC_MODE', '1')
    seedLocal(row('a'))
    const { unmount } = await mountApp()
    expect(lists()).toHaveLength(0)
    expect(imports()).toHaveLength(0)
    await unmount()
  })

  it('sends only once even though the list is read more than once', async () => {
    seedLocal(row('a'), row('b'))
    const { unmount } = await mountApp()
    // The tracker and the pipeline both read the list on start.
    expect(lists().length).toBeGreaterThanOrEqual(2)
    expect(imports()).toHaveLength(1)
    await unmount()
  })

  it('keeps a newer local row when the server holds an older one, and sends it back', async () => {
    seedLocal(row('a', { notes: 'edited here', status: 'applied', updated_at: '2026-03-12T00:00:00.000Z' }))
    listReply.rows = [row('a', { notes: 'stale copy', status: 'saved', updated_at: '2026-03-02T00:00:00.000Z' })]
    const { unmount } = await mountApp()
    expect(stored().a.notes).toBe('edited here')
    expect(stored().a.status).toBe('applied')
    expect(imports()).toHaveLength(1)
    expect(imports()[0].body.applications[0].notes).toBe('edited here')
    await unmount()
  })

  it('takes a newer server row over an older local row and sends nothing', async () => {
    seedLocal(row('a', { notes: 'old local', updated_at: '2026-03-02T00:00:00.000Z' }))
    listReply.rows = [row('a', { notes: 'newer on server', updated_at: '2026-03-12T00:00:00.000Z' })]
    const { unmount } = await mountApp()
    expect(stored().a.notes).toBe('newer on server')
    expect(imports()).toHaveLength(0)
    await unmount()
  })

  it('shows the failure notice when the import is refused and keeps the local rows', async () => {
    seedLocal(row('a'), row('b'))
    importReply = { status: 500 }
    const { host, unmount } = await mountApp()
    expect(imports()).toHaveLength(1)
    expect(alertText(host)).toMatch(/Could not restore your saved jobs to the server/)
    expect(alertText(host)).toMatch(/500/)
    expect(Object.keys(stored()).sort()).toEqual(['a', 'b'])
    await unmount()
  })

  it('shows the failure notice when the import cannot reach the server', async () => {
    seedLocal(row('a'))
    importReply = { throws: true }
    const { host, unmount } = await mountApp()
    expect(alertText(host)).toMatch(/Could not restore your saved jobs to the server/)
    expect(alertText(host)).toMatch(/Could not reach the API/)
    expect(Object.keys(stored())).toEqual(['a'])
    expect(imports()).toHaveLength(1)
    await unmount()
  })

  it('does not try again on its own after a failure', async () => {
    seedLocal(row('a'))
    importReply = { status: 500 }
    const { unmount } = await mountApp()
    await settle()
    await settle()
    expect(imports()).toHaveLength(1)
    await unmount()
  })
})
