// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { Simulate } from 'react-dom/test-utils'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const MIN = 60 * 1000
const HOUR = 60 * MIN
const DAY = 24 * HOUR
const LAST_KEY = 'jobscout_visit_last'
const PREV_KEY = 'jobscout_visit_prev'

const iso = (ms) => new Date(ms).toISOString()

// One job. `seen` is when JobScout first saw it; `posted` is the date the
// employer gave. Both are offsets back from now, in milliseconds.
function job(id, title, { seen, posted = seen, remote = true, now = Date.now() }) {
  return {
    external_id: id,
    title,
    company: `Company ${id}`,
    location: remote ? 'Remote' : 'Austin, TX',
    is_remote: remote ? 1 : 0,
    description: 'Python SQL Spark pipelines.',
    url: `https://example.com/${id}`,
    ats: 'greenhouse',
    relevance_score: 0.8,
    matched_skills: ['python'],
    posted_at: iso(now - posted),
    first_seen_at: iso(now - seen),
    effective_date: iso(now - posted),
    is_active: 1,
  }
}

function feedOf(jobs) {
  return { jobs, total_active: jobs.length, stats: { total_jobs: jobs.length }, exported_at: new Date().toISOString() }
}

// Five jobs. With a baseline 3 hours back, the two "New" ones are new.
function standardFeed() {
  return feedOf([
    job('n1', 'Role New Alpha', { seen: 1 * HOUR, posted: 1 * HOUR, remote: true }),
    job('n2', 'Role New Beta', { seen: 2 * HOUR, posted: 2 * HOUR, remote: false }),
    job('o1', 'Role Old Alpha', { seen: 10 * HOUR, posted: 3 * DAY, remote: true }),
    job('o2', 'Role Old Beta', { seen: 11 * HOUR, posted: 4 * DAY, remote: false }),
    job('o3', 'Role Old Gamma', { seen: 12 * HOUR, posted: 5 * DAY, remote: true }),
  ])
}

let currentFeed

function stubFetch() {
  const reply = (body, status = 200) =>
    Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })
  globalThis.fetch = vi.fn((url) => {
    const u = String(url)
    if (u.includes('api-data.json')) return reply(currentFeed)
    if (u.endsWith('/api/data')) return reply({}, 503)
    return reply({}, 404)
  })
}

async function settle() {
  for (let i = 0; i < 10; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 10)) })
  }
}

// Every mounted app, so a test that fails early cannot leave one listening.
const mounted = []

async function mountApp() {
  vi.resetModules()
  const { default: App } = await import('./App.jsx')
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  let open = true
  const unmount = async () => {
    if (!open) return
    open = false
    await act(async () => root.unmount())
  }
  mounted.push(unmount)
  await act(async () => { root.render(React.createElement(App)) })
  await settle()
  return { host, unmount }
}

async function unmountAll() {
  while (mounted.length) await mounted.pop()()
}

const buttons = (host) => [...host.querySelectorAll('button')]
const chip = (host) => buttons(host).find((b) => b.textContent.trim().startsWith('New since last visit'))
const button = (host, label) => buttons(host).find((b) => b.textContent.trim() === label)
const filtersButton = (host) => buttons(host).find((b) => b.textContent.trim().startsWith('Filters'))
const click = async (el) => { await act(async () => { el.click() }); await settle() }
const shows = (host, title) => host.textContent.includes(title)
const counter = (host) => host.textContent.match(/(\d+) of (\d+)/)?.[0]

// A baseline 3 hours back: a new visit now, with that moment as the baseline.
const seedBaseline = (ago = 3 * HOUR) => window.localStorage.setItem(LAST_KEY, String(Date.now() - ago))

