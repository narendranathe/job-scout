import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

function stubStorage(initial = {}) {
  const store = { ...initial }
  vi.stubGlobal('localStorage', {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v) },
    removeItem: (k) => { delete store[k] },
  })
  vi.stubGlobal('window', { localStorage: globalThis.localStorage })
  return store
}

function reply(status, body = {}) {
  return Promise.resolve({
    ok: status >= 200 && status < 300,
    status,
    json: () => Promise.resolve(body),
  })
}

async function load() {
  return import('./ownerApi.js')
}

describe('lib/ownerApi', () => {
  beforeEach(() => {
    vi.resetModules()
    vi.stubEnv('VITE_API_URL', 'https://api.example.org')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    stubStorage({ vault_token: 'secret-token' })
    globalThis.fetch = vi.fn(() => reply(200, {}))
  })

  afterEach(() => {
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
    vi.doUnmock('./supabase')
  })

  const lastCall = () => globalThis.fetch.mock.calls.at(-1)

  it('sends the saved token on every call to a gated route', async () => {
    const api = await load()
    const calls = [
      () => api.listApplications(),
      () => api.saveApplication({ external_id: 'a', title: 'T' }),
      () => api.removeApplication('a'),
      () => api.patchApplication('a', { status: 'applied' }),
      () => api.listResumeVersions(),
      () => api.saveResumeVersion({ version_key: 'v1' }),
      () => api.uploadResumeVersion(new FormData()),
      () => api.compareResumeVersions('a', 'b'),
      () => api.removeResumeVersion('v1'),
    ]
    for (const call of calls) {
      globalThis.fetch.mockClear()
      await call()
      const [, init] = lastCall()
      expect(init.headers.Authorization).toBe('Bearer secret-token')
    }
  })

  it('sends the Supabase access token when signed in', async () => {
    vi.doMock('./supabase', () => ({ currentAccessToken: 'jwt-abc' }))
    const api = await load()
    await api.listApplications()
    expect(lastCall()[1].headers.Authorization).toBe('Bearer jwt-abc')
  })

  it('sends the CSRF token a PIN login stored', async () => {
    stubStorage({ jobscout_csrf: 'csrf-9' })
    const api = await load()
    await api.removeApplication('a')
    expect(lastCall()[1].headers['X-CSRF-Token']).toBe('csrf-9')
  })

  it('saveApplication posts JSON to /api/applications', async () => {
    const api = await load()
    const entry = { external_id: 'gh-1', title: 'Engineer', status: 'saved' }
    await api.saveApplication(entry)
    const [url, init] = lastCall()
    expect(url).toBe('https://api.example.org/api/applications')
    expect(init.method).toBe('POST')
    expect(init.headers['Content-Type']).toBe('application/json')
    expect(JSON.parse(init.body)).toEqual(entry)
  })

  it('encodes the id in the path, so a Workday id with slashes survives', async () => {
    const api = await load()
    const id = 'workday-acme-/job/Austin-TX/Senior-Engineer_R-1042'
    const encoded = 'workday-acme-%2Fjob%2FAustin-TX%2FSenior-Engineer_R-1042'
    await api.removeApplication(id)
    expect(lastCall()[0]).toBe(`https://api.example.org/api/applications/${encoded}`)
    expect(lastCall()[1].method).toBe('DELETE')
    await api.patchApplication(id, { status: 'applied' })
    expect(lastCall()[0]).toBe(`https://api.example.org/api/applications/${encoded}`)
    expect(lastCall()[1].method).toBe('PATCH')
    expect(JSON.parse(lastCall()[1].body)).toEqual({ status: 'applied' })
  })

  it('encodes characters that would end a path early', async () => {
    const api = await load()
    await api.removeApplication('id with space?x=1#frag')
    expect(lastCall()[0]).toBe('https://api.example.org/api/applications/id%20with%20space%3Fx%3D1%23frag')
  })

  it('encodes resume version keys in paths and in the compare query', async () => {
    const api = await load()
    await api.removeResumeVersion('Data Eng/2025')
    expect(lastCall()[0]).toBe('https://api.example.org/api/resume/versions/Data%20Eng%2F2025')
    expect(lastCall()[1].method).toBe('DELETE')
    await api.compareResumeVersions('a b', 'c&d')
    expect(lastCall()[0]).toBe('https://api.example.org/api/resume/versions/compare?a=a%20b&b=c%26d')
  })

  it('upload keeps the token but leaves Content-Type to the browser', async () => {
    const api = await load()
    const body = new FormData()
    body.append('version_key', 'v1')
    await api.uploadResumeVersion(body)
    const [url, init] = lastCall()
    expect(url).toBe('https://api.example.org/api/resume/versions/upload')
    expect(init.method).toBe('POST')
    expect(init.body).toBe(body)
    expect(init.headers.Authorization).toBe('Bearer secret-token')
    expect(init.headers['Content-Type']).toBeUndefined()
  })

  it('returns the parsed body on success', async () => {
    globalThis.fetch = vi.fn(() => reply(200, { applications: [{ external_id: 'a' }] }))
    const api = await load()
    const r = await api.listApplications()
    expect(r.ok).toBe(true)
    expect(r.status).toBe(200)
    expect(r.data.applications).toHaveLength(1)
  })

  it('a 401 says sign-in with the owner account is needed', async () => {
    globalThis.fetch = vi.fn(() => reply(401, { error: 'unauthorized' }))
    const api = await load()
    const r = await api.saveApplication({ external_id: 'a' })
    expect(r.ok).toBe(false)
    expect(r.status).toBe(401)
    expect(r.message).toMatch(/sign-in with the owner account is needed/i)
  })

  it('a 403 says the same', async () => {
    globalThis.fetch = vi.fn(() => reply(403, { error: 'not_owner' }))
    const api = await load()
    const r = await api.removeApplication('a')
    expect(r.ok).toBe(false)
    expect(r.message).toMatch(/owner account/i)
  })

  it('another failure keeps the status and the server text', async () => {
    globalThis.fetch = vi.fn(() => reply(500, { error: 'boom' }))
    const api = await load()
    const r = await api.patchApplication('a', { status: 'applied' })
    expect(r.ok).toBe(false)
    expect(r.message).toContain('500')
    expect(r.message).toContain('boom')
  })

  it('a network error is reported, not thrown', async () => {
    globalThis.fetch = vi.fn(() => Promise.reject(new Error('offline')))
    const api = await load()
    const r = await api.saveApplication({ external_id: 'a' })
    expect(r.ok).toBe(false)
    expect(r.status).toBe(0)
    expect(r.message).toContain('Could not reach the API')
    expect(r.message).toContain('https://api.example.org')
  })

  it('a reply that is not JSON still gives a result', async () => {
    globalThis.fetch = vi.fn(() => Promise.resolve({
      ok: false, status: 502, json: () => Promise.reject(new Error('not json')),
    }))
    const api = await load()
    const r = await api.listApplications()
    expect(r.ok).toBe(false)
    expect(r.message).toContain('502')
  })

  it('saveFailureNotice builds one sentence per action', async () => {
    const { failureNotice } = await load()
    expect(failureNotice('save the job', { ok: false, message: 'Sign-in with the owner account is needed.' }))
      .toBe('Could not save the job. Sign-in with the owner account is needed.')
  })
})
