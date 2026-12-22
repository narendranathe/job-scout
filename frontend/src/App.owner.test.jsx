// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const feed = {
  jobs: [{
    external_id: 'workday-acme-/job/Austin-TX/Engineer_R-1',
    title: 'Data Engineer Zeta',
    company: 'Acme',
    location: 'Remote',
    is_remote: 1,
    description: 'Python SQL pipelines.',
    url: 'https://example.com/zeta',
    ats: 'workday',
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

// What the API answers for the owner-only routes in each test.
let ownerStatus = 200
const seen = []

function stubFetch() {
  const reply = (body, status = 200) =>
    Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })
  globalThis.fetch = vi.fn((url, init = {}) => {
    const u = String(url)
    seen.push({ url: u, method: init.method || 'GET', headers: init.headers || {} })
    if (u.includes('api-data.json')) return reply(feed)
    if (u.endsWith('/api/data')) return reply({}, 503)
    if (u.includes('/api/applications')) {
      return ownerStatus === 200 ? reply({ status: 'saved', applications: [] }) : reply({ error: 'unauthorized' }, ownerStatus)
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

async function openCardAndClick(host, label) {
  const title = [...host.querySelectorAll('*')].find((el) => el.children.length === 0 && el.textContent.includes('Data Engineer Zeta'))
  expect(title).toBeTruthy()
  await act(async () => { title.click() })
  const btn = [...host.querySelectorAll('button')].find((b) => b.textContent.trim() === label)
  expect(btn).toBeTruthy()
  await act(async () => { btn.click() })
  await settle()
}

describe('owner-only calls from the dashboard (App with stubbed fetch)', () => {
  beforeEach(() => {
    ownerStatus = 200
    seen.length = 0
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

  it('sends the token on the tracker list calls', async () => {
    const { unmount } = await mountApp()
    const lists = seen.filter((c) => c.url.endsWith('/api/applications') && c.method === 'GET')
    expect(lists.length).toBeGreaterThan(0)
    for (const c of lists) expect(c.headers.Authorization).toBe('Bearer saved-owner-token')
    await unmount()
  })

  it('sends the token when a job is saved, with no message while it works', async () => {
    const { host, unmount } = await mountApp()
    await openCardAndClick(host, 'Applied')
    const post = seen.find((c) => c.url.endsWith('/api/applications') && c.method === 'POST')
    expect(post).toBeTruthy()
    expect(post.headers.Authorization).toBe('Bearer saved-owner-token')
    expect(host.querySelector('[role="alert"]')).toBeNull()
    await unmount()
  })

  it('shows a visible message when the server refuses a save with 403', async () => {
    ownerStatus = 403
    const { host, unmount } = await mountApp()
    await openCardAndClick(host, 'Applied')
    const alert = host.querySelector('[role="alert"]')
    expect(alert).not.toBeNull()
    expect(alert.textContent).toMatch(/Could not mark the job as applied/)
    expect(alert.textContent).toMatch(/sign-in with the owner account is needed/i)
    await unmount()
  })

  it('shows the same message for a 401 when a status is saved', async () => {
    const { host, unmount } = await mountApp()
    ownerStatus = 401
    await openCardAndClick(host, 'Save')
    const alert = host.querySelector('[role="alert"]')
    expect(alert).not.toBeNull()
    expect(alert.textContent).toMatch(/Could not save the job/)
    expect(alert.textContent).toMatch(/owner account/i)
    await unmount()
  })

  it('the message can be closed', async () => {
    ownerStatus = 403
    const { host, unmount } = await mountApp()
    await openCardAndClick(host, 'Applied')
    const close = host.querySelector('[role="alert"] button')
    await act(async () => { close.click() })
    expect(host.querySelector('[role="alert"]')).toBeNull()
    await unmount()
  })
})
