// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { Simulate } from 'react-dom/test-utils'
import { DEFAULT_SCORE_WEIGHTS as DEFAULT_WEIGHTS } from './lib/jobConstants.js'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const KEY = 'jobscout_priority'

function job(id, title, company) {
  const now = new Date().toISOString()
  return {
    external_id: id, title, company,
    location: 'Remote', is_remote: 1, description: 'Python SQL Spark pipelines.',
    url: `https://example.com/${id}`, ats: 'greenhouse', relevance_score: 0.8,
    matched_skills: ['python'], posted_at: now, first_seen_at: now, effective_date: now, is_active: 1,
  }
}

// Alpha comes before Beta while nothing is boosted.
const feed = {
  jobs: [job('g', 'Role Alpha', 'Globex'), job('a', 'Role Beta', 'Acme Robotics'), job('s', 'Role Gamma', 'Stripe')],
  total_active: 3,
  stats: { total_jobs: 3 },
  exported_at: new Date().toISOString(),
}

// What the API does in each test. ``profile`` null means no profile route.
let server
const calls = []

const reply = (body, status = 200) =>
  Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })

const profileWith = (fields) => ({ onboarded_at: '2026-01-01T00:00:00Z', has_pin: false, ...fields })

function stubFetch() {
  globalThis.fetch = vi.fn((url, init = {}) => {
    const u = String(url)
    calls.push({ url: u, method: init.method || 'GET', body: String(init.body || '') })
    if (u.includes('api-data.json')) return reply(feed)
    if (server.down) return Promise.reject(new TypeError('Failed to fetch'))
    if (u.endsWith('/api/data')) return reply({}, 503)
    if (u.endsWith('/api/companies-roster') && server.roster) return reply({ companies: server.roster })
    if (u.endsWith('/api/profile') && (init.method || 'GET') === 'GET') {
      if (server.profileWait) return server.profileWait.then(() => reply(server.profile, server.profileStatus))
      if (server.profile) return reply(server.profile, server.profileStatus)
    }
    return reply({}, 404)
  })
}

async function settle(turns = 3) {
  for (let i = 0; i < turns; i++) {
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
  await settle(10)
  return { host, unmount }
}

// Close the page and open it again. localStorage stays, as in a browser.
async function reload(page) {
  await page.unmount()
  window.history.replaceState(null, '', '/')
  return mountApp()
}

const buttons = (root) => [...root.querySelectorAll('button')]
const button = (root, text) => buttons(root).find((b) => b.textContent.trim() === text)
const buttonStarting = (root, text) => buttons(root).find((b) => b.textContent.trim().startsWith(text))

const click = async (el) => { await act(async () => { el.click() }); await settle() }
const mouseDown = async (el) => {
  await act(async () => { el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true })) })
  await settle()
}
const press = async (el, key, code = key) => {
  await act(async () => { el.dispatchEvent(new KeyboardEvent('keydown', { key, code, bubbles: true, cancelable: true })) })
  await settle()
}
const type = async (input, value) => {
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set
    setter.call(input, value)
    Simulate.change(input, { target: input })
  })
}

// Open the panel where it lives: inside Filters on Jobs, or on Profile.
async function openPanel(host, where = 'jobs') {
  if (where === 'profile') await click(button(host.querySelector('nav'), 'Profile'))
  else await click(buttonStarting(host.querySelector('.filter-bar'), 'Filters'))
  const header = buttonStarting(host, 'Priority Companies')
  await click(header)
  return header.parentElement
}

const headerText = (panel) => panel.querySelector('button').textContent.replace(/[▲▼]/g, '').trim()
const rows = (panel) => [...panel.querySelectorAll('[title="Drag to reorder"]')].map((h) => h.parentElement)
const names = (panel) => rows(panel).map((r) => r.children[1].textContent)
const row = (panel, name) => rows(panel).find((r) => r.children[1].textContent === name)
const addInput = (panel) => panel.querySelector('input[placeholder="Company name"]')
const option = (root, text) => [...root.querySelectorAll('li')].find((li) => li.textContent.includes(text))
const addOptions = (root) => [...root.querySelectorAll('li')].filter((li) => li.textContent.trim().startsWith('+ Add'))
const searchBox = (host) => host.querySelector('.filter-bar input')

