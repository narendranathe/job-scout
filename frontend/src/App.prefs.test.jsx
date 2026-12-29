// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { Simulate } from 'react-dom/test-utils'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const THEME_KEY = 'jobscout_theme'
const SORT_KEY = 'jobscout_sort'

const iso = (ms) => new Date(ms).toISOString()

function job(id, title, { salary = 0, score = 0.8, posted = 0 } = {}) {
  const now = Date.now()
  return {
    external_id: id,
    title,
    company: `Company ${id}`,
    location: 'Remote',
    is_remote: 1,
    description: 'Python SQL Spark pipelines.',
    url: `https://example.com/${id}`,
    ats: 'greenhouse',
    relevance_score: score,
    matched_skills: ['python'],
    salary_max: salary,
    posted_at: iso(now - posted),
    first_seen_at: iso(now - posted),
    effective_date: iso(now - posted),
    is_active: 1,
  }
}

// Alpha ranks first by relevance and by date; Beta pays the most.
const feed = {
  jobs: [
    job('a', 'Role Alpha', { salary: 100000, score: 0.95, posted: 60 * 1000 }),
    job('b', 'Role Beta', { salary: 300000, score: 0.5, posted: 5 * 3600 * 1000 }),
  ],
  total_active: 2,
  stats: { total_jobs: 2 },
  exported_at: new Date().toISOString(),
}

function stubFetch() {
  const reply = (body, status = 200) =>
    Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })
  globalThis.fetch = vi.fn((url) => {
    const u = String(url)
    if (u.includes('api-data.json')) return reply(feed)
    if (u.endsWith('/api/data')) return reply({}, 503)
    return reply({}, 404)
  })
}

// Pretend the browser reports a system colour scheme.
function stubSystemScheme(dark) {
  window.matchMedia = vi.fn((query) => ({
    matches: dark && query === '(prefers-color-scheme: dark)',
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  }))
}

async function settle() {
  for (let i = 0; i < 10; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 10)) })
  }
}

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

const themeButton = (host) => [...host.querySelectorAll('nav button')].find((b) => ['Dark', 'Light'].includes(b.textContent.trim()))
const tabButton = (host, label) => [...host.querySelectorAll('nav button')].find((b) => b.textContent.trim().startsWith(label))
const sortSelect = (host) => [...host.querySelectorAll('select')].find((s) => [...s.options].some((o) => o.value === 'date'))
const onJobsTab = (host) => host.querySelector('.filter-bar') !== null
const onTrackerTab = (host) => host.textContent.includes('No saved jobs yet')
const click = async (el) => { await act(async () => { el.click() }); await settle() }
const order = (host) => host.textContent.indexOf('Role Alpha') < host.textContent.indexOf('Role Beta') ? 'alpha-first' : 'beta-first'