describe('New since last visit chip (App with stubbed fetch)', () => {
  beforeEach(() => {
    window.localStorage.clear()
    window.history.replaceState(null, '', '/')
    currentFeed = standardFeed()
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    vi.spyOn(console, 'log').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    stubFetch()
  })
  afterEach(async () => {
    await unmountAll()
    vi.useRealTimers()
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    document.body.innerHTML = ''
    window.localStorage.clear()
  })

  it('shows the number of jobs first seen since the last visit', async () => {
    seedBaseline()
    const { host, unmount } = await mountApp()
    const c = chip(host)
    expect(c).toBeTruthy()
    expect(c.textContent.trim()).toBe('New since last visit (2)')
    expect(c.getAttribute('aria-pressed')).toBe('false')
    expect(counter(host)).toBe('5 of 5')
    await unmount()
  })

  it('has no chip on the very first visit, and starts the baseline', async () => {
    const before = Date.now()
    const { host, unmount } = await mountApp()
    expect(shows(host, 'Role New Alpha')).toBe(true)
    expect(chip(host)).toBeUndefined()
    expect(Number(window.localStorage.getItem(LAST_KEY))).toBeGreaterThanOrEqual(before)
    expect(window.localStorage.getItem(PREV_KEY)).toBeNull()
    await unmount()
  })

  it('has no chip when nothing is new', async () => {
    // Baseline after every job was first seen.
    seedBaseline(10 * MIN)
    window.localStorage.setItem(PREV_KEY, String(Date.now() - 20 * MIN))
    const { host, unmount } = await mountApp()
    expect(shows(host, 'Role New Alpha')).toBe(true)
    expect(chip(host)).toBeUndefined()
    await unmount()
  })

  it('a reload inside the same visit keeps the earlier baseline', async () => {
    const baseline = Date.now() - 3 * HOUR
    window.localStorage.setItem(LAST_KEY, String(Date.now() - 5 * MIN))
    window.localStorage.setItem(PREV_KEY, String(baseline))
    const { host, unmount } = await mountApp()
    expect(chip(host).textContent.trim()).toBe('New since last visit (2)')
    expect(window.localStorage.getItem(PREV_KEY)).toBe(String(baseline))
    await unmount()
  })

  it('a new visit uses the end of the previous one as the baseline', async () => {
    seedBaseline(3 * HOUR)
    const lastBefore = window.localStorage.getItem(LAST_KEY)
    const { unmount } = await mountApp()
    expect(window.localStorage.getItem(PREV_KEY)).toBe(lastBefore)
    expect(Number(window.localStorage.getItem(LAST_KEY))).toBeGreaterThan(Number(lastBefore))
    await unmount()
  })

  it('turning it on lists only the new jobs; the Filters counter and Clear include it', async () => {
    seedBaseline()
    const { host, unmount } = await mountApp()
    expect(filtersButton(host).textContent.trim()).toBe('Filters')
    expect(button(host, 'Clear')).toBeUndefined()

    await click(chip(host))

    expect(chip(host).getAttribute('aria-pressed')).toBe('true')
    expect(shows(host, 'Role New Alpha')).toBe(true)
    expect(shows(host, 'Role New Beta')).toBe(true)
    expect(shows(host, 'Role Old Alpha')).toBe(false)
    expect(shows(host, 'Role Old Beta')).toBe(false)
    expect(shows(host, 'Role Old Gamma')).toBe(false)
    expect(counter(host)).toBe('2 of 5')
    expect(filtersButton(host).textContent.trim()).toBe('Filters (1)')
    expect(button(host, 'Clear')).toBeTruthy()

    await click(button(host, 'Clear'))

    expect(chip(host).getAttribute('aria-pressed')).toBe('false')
    expect(shows(host, 'Role Old Alpha')).toBe(true)
    expect(counter(host)).toBe('5 of 5')
    expect(filtersButton(host).textContent.trim()).toBe('Filters')
    expect(button(host, 'Clear')).toBeUndefined()
    await unmount()
  })

  it('turning it off again brings every job back', async () => {
    seedBaseline()
    const { host, unmount } = await mountApp()
    await click(chip(host))
    await click(chip(host))
    expect(chip(host).getAttribute('aria-pressed')).toBe('false')
    expect(counter(host)).toBe('5 of 5')
    await unmount()
  })

  it('counts alongside other filters in the Filters counter', async () => {
    seedBaseline()
    const { host, unmount } = await mountApp()
    await click(chip(host))
    await click(button(host, 'Remote'))
    expect(filtersButton(host).textContent.trim()).toBe('Filters (2)')
    // Only "Role New Alpha" is both new and remote.
    expect(shows(host, 'Role New Alpha')).toBe(true)
    expect(shows(host, 'Role New Beta')).toBe(false)
    expect(counter(host)).toBe('1 of 5')

    await click(button(host, 'Clear'))
    expect(filtersButton(host).textContent.trim()).toBe('Filters')
    expect(counter(host)).toBe('5 of 5')
    await unmount()
  })

  it('the number on the chip does not move when other filters change', async () => {
    seedBaseline()
    const { host, unmount } = await mountApp()
    expect(chip(host).textContent.trim()).toBe('New since last visit (2)')
    await click(button(host, 'Remote'))
    // The remote filter hides one of the two new jobs, but the chip still says 2.
    expect(shows(host, 'Role New Beta')).toBe(false)
    expect(chip(host).textContent.trim()).toBe('New since last visit (2)')
    await unmount()
  })

  it('keeps the sort order the user picked', async () => {
    seedBaseline(6 * HOUR)
    const { host, unmount } = await mountApp()
    const sortSelect = [...host.querySelectorAll('select')].find((s) => [...s.options].some((o) => o.value === 'date'))
    await act(async () => { sortSelect.value = 'date'; Simulate.change(sortSelect, { target: sortSelect }) })
    await settle()
    await click(chip(host))
    expect(sortSelect.value).toBe('date')
    // Newest first: Beta was posted 2 hours ago, Alpha 1 hour ago.
    const text = host.textContent
    expect(text.indexOf('Role New Alpha')).toBeGreaterThan(-1)
    expect(text.indexOf('Role New Alpha')).toBeLessThan(text.indexOf('Role New Beta'))
    await unmount()
  })

  it('does not count a job the 30 day cap hides anyway', async () => {
    seedBaseline()
    currentFeed = feedOf([
      job('n1', 'Role New Alpha', { seen: 1 * HOUR, posted: 1 * HOUR }),
      // First seen after the baseline, but posted 45 days ago, so the list hides it.
      job('n2', 'Role Stale Posting', { seen: 1 * HOUR, posted: 45 * DAY }),
      job('o1', 'Role Old Alpha', { seen: 10 * HOUR, posted: 3 * DAY }),
    ])
    const { host, unmount } = await mountApp()
    expect(shows(host, 'Role Stale Posting')).toBe(false)
    expect(chip(host).textContent.trim()).toBe('New since last visit (1)')
    await click(chip(host))
    expect(counter(host)).toBe('1 of 3')
    await unmount()
  })

  it('goes back to the first page when it is turned on', async () => {
    seedBaseline()
    const jobs = []
    for (let i = 0; i < 40; i++) jobs.push(job(`old${i}`, `Old role ${i}`, { seen: 20 * HOUR, posted: 2 * DAY }))
    for (let i = 0; i < 70; i++) jobs.push(job(`new${i}`, `New role ${i}`, { seen: 1 * HOUR, posted: 1 * HOUR }))
    currentFeed = feedOf(jobs)
    const { host, unmount } = await mountApp()
    expect(host.textContent).toContain('Showing 60 of 110 jobs')
    await click(button(host, 'Load More (50 more)'))
    expect(host.textContent).toContain('Showing all 110 jobs')

    await click(chip(host))
    expect(host.textContent).toContain('Showing 60 of 70 jobs')
    await unmount()
  })

  it('does not remember the chip or any other filter between visits', async () => {
    seedBaseline()
    const first = await mountApp()
    await click(chip(first.host))
    await click(button(first.host, 'Remote'))
    const keys = Object.keys(window.localStorage)
    expect(keys.filter((k) => /filter|remote|new|only/i.test(k) && !k.startsWith('jobscout_visit'))).toEqual([])
    await first.unmount()
    document.body.innerHTML = ''

    // Another visit starts clean: no chip pressed, no filters counted.
    window.localStorage.setItem(LAST_KEY, String(Date.now() - 3 * HOUR))
    const second = await mountApp()
    expect(chip(second.host).getAttribute('aria-pressed')).toBe('false')
    expect(filtersButton(second.host).textContent.trim()).toBe('Filters')
    expect(counter(second.host)).toBe('5 of 5')
    await second.unmount()
  })

  it('works when the browser blocks the visit storage', async () => {
    const realGet = Storage.prototype.getItem
    const realSet = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function (key) {
      if (String(key).startsWith('jobscout_visit')) throw new Error('storage is blocked')
      return realGet.call(this, key)
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      if (String(key).startsWith('jobscout_visit')) throw new Error('storage is full')
      return realSet.call(this, key, value)
    })
    const { host, unmount } = await mountApp()
    expect(shows(host, 'Role New Alpha')).toBe(true)
    expect(counter(host)).toBe('5 of 5')
    expect(chip(host)).toBeUndefined()
    await unmount()
  })
})