async function openAdd(panel) {
  await click(button(panel, '+ Add company'))
  return addInput(panel)
}

async function addByEnter(panel, name) {
  const input = addInput(panel) || await openAdd(panel)
  await type(input, name)
  await press(input, 'Enter')
}

const stored = () => JSON.parse(window.localStorage.getItem(KEY))
const seed = (value) => window.localStorage.setItem(KEY, JSON.stringify({ v: 1, mode: 'score_boost', weights: DEFAULT_WEIGHTS, ...value }))
const profilePosts = () => calls.filter((c) => c.method === 'POST' && c.url.endsWith('/api/profile'))
const cardsAlphaFirst = (host) => host.textContent.indexOf('Role Alpha') < host.textContent.indexOf('Role Beta')

describe('priority company list (App with stubbed fetch)', () => {
  beforeEach(() => {
    server = { down: false, roster: null, profile: null, profileStatus: 200, profileWait: null }
    calls.length = 0
    window.localStorage.clear()
    window.history.replaceState(null, '', '/')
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

  describe('the Add company button', () => {
    it.each(['jobs', 'profile'])('on the %s tab shows a focused input and stays on the tab', async (where) => {
      const { host } = await mountApp()
      const panel = await openPanel(host, where)
      const hash = window.location.hash
      const input = await openAdd(panel)

      expect(input).toBeTruthy()
      expect(document.activeElement).toBe(input)
      expect(window.location.hash).toBe(hash)
      expect(panel.isConnected).toBe(true)
      if (where === 'jobs') expect(host.querySelector('.filter-bar')).toBeTruthy()
      else expect(host.textContent).toContain('Dream Role Keywords')
    })

    it.each(['jobs', 'profile'])('on the %s tab Enter adds the typed name and the count goes up', async (where) => {
      const { host } = await mountApp()
      const panel = await openPanel(host, where)
      expect(headerText(panel)).toBe('Priority Companies')

      await addByEnter(panel, 'Globex')
      expect(headerText(panel)).toBe('Priority Companies (1)')
      expect(names(panel)).toEqual(['Globex'])

      // The field stays, empty and focused, for the next name.
      expect(addInput(panel).value).toBe('')
      expect(document.activeElement).toBe(addInput(panel))
      await addByEnter(panel, 'Stripe')
      expect(headerText(panel)).toBe('Priority Companies (2)')
    })

    it('picking a suggestion adds it, by click or by arrow and Enter', async () => {
      const { host } = await mountApp()
      const panel = await openPanel(host)
      const input = await openAdd(panel)

      await type(input, 'acm')
      await mouseDown(option(panel, 'Acme Robotics'))
      expect(names(panel)).toEqual(['Acme Robotics'])
      expect(addInput(panel).value).toBe('')

      await type(input, 'glob')
      await press(input, 'ArrowDown')
      await press(input, 'Enter')
      expect(names(panel)).toEqual(['Acme Robotics', 'Globex'])
      expect(headerText(panel)).toBe('Priority Companies (2)')
    })

    it('Escape closes the field without adding', async () => {
      const { host } = await mountApp()
      const panel = await openPanel(host)
      const input = await openAdd(panel)
      await type(input, 'Globex')
      await press(input, 'Escape')

      expect(addInput(panel)).toBeNull()
      expect(button(panel, '+ Add company')).toBeTruthy()
      expect(headerText(panel)).toBe('Priority Companies')
      expect(window.localStorage.getItem(KEY)).toBeNull()

      // Also with nothing typed, and the field opens empty the next time.
      await press(await openAdd(panel), 'Escape')
      expect(addInput(panel)).toBeNull()
      expect((await openAdd(panel)).value).toBe('')
    })

    it('the Done button closes the field too', async () => {
      const { host } = await mountApp()
      const panel = await openPanel(host)
      await openAdd(panel)
      await click(button(panel, 'Done'))
      expect(addInput(panel)).toBeNull()
    })
  })

  describe('a known company by its full name', () => {
    it('"Stripe" can be added from the panel', async () => {
      const { host } = await mountApp()
      const panel = await openPanel(host)
      await addByEnter(panel, 'Stripe')
      expect(names(panel)).toEqual(['Stripe'])
      expect(row(panel, 'Stripe').textContent).not.toContain('no jobs tracked')
    })

    it('"Stripe" can be added from the search box', async () => {
      const { host } = await mountApp()
      await type(searchBox(host), 'Stripe')
      expect(addOptions(host).map((li) => li.textContent.trim())).toEqual(['+ Add Stripe to my priority list'])
      await mouseDown(addOptions(host)[0])
      expect(names(await openPanel(host))).toEqual(['Stripe'])

      // Listed now, so the search box does not offer it again.
      await type(searchBox(host), 'Strip')
      await type(searchBox(host), 'Stripe')
      expect(option(host.querySelector('.filter-bar'), 'Stripe')).toBeTruthy()
      expect(addOptions(host)).toEqual([])
    })

    it('the search box stores the known spelling, also by keyboard', async () => {
      const { host } = await mountApp()
      await type(searchBox(host), 'acme robotics ')
      const offered = addOptions(host)
      expect(offered.map((li) => li.textContent.trim())).toEqual(['+ Add Acme Robotics to my priority list'])
      await press(searchBox(host), 'ArrowDown')
      await press(searchBox(host), 'ArrowDown')
      await press(searchBox(host), 'Enter')
      expect(stored().companies).toEqual(['Acme Robotics'])
    })

    it('the search box offers nothing for part of a name or an unknown name', async () => {
      const { host } = await mountApp()
      for (const text of ['Stri', 'Initech Labs', 'python']) {
        await type(searchBox(host), text)
        expect(addOptions(host), text).toEqual([])
      }
      expect(window.localStorage.getItem(KEY)).toBeNull()
    })
  })

  describe('suggestions', () => {
    const roster = [{ name: 'Jane Street', tier: 1, job_count_30d: 0 }]

    it('come from the job feed when the API does not answer', async () => {
      const { host } = await mountApp()
      const panel = await openPanel(host)
      await type(await openAdd(panel), 'glo')
      expect(option(panel, 'Globex')).toBeTruthy()
    })

    it('include the roster when the API answers, and it counts as tracked', async () => {
      server.roster = roster
      const { host } = await mountApp()
      const panel = await openPanel(host)
      const input = await openAdd(panel)
      await type(input, 'jane')
      await mouseDown(option(panel, 'Jane Street'))
      expect(names(panel)).toEqual(['Jane Street'])
      expect(row(panel, 'Jane Street').textContent).not.toContain('no jobs tracked')
    })
  })

  it('adding "stripe" when "Stripe" is listed adds nothing and says so', async () => {
    const { host } = await mountApp()
    const panel = await openPanel(host)
    await addByEnter(panel, 'Stripe')
    expect(panel.textContent).not.toContain('already')

    await addByEnter(panel, '  stripe ')
    expect(names(panel)).toEqual(['Stripe'])
    expect(headerText(panel)).toBe('Priority Companies (1)')
    expect(panel.textContent).toContain('Stripe is already in the list.')

    // The message goes away as soon as something else is typed.
    await type(addInput(panel), 'G')
    expect(panel.textContent).not.toContain('already')
  })

  it('an unknown name is added with "no jobs tracked" and is sent nowhere', async () => {
    window.localStorage.setItem('vault_token', 'test-token')
    server.profile = profileWith({})
    server.roster = [{ name: 'Jane Street', tier: 1, job_count_30d: 0 }]
    const confirm = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {})
    const { host } = await mountApp()
    const panel = await openPanel(host)
    const before = calls.length

    await addByEnter(panel, 'Initech Labs')
    await settle(40)

    expect(names(panel)).toEqual(['Initech Labs'])
    expect(row(panel, 'Initech Labs').textContent).toContain('no jobs tracked')
    expect(panel.textContent).not.toContain('pending')
    const after = calls.slice(before)
    expect(after.filter((c) => c.method !== 'GET')).toEqual([])
    expect(calls.filter((c) => /initech/i.test(c.url + c.body))).toEqual([])
    expect(calls.filter((c) => c.url.includes('/api/companies/request'))).toEqual([])
    expect(confirm).not.toHaveBeenCalled()
    expect(alert).not.toHaveBeenCalled()
  })

  it('keeps the list, order, mode and sliders over a reload with no token and no API', async () => {
    server.down = true
    let page = await mountApp()
    let panel = await openPanel(page.host)
    await addByEnter(panel, 'Stripe')
    await addByEnter(panel, 'Globex')
    await click(button(panel, 'Hard Sort'))
    await click(buttonStarting(panel, '▼ Tune score weights'))
    await type(panel.querySelector('input[type="range"]'), '70')

    page = await reload(page)
    panel = await openPanel(page.host)
    expect(names(panel)).toEqual(['Stripe', 'Globex'])
    expect(button(panel, 'Hard Sort').getAttribute('aria-pressed')).toBe('true')
    await click(buttonStarting(panel, '▼ Tune score weights'))
    expect(panel.querySelector('input[type="range"]').value).toBe('70')
    expect(stored()).toEqual({
      v: 1, mode: 'hard_sort', weights: { ...DEFAULT_WEIGHTS, skills: 70 }, companies: ['Stripe', 'Globex'],
    })
  })

  describe('the server list', () => {
    const oldList = [{ name: 'Stripe', status: 'pending' }, { name: 'Globex', status: 'active' }]
    const oldProfile = () => profileWith({
      priority_companies: oldList, priority_mode: 'hard_sort', score_weights: { ...DEFAULT_WEIGHTS, skills: 70 },
    })

    it('is copied into a browser with nothing saved, once', async () => {
      server.profile = oldProfile()
      let page = await mountApp()
      let panel = await openPanel(page.host)
      expect(names(panel)).toEqual(['Stripe', 'Globex'])
      expect(button(panel, 'Hard Sort').getAttribute('aria-pressed')).toBe('true')
      expect(stored()).toEqual({
        v: 1, mode: 'hard_sort', weights: { ...DEFAULT_WEIGHTS, skills: 70 }, companies: ['Stripe', 'Globex'],
      })

      server.profile = profileWith({ priority_companies: ['Acme Robotics'], priority_mode: 'score_boost' })
      page = await reload(page)
      panel = await openPanel(page.host)
      expect(names(panel)).toEqual(['Stripe', 'Globex'])
      expect(button(panel, 'Hard Sort').getAttribute('aria-pressed')).toBe('true')
    })

    it('does not come back after the list is emptied', async () => {
      server.profile = oldProfile()
      let page = await mountApp()
      let panel = await openPanel(page.host)
      while (rows(panel).length) await click(rows(panel)[0].querySelector('button[title="Remove"]'))
      expect(stored().companies).toEqual([])

      page = await reload(page)
      panel = await openPanel(page.host)
      expect(names(panel)).toEqual([])
      expect(headerText(panel)).toBe('Priority Companies')
    })

    it.each([
      ['answers 500', () => { server.profile = { error: 'boom' }; server.profileStatus = 500 }],
      ['answers 401', () => { server.profile = { error: 'unauthorized' }; server.profileStatus = 401 }],
      ['cannot be reached', () => { server.down = true }],
    ])('never touches the saved list when the profile route %s', async (_label, break_) => {
      seed({ companies: ['Acme Robotics'] })
      const before = window.localStorage.getItem(KEY)
      break_()
      const { host } = await mountApp()
      expect(names(await openPanel(host))).toEqual(['Acme Robotics'])
      expect(window.localStorage.getItem(KEY)).toBe(before)
    })

    it('is still copied on the next visit after a failed profile load', async () => {
      server.down = true
      let page = await mountApp()
      expect(window.localStorage.getItem(KEY)).toBeNull()

      server.down = false
      server.profile = oldProfile()
      page = await reload(page)
      expect(names(await openPanel(page.host))).toEqual(['Stripe', 'Globex'])
    })

    it.each(['working', 'blocked'])('a slow answer does not replace a change made while waiting (%s storage)', async (storage) => {
      if (storage === 'blocked') {
        vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
        vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
      }
      let answer
      server.profile = oldProfile()
      server.profileWait = new Promise((r) => { answer = r })
      const { host } = await mountApp()
      const panel = await openPanel(host)
      await addByEnter(panel, 'Acme Robotics')

      await act(async () => answer())
      await settle(10)
      expect(names(panel)).toEqual(['Acme Robotics'])
    })

    it('is never posted back: no priority field leaves the browser', async () => {
      window.localStorage.setItem('vault_token', 'test-token')
      server.profile = oldProfile()
      const { host } = await mountApp()
      const panel = await openPanel(host)
      await addByEnter(panel, 'Acme Robotics')
      await click(button(panel, 'Score Boost'))
      await click(buttonStarting(panel, '▼ Tune score weights'))
      await type(panel.querySelector('input[type="range"]'), '40')
      await click(row(panel, 'Stripe').querySelector('button[title="Remove"]'))
      await settle(40)

      expect(profilePosts()).toEqual([])
      expect(stored().companies).toEqual(['Globex', 'Acme Robotics'])
    })
  })

  describe('boost by name', () => {
    it('leaves the feed order alone with an empty list', async () => {
      const { host } = await mountApp()
      expect(cardsAlphaFirst(host)).toBe(true)
    })

    it.each(['score_boost', 'hard_sort'])('lifts a listed company in %s mode, whatever its old status said', async (mode) => {
      server.profile = profileWith({
        priority_companies: [{ name: 'acme robotics', status: 'pending' }], priority_mode: mode,
      })
      const { host } = await mountApp()
      expect(cardsAlphaFirst(host)).toBe(false)
    })
  })

  describe('storage that does not work', () => {
    const fail = (name) => () => { throw new Error(name) }

    it.each([
      ['blocked', () => {
        vi.spyOn(Storage.prototype, 'getItem').mockImplementation(fail('blocked'))
        vi.spyOn(Storage.prototype, 'setItem').mockImplementation(fail('blocked'))
      }],
      ['full', () => { vi.spyOn(Storage.prototype, 'setItem').mockImplementation(fail('full')) }],
      ['corrupt', () => { window.localStorage.setItem(KEY, '{not json') }],
    ])('a %s storage does not break the page', async (_label, break_) => {
      break_()
      const { host } = await mountApp()
      const panel = await openPanel(host)
      expect(headerText(panel)).toBe('Priority Companies')
      await addByEnter(panel, 'Globex')
      await click(button(panel, 'Hard Sort'))
      expect(names(panel)).toEqual(['Globex'])
      expect(button(panel, 'Hard Sort').getAttribute('aria-pressed')).toBe('true')
    })
  })

  describe('remove and reorder', () => {
    it('remove works and is saved', async () => {
      seed({ companies: ['Stripe', 'Globex', 'Acme Robotics'] })
      let page = await mountApp()
      let panel = await openPanel(page.host)
      await click(row(panel, 'Globex').querySelector('button[title="Remove"]'))
      expect(names(panel)).toEqual(['Stripe', 'Acme Robotics'])

      page = await reload(page)
      panel = await openPanel(page.host)
      expect(names(panel)).toEqual(['Stripe', 'Acme Robotics'])
    })

    it('drag to reorder works and is saved', async () => {
      seed({ companies: ['Stripe', 'Globex', 'Acme Robotics'] })
      let page = await mountApp()
      let panel = await openPanel(page.host)
      // jsdom has no layout, so give each row a place 40 pixels below the last.
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function () {
        const i = rows(panel).indexOf(this)
        const top = i < 0 ? 0 : i * 40
        const width = i < 0 ? 0 : 200
        const height = i < 0 ? 0 : 30
        return { top, bottom: top + height, left: 0, right: width, width, height, x: 0, y: top }
      })
      const handle = row(panel, 'Stripe').querySelector('[title="Drag to reorder"]')
      handle.focus()
      await press(handle, ' ', 'Space')
      await press(handle, 'ArrowDown')
      await press(handle, ' ', 'Space')
      expect(names(panel)).toEqual(['Globex', 'Stripe', 'Acme Robotics'])
      expect(stored().companies).toEqual(['Globex', 'Stripe', 'Acme Robotics'])

      page = await reload(page)
      panel = await openPanel(page.host)
      expect(names(panel)).toEqual(['Globex', 'Stripe', 'Acme Robotics'])
    })
  })
})
