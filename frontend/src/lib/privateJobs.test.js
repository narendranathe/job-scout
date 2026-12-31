import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// The real client must never be built here.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

const job = (id, extra = {}) => ({ external_id: id, title: `Data Engineer ${id}`, company: 'Acme', ...extra })
const RUBRIC = [{ key: 'core', label: 'Core skills', max: 0.36, group: 'skills' }]

let store
let answer
let calls

function reply(body, status = 200) {
  return Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body) })
}

const load = () => import('./privateJobs.js')

describe('lib/privateJobs', () => {
  beforeEach(() => {
    vi.resetModules()
    for (const name of ['VITE_API_URL', 'VITE_RENDER_URL', 'VITE_STATIC_MODE', 'VITE_SUPABASE_URL', 'VITE_SUPABASE_ANON_KEY']) {
      vi.stubEnv(name, '')
    }
    store = { vault_token: 'saved-token' }
    const storage = { getItem: (k) => (k in store ? store[k] : null) }
    vi.stubGlobal('localStorage', storage)
    vi.stubGlobal('window', { localStorage: storage })
    calls = []
    answer = () => reply({ jobs: [job('p1')], score_rubric: RUBRIC, total: 1, exported_at: 'now' })
    vi.stubGlobal('fetch', vi.fn((url, init) => { calls.push({ url: String(url), init }); return answer() }))
  })
  afterEach(() => {
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
  })

  it('asks nothing without a saved token', async () => {
    delete store.vault_token
    const { loadPrivateJobs, NO_PRIVATE } = await load()
    expect(await loadPrivateJobs()).toBe(NO_PRIVATE)
    expect(calls).toEqual([])
  })

  it('sends the saved token and marks every job private', async () => {
    const { loadPrivateJobs } = await load()
    const got = await loadPrivateJobs()
    expect(calls).toHaveLength(1)
    expect(calls[0].url).toBe('/api/private/jobs')
    expect(calls[0].init.headers.Authorization).toBe('Bearer saved-token')
    expect(got.jobs).toEqual([job('p1', { private: true })])
    expect(got.rubric).toEqual(RUBRIC)
  })

  it('keeps the same object while the list does not change', async () => {
    const { loadPrivateJobs } = await load()
    const first = await loadPrivateJobs()
    answer = () => reply({ jobs: [job('p1')], score_rubric: RUBRIC, total: 1, exported_at: 'later' })
    expect(await loadPrivateJobs(first)).toBe(first)
    answer = () => reply({ jobs: [job('p2')], score_rubric: RUBRIC, total: 1 })
    expect((await loadPrivateJobs(first)).jobs.map((j) => j.external_id)).toEqual(['p2'])
  })

  it.each([401, 403])('drops the list when the server answers %i', async (status) => {
    const { loadPrivateJobs, NO_PRIVATE } = await load()
    const first = await loadPrivateJobs()
    answer = () => reply({ error: 'unauthorized' }, status)
    expect(await loadPrivateJobs(first)).toBe(NO_PRIVATE)
  })

  it.each([
    ['a server error', () => reply({}, 500)],
    ['an older server without the route', () => reply({}, 404)],
    ['a network failure', () => Promise.reject(new Error('offline'))],
    ['an answer that is not a list', () => reply({ jobs: 'no' })],
  ])('keeps what it had after %s', async (_, failing) => {
    const { loadPrivateJobs } = await load()
    const first = await loadPrivateJobs()
    answer = failing
    expect(await loadPrivateJobs(first)).toBe(first)
  })

  it('adds private jobs to the feed, each posting once and marked', async () => {
    const { mergeJobs } = await load()
    const feed = [job('a'), job('p1')]
    expect(mergeJobs(feed, [])).toBe(feed)
    expect(mergeJobs(feed, [job('p1', { private: true }), job('p2', { private: true })])).toEqual([
      job('a'), job('p1', { private: true }), job('p2', { private: true }),
    ])
  })
})