describe('remembered preferences (App with stubbed fetch)', () => {
  beforeEach(() => {
    window.localStorage.clear()
    window.history.replaceState(null, '', '/')
    delete window.matchMedia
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
    while (mounted.length) await mounted.pop()()
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    delete window.matchMedia
    document.body.innerHTML = ''
    window.localStorage.clear()
    window.history.replaceState(null, '', '/')
  })

  describe('theme', () => {
    it('is light when nothing is saved and the browser reports no system setting', async () => {
      const { host, unmount } = await mountApp()
      // The button names the theme it switches to.
      expect(themeButton(host).textContent.trim()).toBe('Dark')
      await unmount()
    })

    it('follows a dark system setting when nothing is saved, without saving it', async () => {
      stubSystemScheme(true)
      const { host, unmount } = await mountApp()
      expect(themeButton(host).textContent.trim()).toBe('Light')
      expect(window.localStorage.getItem(THEME_KEY)).toBeNull()
      await unmount()
    })

    it('follows a light system setting when nothing is saved', async () => {
      stubSystemScheme(false)
      const { host, unmount } = await mountApp()
      expect(themeButton(host).textContent.trim()).toBe('Dark')
      await unmount()
    })

    it('a saved value wins over the system setting', async () => {
      stubSystemScheme(true)
      window.localStorage.setItem(THEME_KEY, 'light')
      const first = await mountApp()
      expect(themeButton(first.host).textContent.trim()).toBe('Dark')
      await first.unmount()
      document.body.innerHTML = ''

      stubSystemScheme(false)
      window.localStorage.setItem(THEME_KEY, 'dark')
      const second = await mountApp()
      expect(themeButton(second.host).textContent.trim()).toBe('Light')
      await second.unmount()
    })

    it('an unknown saved value is ignored', async () => {
      stubSystemScheme(true)
      window.localStorage.setItem(THEME_KEY, 'purple')
      const { host, unmount } = await mountApp()
      expect(themeButton(host).textContent.trim()).toBe('Light')
      await unmount()
    })

    it('the toggle saves the choice and the next visit starts with it', async () => {
      const first = await mountApp()
      await click(themeButton(first.host))
      expect(themeButton(first.host).textContent.trim()).toBe('Light')
      expect(window.localStorage.getItem(THEME_KEY)).toBe('dark')
      await first.unmount()
      document.body.innerHTML = ''

      const second = await mountApp()
      expect(themeButton(second.host).textContent.trim()).toBe('Light')
      await click(themeButton(second.host))
      expect(window.localStorage.getItem(THEME_KEY)).toBe('light')
      await second.unmount()
    })

    it('still switches when the browser blocks storage', async () => {
      vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function () { throw new Error('storage is full') })
      vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function () { throw new Error('storage is blocked') })
      const { host, unmount } = await mountApp()
      expect(themeButton(host).textContent.trim()).toBe('Dark')
      await click(themeButton(host))
      expect(themeButton(host).textContent.trim()).toBe('Light')
      await unmount()
    })
  })

  describe('sort order', () => {
    it('starts on relevance', async () => {
      const { host, unmount } = await mountApp()
      expect(sortSelect(host).value).toBe('relevance')
      expect(order(host)).toBe('alpha-first')
      await unmount()
    })

    it('starts on the saved order', async () => {
      window.localStorage.setItem(SORT_KEY, 'salary')
      const { host, unmount } = await mountApp()
      expect(sortSelect(host).value).toBe('salary')
      expect(order(host)).toBe('beta-first')
      await unmount()
    })

    it('an unknown saved order is ignored', async () => {
      window.localStorage.setItem(SORT_KEY, 'random')
      const { host, unmount } = await mountApp()
      expect(sortSelect(host).value).toBe('relevance')
      await unmount()
    })

    it('saves the order the user picks and the next visit starts with it', async () => {
      const first = await mountApp()
      const select = sortSelect(first.host)
      await act(async () => { select.value = 'salary'; Simulate.change(select, { target: select }) })
      await settle()
      expect(order(first.host)).toBe('beta-first')
      expect(window.localStorage.getItem(SORT_KEY)).toBe('salary')
      await first.unmount()
      document.body.innerHTML = ''

      const second = await mountApp()
      expect(sortSelect(second.host).value).toBe('salary')
      expect(order(second.host)).toBe('beta-first')
      await second.unmount()
    })

    it('does not save the default order just by opening the page', async () => {
      const { unmount } = await mountApp()
      expect(window.localStorage.getItem(SORT_KEY)).toBeNull()
      await unmount()
    })
  })

  describe('tab in the URL hash', () => {
    it('opens the Jobs tab and leaves the address alone when there is no hash', async () => {
      const { host, unmount } = await mountApp()
      expect(onJobsTab(host)).toBe(true)
      expect(window.location.hash).toBe('')
      await unmount()
    })

    it('opens the tab named by a valid hash', async () => {
      window.history.replaceState(null, '', '/#tracker')
      const { host, unmount } = await mountApp()
      expect(onTrackerTab(host)).toBe(true)
      expect(onJobsTab(host)).toBe(false)
      expect(window.location.hash).toBe('#tracker')
      await unmount()
    })

    it('ignores an unknown hash and leaves it as it is', async () => {
      window.history.replaceState(null, '', '/#nonsense')
      const { host, unmount } = await mountApp()
      expect(onJobsTab(host)).toBe(true)
      expect(onTrackerTab(host)).toBe(false)
      expect(window.location.hash).toBe('#nonsense')
      await unmount()
    })

    it('writes the hash when the tab changes, without adding history entries', async () => {
      window.history.replaceState(null, '', '/?x=1')
      const { host, unmount } = await mountApp()
      const entries = window.history.length
      await click(tabButton(host, 'Tracker'))
      expect(onTrackerTab(host)).toBe(true)
      expect(window.location.hash).toBe('#tracker')
      expect(window.location.search).toBe('?x=1')
      expect(window.history.length).toBe(entries)

      await click(tabButton(host, 'jobs'))
      expect(onJobsTab(host)).toBe(true)
      expect(window.location.hash).toBe('#jobs')
      await unmount()
    })

    it('a reload opens the tab that was open', async () => {
      const first = await mountApp()
      await click(tabButton(first.host, 'Tracker'))
      await first.unmount()
      document.body.innerHTML = ''

      const second = await mountApp()
      expect(onTrackerTab(second.host)).toBe(true)
      await second.unmount()
    })

    it('does not write the hash when the page only opens', async () => {
      window.history.replaceState(null, '', '/#tracker')
      const replace = vi.spyOn(window.history, 'replaceState')
      const { unmount } = await mountApp()
      expect(replace).not.toHaveBeenCalled()
      await unmount()
    })
  })

  describe('what is not remembered', () => {
    it('keeps search text and filter chips out of storage', async () => {
      const first = await mountApp()
      const remote = [...first.host.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Remote')
      await click(remote)
      const search = first.host.querySelector('input')
      await act(async () => {
        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set
        setter.call(search, 'alpha')
        Simulate.change(search, { target: search })
      })
      await settle()
      // The tracker's own saved jobs are not a filter; the rest is this feature's keys.
      const allowed = new Set(['jobscout_apps', 'jobscout_visit_last', 'jobscout_visit_prev', THEME_KEY, SORT_KEY])
      const extra = Object.keys(window.localStorage).filter((k) => !allowed.has(k))
      expect(extra).toEqual([])
      expect(Object.values(window.localStorage).join(' ')).not.toMatch(/alpha/i)
      await first.unmount()
      document.body.innerHTML = ''

      // The next visit starts with no filters and no search text.
      const second = await mountApp()
      const filters = [...second.host.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Filters'))
      expect(filters.textContent.trim()).toBe('Filters')
      expect(second.host.textContent).toContain('2 of 2')
      await second.unmount()
    })
  })
})
