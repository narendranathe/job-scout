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

/* ═══ Backup controls on the Tracker tab ═══ */

function readBlob(blob) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader()
    fr.onload = () => resolve(String(fr.result))
    fr.onerror = () => reject(fr.error)
    fr.readAsText(blob)
  })
}

const button = (host, label) => [...host.querySelectorAll('button')].find((b) => b.textContent.trim() === label)

async function openTracker(host) {
  const tab = [...host.querySelectorAll('nav button')].find((b) => b.textContent.startsWith('Tracker'))
  expect(tab).toBeTruthy()
  await act(async () => { tab.click() })
  await settle()
}

async function chooseFile(host, text, name = 'backup.json') {
  const input = host.querySelector('input[aria-label="Import backup file"]')
  expect(input).not.toBeNull()
  const file = new File([text], name, { type: 'application/json' })
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  await act(async () => { input.dispatchEvent(new Event('change', { bubbles: true })) })
  await settle()
}

describe('backup controls on the Tracker tab (App with stubbed fetch)', () => {
  let downloads
  beforeEach(() => {
    listReply = { status: 200, rows: [] }
    importReply = { status: 200 }
    seen = []
    downloads = []
    window.localStorage.clear()
    window.localStorage.setItem('vault_token', 'saved-owner-token')
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    vi.spyOn(console, 'log').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    URL.createObjectURL = vi.fn((blob) => { downloads.push({ blob }); return `blob:test-${downloads.length}` })
    URL.revokeObjectURL = vi.fn()
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
      downloads[downloads.length - 1].name = this.download
    })
    stubFetch()
  })
  afterEach(() => {
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    document.body.innerHTML = ''
    window.localStorage.clear()
  })

  const today = () => new Date().toISOString().slice(0, 10)

  it('shows Export backup, Export CSV and Import backup', async () => {
    seedLocal(row('a'))
    listReply.rows = [row('a')]
    const { host, unmount } = await mountApp()
    await openTracker(host)
    expect(button(host, 'Export backup')).toBeTruthy()
    expect(button(host, 'Export CSV')).toBeTruthy()
    expect(button(host, 'Import backup')).toBeTruthy()
    await unmount()
  })

  it('offers only Import backup when nothing is saved yet', async () => {
    const { host, unmount } = await mountApp()
    await openTracker(host)
    expect(button(host, 'Export backup')).toBeUndefined()
    expect(button(host, 'Export CSV')).toBeUndefined()
    expect(button(host, 'Import backup')).toBeTruthy()
    await unmount()
  })

  it('downloads a dated JSON backup with the local rows plus what the server holds now', async () => {
    seedLocal(row('a', { notes: 'kept, "quoted"' }))
    listReply.rows = [row('a', { notes: 'kept, "quoted"' })]
    const { host, unmount } = await mountApp()
    await openTracker(host)
    // The server gained a row after the page loaded.
    listReply.rows = [row('a', { notes: 'kept, "quoted"' }), row('later')]
    await act(async () => { button(host, 'Export backup').click() })
    await settle()
    expect(downloads).toHaveLength(1)
    expect(downloads[0].name).toBe(`applications-${today()}.json`)
    const file = JSON.parse(await readBlob(downloads[0].blob))
    expect(file.applications.map((r) => r.external_id).sort()).toEqual(['a', 'later'])
    expect(file.applications.find((r) => r.external_id === 'a').notes).toBe('kept, "quoted"')
    await unmount()
  })

  it('still exports the local rows when the server cannot be reached', async () => {
    seedLocal(row('a'), row('b'))
    const { host, unmount } = await mountApp()
    await openTracker(host)
    listReply = { throws: true }
    await act(async () => { button(host, 'Export backup').click() })
    await settle()
    const file = JSON.parse(await readBlob(downloads[0].blob))
    expect(file.applications.map((r) => r.external_id).sort()).toEqual(['a', 'b'])
    await unmount()
  })

  it('downloads a dated CSV with a header and a safe cell', async () => {
    seedLocal(row('a', { company: 'Acme, Inc.', notes: '=SUM(1,2)' }))
    listReply.rows = [row('a', { company: 'Acme, Inc.', notes: '=SUM(1,2)' })]
    const { host, unmount } = await mountApp()
    await openTracker(host)
    await act(async () => { button(host, 'Export CSV').click() })
    await settle()
    expect(downloads).toHaveLength(1)
    expect(downloads[0].name).toBe(`applications-${today()}.csv`)
    const text = await readBlob(downloads[0].blob)
    const lines = text.split('\n')
    expect(lines[0]).toBe('company,title,status,saved_at,applied_at,updated_at,location,salary_min,salary_max,resume_version,url,notes')
    expect(lines[1].startsWith('"Acme, Inc.",Role a,saved,')).toBe(true)
    expect(lines[1].endsWith(`"'=SUM(1,2)"`)).toBe(true)
    await unmount()
  })

  it('imports a backup file: new rows are added, older ones skipped, bad ones counted', async () => {
    seedLocal(row('keep', { notes: 'newer here', updated_at: '2026-03-12T00:00:00.000Z' }))
    listReply.rows = [row('keep', { notes: 'newer here', updated_at: '2026-03-12T00:00:00.000Z' })]
    const { host, unmount } = await mountApp()
    await openTracker(host)
    const before = imports().length
    const file = JSON.stringify({
      format: 'jobscout-applications', version: 1,
      applications: [
        row('fresh', { notes: 'from the file' }),
        row('keep', { notes: 'older in file', updated_at: '2026-03-01T00:00:00.000Z' }),
        { title: 'no id' },
      ],
    })
    await chooseFile(host, file)
    expect(stored().fresh.notes).toBe('from the file')
    expect(stored().keep.notes).toBe('newer here')
    expect(alertText(host)).toBe('Imported 1, skipped 2.')
    const sent = imports().slice(before)
    expect(sent).toHaveLength(1)
    expect(sent[0].body.applications.map((r) => r.external_id).sort()).toEqual(['fresh', 'keep'])
    expect(sent[0].headers.Authorization).toBe('Bearer saved-owner-token')
    await unmount()
  })

  it('imports a bare list too', async () => {
    const { host, unmount } = await mountApp()
    await openTracker(host)
    await chooseFile(host, JSON.stringify([row('x'), row('y')]))
    expect(Object.keys(stored()).sort()).toEqual(['x', 'y'])
    expect(alertText(host)).toBe('Imported 2, skipped 0.')
    await unmount()
  })

  it('a bad file shows a clear message and changes nothing', async () => {
    seedLocal(row('a'))
    listReply.rows = [row('a')]
    const { host, unmount } = await mountApp()
    await openTracker(host)
    const before = imports().length
    await chooseFile(host, 'this is not json')
    expect(alertText(host)).toBe('Could not import the backup. This file is not a valid JSON file. Nothing was changed.')
    expect(Object.keys(stored())).toEqual(['a'])
    expect(imports()).toHaveLength(before)
    await unmount()
  })

  it('a JSON file of the wrong shape changes nothing', async () => {
    seedLocal(row('a'))
    listReply.rows = [row('a')]
    const { host, unmount } = await mountApp()
    await openTracker(host)
    await chooseFile(host, JSON.stringify({ jobs: [row('z')] }))
    expect(alertText(host)).toMatch(/does not hold a list of saved jobs/)
    expect(Object.keys(stored())).toEqual(['a'])
    await unmount()
  })

  it('keeps the imported rows in the browser when the server refuses them, and says so', async () => {
    seedLocal(row('a'))
    listReply.rows = [row('a')]
    const { host, unmount } = await mountApp()
    await openTracker(host)
    importReply = { status: 500 }
    await chooseFile(host, JSON.stringify([row('fresh')]))
    expect(Object.keys(stored()).sort()).toEqual(['a', 'fresh'])
    expect(alertText(host)).toMatch(/^Imported 1, skipped 0\./)
    expect(alertText(host)).toMatch(/Could not send them to the server/)
    expect(alertText(host)).toMatch(/saved in this browser/)
    await unmount()
  })

  it('imports into the browser only when the API is off', async () => {
    vi.stubEnv('VITE_STATIC_MODE', '1')
    const { host, unmount } = await mountApp()
    await openTracker(host)
    await chooseFile(host, JSON.stringify([row('x')]))
    expect(Object.keys(stored())).toEqual(['x'])
    expect(alertText(host)).toBe('Imported 1, skipped 0.')
    expect(imports()).toHaveLength(0)
    await unmount()
  })
})
