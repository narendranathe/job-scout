// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const KEY = 'jobscout_hide_no_sponsorship'
const NOTE = 'No sponsorship stated as available'
const HOUR = 3600 * 1000

const iso = (ms) => new Date(ms).toISOString()

// `sponsorship` is what the feed says: -1 not provided, 0 unclear, 1 offered.
function job(id, title, sponsorship, { company = `Company ${id}`, rare = false, seen = 10 * HOUR, remote = true } = {}) {
  const now = Date.now()
  return {
    external_id: id,
    title,
    company,
    sponsorship,
    location: remote ? 'Remote' : 'Austin, TX',
    is_remote: remote ? 1 : 0,
    description: 'Python SQL Spark pipelines.',
    url: `https://example.com/${id}`,
    ats: 'greenhouse',
    relevance_score: 0.8,
    matched_skills: ['python'],
    rare_skill_hits: rare ? ['mcp'] : [],
    posted_at: iso(now - seen),
    first_seen_at: iso(now - seen),
    effective_date: iso(now - seen),
    is_active: 1,
  }
}

function standardFeed() {
  const jobs = [
    job('y', 'Role Offered', 1, { rare: true, seen: HOUR }),
    // A well known employer name is not a statement about sponsorship.
    job('s', 'Role Silent', 0, { company: 'Stripe', rare: true }),
    job('n1', 'Role Refused One', -1, { rare: true, seen: HOUR }),
    job('n2', 'Role Refused Two', -1, { company: 'Anthropic', remote: false }),
  ]
  return { jobs, total_active: jobs.length, stats: { total_jobs: jobs.length }, exported_at: new Date().toISOString() }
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
    host.remove()
  }
  mounted.push(unmount)
  await act(async () => { root.render(React.createElement(App)) })
  await settle()
  return { host, unmount }
}

const buttons = (host) => [...host.querySelectorAll('button')]
const button = (host, label) => buttons(host).find((b) => b.textContent.trim() === label)
const toggle = (host) => button(host, 'Hide no-sponsorship jobs')
const showHidden = (host) => host.querySelector('button[aria-label="Show hidden jobs"]')
const tabButton = (host, label) => [...host.querySelectorAll('nav button')].find((b) => b.textContent.trim().startsWith(label))
const click = async (el) => { await act(async () => { el.click() }); await settle() }
const shows = (host, title) => host.textContent.includes(title)
// The list's own counter, not the text around it.
const counter = (host) =>
  [...host.querySelectorAll('.filter-bar > span')].map((s) => s.textContent).find((text) => / of /.test(text))
const card = (host, title) =>
  [...host.querySelectorAll('.job-card-top')].find((n) => n.textContent.includes(title))?.parentElement
const badge = (el) => [...el.querySelectorAll('.job-meta span')].find((s) => s.textContent === 'H1B')
// Text that sits in an element without a tag of its own, such as a printed 0.
const looseText = (el) => [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent)

const ALL = ['Role Offered', 'Role Silent', 'Role Refused One', 'Role Refused Two']

