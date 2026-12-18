// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const HOUR = 3600 * 1000

function makeJobs(n, prefix) {
  return Array.from({ length: n }, (_, i) => ({
    external_id: `${prefix}-${i}`,
    title: `Data Engineer ${prefix} ${i}`,
    company: `Company ${prefix} ${i % 5}`,
    location: 'Remote',
    is_remote: 1,
    description: 'Python SQL Spark pipelines.',
    url: `https://example.com/${prefix}/${i}`,
    ats: 'greenhouse',
    relevance_score: 0.8,
    matched_skills: ['python'],
    posted_at: new Date().toISOString(),
    first_seen_at: new Date().toISOString(),
    effective_date: new Date().toISOString(),
    is_active: 1,
  }))
}

function feed(n, prefix, ageMs) {
  return {
    jobs: makeJobs(n, prefix),
    total_active: n,
    stats: { total_jobs: n },
    exported_at: new Date(Date.now() - ageMs).toISOString(),
  }
}

function stubFetch({ staticFeed, liveFeed }) {
  const reply = (body, ok = true, status = 200) =>
    Promise.resolve({ ok, status, json: () => Promise.resolve(body), headers: new Headers(), blob: () => Promise.resolve(new Blob()) })
  globalThis.fetch = vi.fn((url) => {
    const u = String(url)
    if (u.includes('api-data.json')) return staticFeed ? reply(staticFeed) : reply({}, false, 404)
    if (u.endsWith('/api/data')) return liveFeed ? reply(liveFeed) : reply({}, false, 503)
    return reply({}, false, 404)
  })
}

async function mountApp() {
  vi.resetModules()
  const { default: App } = await import('./App.jsx')
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  await act(async () => { root.render(React.createElement(App)) })
  // Let the fetch promises settle and state updates flush.
  for (let i = 0; i < 10; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 10)) })
  }
  return { host, unmount: () => act(async () => root.unmount()) }
}

describe('dashboard feed choice (App with stubbed fetch)', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    vi.spyOn(console, 'log').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
  })
  afterEach(() => {
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    document.body.innerHTML = ''
  })

  it('keeps the bigger snapshot when the live server is newer but smaller', async () => {
    stubFetch({ staticFeed: feed(40, 'static', 1 * HOUR), liveFeed: feed(12, 'live', 1000) })
    const { host, unmount } = await mountApp()
    const header = host.querySelector('nav')
    expect(header).not.toBeNull()
    expect(header.textContent).toContain('Static')
    expect(header.textContent).not.toContain('Live')
    expect(header.textContent).toContain('1h ago')
    expect(host.textContent).toContain('Data Engineer static')
    expect(host.textContent).not.toContain('Data Engineer live')
    await unmount()
  })

  it('uses live data when it is newer and not smaller', async () => {
    stubFetch({ staticFeed: feed(12, 'static', 2 * HOUR), liveFeed: feed(40, 'live', 1000) })
    const { host, unmount } = await mountApp()
    const header = host.querySelector('nav')
    expect(header.textContent).toContain('Live')
    expect(host.textContent).toContain('Data Engineer live')
    await unmount()
  })

  it('warns when the data is older than three hours', async () => {
    stubFetch({ staticFeed: feed(40, 'static', 7 * HOUR), liveFeed: null })
    const { host, unmount } = await mountApp()
    const header = host.querySelector('nav')
    expect(header.textContent).toContain('Static')
    expect(header.textContent).toContain('old data')
    expect(header.textContent).toContain('7h ago')
    await unmount()
  })

  it('does not warn about fresh data', async () => {
    stubFetch({ staticFeed: feed(40, 'static', 20 * 60 * 1000), liveFeed: null })
    const { host, unmount } = await mountApp()
    const header = host.querySelector('nav')
    expect(header.textContent).toContain('20m ago')
    expect(header.textContent).not.toContain('old data')
    await unmount()
  })

  it('shows live data when there is no snapshot file', async () => {
    stubFetch({ staticFeed: null, liveFeed: feed(15, 'live', 1000) })
    const { host, unmount } = await mountApp()
    expect(host.querySelector('nav').textContent).toContain('Live')
    expect(host.textContent).toContain('Data Engineer live')
    await unmount()
  })
})