describe('visit bookkeeping in the page (App with stubbed fetch)', () => {
  let setVisibility
  beforeEach(() => {
    window.localStorage.clear()
    window.history.replaceState(null, '', '/')
    currentFeed = standardFeed()
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    vi.spyOn(console, 'log').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    stubFetch()
    setVisibility = (state) => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
    }
    setVisibility('visible')
  })
  afterEach(async () => {
    await unmountAll()
    vi.useRealTimers()
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    delete document.visibilityState
    document.body.innerHTML = ''
    window.localStorage.clear()
  })

  const last = () => Number(window.localStorage.getItem(LAST_KEY))

  it('records activity every 60 seconds while the page is visible', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const { unmount } = await mountApp()
    const started = last()
    expect(started).toBe(Date.now())
    await act(async () => { vi.advanceTimersByTime(60 * 1000) })
    expect(last()).toBe(started + 60 * 1000)
    await act(async () => { vi.advanceTimersByTime(60 * 1000) })
    expect(last()).toBe(started + 120 * 1000)
    await unmount()
  })

  it('does not record activity from a hidden page, so a tab left open does not extend the visit', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const { unmount } = await mountApp()
    const started = last()
    setVisibility('hidden')
    await act(async () => { vi.advanceTimersByTime(10 * 60 * 1000) })
    expect(last()).toBe(started)
    await unmount()
  })

  it('records activity when the page is hidden, and on pagehide', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const { unmount } = await mountApp()
    const started = last()

    vi.setSystemTime(started + 5 * 1000)
    setVisibility('hidden')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(last()).toBe(started + 5 * 1000)

    vi.setSystemTime(started + 9 * 1000)
    await act(async () => { window.dispatchEvent(new Event('pagehide')) })
    expect(last()).toBe(started + 9 * 1000)
    await unmount()
  })

  it('does not record activity when the page becomes visible', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const { unmount } = await mountApp()
    const started = last()
    vi.setSystemTime(started + 5 * 1000)
    setVisibility('visible')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(last()).toBe(started)
    await unmount()
  })

  it('stops recording after the page is closed', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const { unmount } = await mountApp()
    const started = last()
    await unmount()
    vi.setSystemTime(started + 2 * 60 * 1000)
    await act(async () => { vi.advanceTimersByTime(3 * 60 * 1000) })
    window.dispatchEvent(new Event('pagehide'))
    document.dispatchEvent(new Event('visibilitychange'))
    expect(last()).toBe(started)
  })
})
