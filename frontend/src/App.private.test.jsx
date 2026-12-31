// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const NOW = new Date().toISOString()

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

// A title-only posting: its score is far below the public feed's line.
const PRIVATE = job('secret', { company: 'Private Firm', ats: 'eightfold', relevance_score: 0.05 })

let privateStatus
let privateJobs
let seen

function stubFetch() {
  const reply = (body, status = 200) =>
    Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })
  globalThis.fetch = vi.fn((url, init = {}) => {
    const u = String(url)
    const method = init.method || 'GET'
    seen.push({ url: u, method, headers: init.headers || {}, body: init.body ? JSON.parse(init.body) : null })
    const feed = [job('alpha'), job('beta')]
    if (u.includes('api-data.json')) {
      return reply({ jobs: feed, total_active: 2, stats: { total_jobs: 2 }, exported_at: NOW })
    }
    if (u.endsWith('/api/data')) return reply({}, 503)
    if (u.endsWith('/api/private/jobs')) {
      if (privateStatus !== 200) return reply({ error: 'unauthorized' }, privateStatus)
      return reply({ jobs: privateJobs, total: privateJobs.length, score_rubric: [] })
    }
    if (u.endsWith('/api/applications')) {
      return reply(method === 'GET' ? { applications: [] } : { status: 'saved' })
    }
    return reply({}, 404)
  })
}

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

const titles = (host) =>
  [...host.querySelectorAll('.job-card-top span')].map((el) => el.textContent).filter((x) => x.startsWith('Data Engineer '))
const cardOf = (host, key) =>
  [...host.querySelectorAll('.job-card-top')].find((el) => el.textContent.includes(`Data Engineer ${key}`))
const asked = () => seen.filter((c) => c.url.endsWith('/api/private/jobs'))

describe('the owner\'s private postings (App with stubbed fetch)', () => {
  beforeEach(() => {
    seen = []
    privateStatus = 200
    privateJobs = [PRIVATE]
    window.localStorage.clear()
    window.localStorage.setItem('vault_token', 'saved-owner-token')
    for (const name of ['VITE_SUPABASE_URL', 'VITE_SUPABASE_ANON_KEY', 'VITE_API_URL', 'VITE_RENDER_URL', 'VITE_STATIC_MODE']) {
      vi.stubEnv(name, '')
    }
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

  it('asks with the saved token and lists them with a "Private" mark', async () => {
    const { host, unmount } = await mountApp()
    expect(asked().length).toBeGreaterThan(0)
    for (const call of asked()) expect(call.headers.Authorization).toBe('Bearer saved-owner-token')
    expect(titles(host).sort()).toEqual(['Data Engineer alpha', 'Data Engineer beta', 'Data Engineer secret'])
    expect(cardOf(host, 'secret').textContent).toContain('Private')
    expect(cardOf(host, 'alpha').textContent).not.toContain('Private')
    await unmount()
  })

  it('lists a posting once when an older public file still carries it', async () => {
    privateJobs = [{ ...job('beta'), relevance_score: 0.8 }]
    const { host, unmount } = await mountApp()
    expect(titles(host).sort()).toEqual(['Data Engineer alpha', 'Data Engineer beta'])
    expect(cardOf(host, 'beta').textContent).toContain('Private')
    await unmount()
  })

  it('tracks a private job like any other', async () => {
    const { host, unmount } = await mountApp()
    const title = () => [...cardOf(host, 'secret').querySelectorAll('span')].find((el) => el.textContent === 'Data Engineer secret')
    await act(async () => { title().click() })
    const card = () => title().closest('.job-card-top').parentElement
    const button = [...card().querySelectorAll('button')].find((b) => b.textContent.trim() === 'Applied')
    await act(async () => { button.click() })
    await settle()
    const post = seen.find((c) => c.url.endsWith('/api/applications') && c.method === 'POST')
    expect(post.body).toMatchObject({ external_id: 'job-secret', company: 'Private Firm', status: 'applied' })
    expect(cardOf(host, 'secret').textContent).toContain('Applied')
    await unmount()
  })

  it('without a token asks nothing and shows only the public feed', async () => {
    window.localStorage.removeItem('vault_token')
    const { host, unmount } = await mountApp()
    expect(asked()).toEqual([])
    expect(titles(host).sort()).toEqual(['Data Engineer alpha', 'Data Engineer beta'])
    expect(host.textContent).not.toContain('Private')
    await unmount()
  })

  it('a refused token leaves the page working with the public feed', async () => {
    privateStatus = 401
    const { host, unmount } = await mountApp()
    expect(asked().length).toBeGreaterThan(0)
    expect(titles(host).sort()).toEqual(['Data Engineer alpha', 'Data Engineer beta'])
    expect(host.textContent).not.toContain('Private')
    await unmount()
  })
})