describe('hiding postings that say sponsorship is not provided (App with stubbed fetch)', () => {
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
    while (mounted.length) await mounted.pop()()
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    document.body.innerHTML = ''
    window.localStorage.clear()
    window.history.replaceState(null, '', '/')
  })

  describe('what a card says', () => {
    it('shows the H1B badge only when the posting offers sponsorship', async () => {
      const { host } = await mountApp()
      expect(badge(card(host, 'Role Offered'))).toBeTruthy()
      for (const title of ['Role Silent', 'Role Refused One', 'Role Refused Two']) {
        expect(badge(card(host, title)), title).toBeUndefined()
      }
    })

    it('says so on a posting that rules sponsorship out, and on no other', async () => {
      const { host } = await mountApp()
      for (const title of ALL) {
        expect(card(host, title).textContent.includes(NOTE), title).toBe(title.startsWith('Role Refused'))
      }
    })

    it('prints no stray 0 when the posting says nothing', async () => {
      const { host } = await mountApp()
      expect(looseText(card(host, 'Role Silent').querySelector('.job-meta'))).toEqual([])
    })

    it('shows the H1B pill on an open card only when the posting offers it', async () => {
      const { host } = await mountApp()
      const pills = (title) => [...card(host, title).querySelectorAll('span')]
        .filter((s) => /H1B/.test(s.textContent) && !s.closest('.job-meta'))
      for (const title of ALL) {
        await click(card(host, title))
        expect(pills(title).length > 0, title).toBe(title === 'Role Offered')
      }
    })

    it('counts only offers under the H1B filter', async () => {
      const { host } = await mountApp()
      await click(button(host, 'H1B'))
      expect(shows(host, 'Role Offered')).toBe(true)
      for (const title of ALL.slice(1)) expect(shows(host, title), title).toBe(false)
      expect(counter(host)).toBe('1 of 4')
    })
  })

  describe('the switch', () => {
    it('is off at first: every posting is listed and nothing is called hidden', async () => {
      const { host } = await mountApp()
      expect(toggle(host).getAttribute('aria-pressed')).toBe('false')
      for (const title of ALL) expect(shows(host, title), title).toBe(true)
      expect(counter(host)).toBe('4 of 4')
      expect(host.textContent).not.toMatch(/\d+ hidden/)
      expect(window.localStorage.getItem(KEY)).toBeNull()
    })

    it('hides the postings that rule sponsorship out and says how many', async () => {
      const { host } = await mountApp()
      const requests = globalThis.fetch.mock.calls.length
      await click(toggle(host))
      expect(toggle(host).getAttribute('aria-pressed')).toBe('true')
      expect(shows(host, 'Role Offered')).toBe(true)
      expect(shows(host, 'Role Silent')).toBe(true)
      expect(shows(host, 'Role Refused')).toBe(false)
      expect(counter(host)).toBe('2 of 2')
      expect(host.textContent).toContain('2 hidden')
      // The choice stays in the browser: nothing is asked of or sent to a server.
      expect(globalThis.fetch.mock.calls.length).toBe(requests)
    })

    it('shows them again with one click', async () => {
      const { host } = await mountApp()
      await click(toggle(host))
      await click(showHidden(host))
      expect(toggle(host).getAttribute('aria-pressed')).toBe('false')
      for (const title of ALL) expect(shows(host, title), title).toBe(true)
      expect(window.localStorage.getItem(KEY)).toBe('0')
    })

    it('counts as hidden only what the other filters would have listed', async () => {
      const { host } = await mountApp()
      await click(toggle(host))
      await click(button(host, 'Remote'))
      expect(host.textContent).toContain('1 hidden')
      expect(counter(host)).toBe('2 of 2')
    })

    it('survives a reload', async () => {
      const first = await mountApp()
      await click(toggle(first.host))
      expect(window.localStorage.getItem(KEY)).toBe('1')
      await first.unmount()

      const second = await mountApp()
      expect(toggle(second.host).getAttribute('aria-pressed')).toBe('true')
      expect(shows(second.host, 'Role Refused')).toBe(false)
      expect(second.host.textContent).toContain('2 hidden')
    })

    it('is not reset by Clear, and is not counted as a filter', async () => {
      const { host } = await mountApp()
      await click(toggle(host))
      expect(button(host, 'Clear')).toBeUndefined()
      expect(button(host, 'Filters')).toBeTruthy()
      await click(button(host, 'Remote'))
      await click(button(host, 'Clear'))
      expect(toggle(host).getAttribute('aria-pressed')).toBe('true')
      expect(shows(host, 'Role Refused')).toBe(false)
    })

    it('still works when the browser blocks storage', async () => {
      vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function () { throw new Error('storage is full') })
      vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function () { throw new Error('storage is blocked') })
      const { host } = await mountApp()
      expect(toggle(host).getAttribute('aria-pressed')).toBe('false')
      await click(toggle(host))
      expect(shows(host, 'Role Refused')).toBe(false)
      expect(shows(host, 'Role Silent')).toBe(true)
    })

    it('leaves hidden postings out of "New since last visit"', async () => {
      window.localStorage.setItem('jobscout_visit_last', String(Date.now() - 3 * HOUR))
      const { host } = await mountApp()
      const chip = () => buttons(host).find((b) => b.textContent.trim().startsWith('New since last visit'))
      expect(chip().textContent.trim()).toBe('New since last visit (2)')
      await click(toggle(host))
      expect(chip().textContent.trim()).toBe('New since last visit (1)')
      await click(chip())
      expect(shows(host, 'Role Offered')).toBe(true)
      expect(shows(host, 'Role Refused')).toBe(false)
      expect(counter(host)).toBe('1 of 2')
      expect(host.textContent).toContain('1 hidden')
    })

    it('also applies to the Rare list, with its own count and way back', async () => {
      const { host } = await mountApp()
      await click(toggle(host))
      await click(tabButton(host, 'Rare'))
      expect(shows(host, 'Role Offered')).toBe(true)
      expect(shows(host, 'Role Silent')).toBe(true)
      expect(shows(host, 'Role Refused')).toBe(false)
      expect(host.textContent).toContain('1 hidden')
      expect(host.textContent).toContain('Showing all 2 rare-skill jobs')

      await click(showHidden(host))
      expect(shows(host, 'Role Refused One')).toBe(true)
      expect(host.textContent).toContain(NOTE)
      expect(window.localStorage.getItem(KEY)).toBe('0')
    })

    it('shows the badge only on offers in the Rare list, without a stray 0', async () => {
      const { host } = await mountApp()
      await click(tabButton(host, 'Rare'))
      const headline = (title) =>
        [...host.querySelectorAll('span')].find((s) => s.textContent === title).parentElement
      expect(headline('Role Offered').textContent).toContain('H1B')
      expect(headline('Role Silent').textContent).not.toContain('H1B')
      expect(headline('Role Refused One').textContent).not.toContain('H1B')
      expect(looseText(headline('Role Silent'))).toEqual([])
    })

    it('keeps tracked applications in the Tracker', async () => {
      window.localStorage.setItem('jobscout_apps', JSON.stringify({
        n1: {
          external_id: 'n1', title: 'Role Refused One', company: 'Company n1', status: 'applied',
          saved_at: iso(Date.now()), updated_at: iso(Date.now()), applied_at: iso(Date.now()),
        },
      }))
      window.localStorage.setItem(KEY, '1')
      const { host } = await mountApp()
      expect(shows(host, 'Role Refused One')).toBe(false)
      await click(tabButton(host, 'Tracker'))
      expect(shows(host, 'Role Refused One')).toBe(true)
    })
  })
})
