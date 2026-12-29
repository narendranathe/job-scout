import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// api.js imports supabase.js; keep the real client out of these tests.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

function stubStorage(initial = {}) {
  const store = { ...initial }
  vi.stubGlobal('localStorage', {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v) },
    removeItem: (k) => { delete store[k] },
  })
  return store
}

async function loadApi() {
  return import('./api.js')
}

describe('lib/api', () => {
  beforeEach(() => {
    vi.resetModules()
    // Blank every variable the module reads so a developer's .env.local cannot leak in.
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    stubStorage()
  })

  afterEach(() => {
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
  })

  it('apiBase defaults to same origin', async () => {
    const { apiBase } = await loadApi()
    expect(apiBase()).toBe('')
  })

  it('apiBase uses VITE_API_URL and strips trailing slash', async () => {
    vi.stubEnv('VITE_API_URL', 'https://api.example.org//')
    const { apiBase } = await loadApi()
    expect(apiBase()).toBe('https://api.example.org')
  })

  it('apiBase falls back to VITE_RENDER_URL when VITE_API_URL is empty', async () => {
    vi.stubEnv('VITE_RENDER_URL', 'https://legacy.example.org/')
    const { apiBase } = await loadApi()
    expect(apiBase()).toBe('https://legacy.example.org')
  })

  it('VITE_API_URL wins over VITE_RENDER_URL', async () => {
    vi.stubEnv('VITE_API_URL', 'https://new.example.org')
    vi.stubEnv('VITE_RENDER_URL', 'https://legacy.example.org')
    const { apiBase } = await loadApi()
    expect(apiBase()).toBe('https://new.example.org')
  })

  it('localStorage override wins over env', async () => {
    vi.stubEnv('VITE_API_URL', 'https://api.example.org')
    stubStorage({ jobscout_api_url: ' https://local.example.org/ ' })
    const { apiBase } = await loadApi()
    expect(apiBase()).toBe('https://local.example.org')
  })

  it('apiBase is read on every call, so a saved override applies at once', async () => {
    const store = stubStorage()
    const { apiBase } = await loadApi()
    expect(apiBase()).toBe('')
    store.jobscout_api_url = 'https://late.example.org'
    expect(apiBase()).toBe('https://late.example.org')
  })

  it('apiBase survives a storage that throws', async () => {
    vi.stubGlobal('localStorage', {
      getItem: () => { throw new Error('blocked') },
    })
    vi.stubEnv('VITE_API_URL', 'https://api.example.org')
    const { apiBase } = await loadApi()
    expect(apiBase()).toBe('https://api.example.org')
  })

  it('apiBase works when there is no localStorage at all', async () => {
    vi.stubGlobal('localStorage', undefined)
    const { apiBase } = await loadApi()
    expect(apiBase()).toBe('')
  })

  it('apiUrl joins base and path', async () => {
    vi.stubEnv('VITE_API_URL', 'https://api.example.org/')
    const { apiUrl } = await loadApi()
    expect(apiUrl('/api/data')).toBe('https://api.example.org/api/data')
    expect(apiUrl('api/data')).toBe('https://api.example.org/api/data')
  })

  it('apiUrl is a root-relative path for same origin', async () => {
    const { apiUrl } = await loadApi()
    expect(apiUrl('/api/health')).toBe('/api/health')
  })

  it('apiAvailable is true for same origin', async () => {
    const { apiAvailable } = await loadApi()
    expect(apiAvailable()).toBe(true)
  })

  it('apiAvailable is false in static mode', async () => {
    vi.stubEnv('VITE_STATIC_MODE', '1')
    const { apiAvailable } = await loadApi()
    expect(apiAvailable()).toBe(false)
  })

  it('legacy Render constant is no longer exported', async () => {
    const mod = await loadApi()
    expect(Object.keys(mod)).not.toContain('RENDER' + '_API')
    expect(Object.keys(mod)).not.toContain('DEFAULT_RENDER' + '_URL')
  })

  it('authHeaders returns empty object without any token', async () => {
    const { authHeaders } = await loadApi()
    expect(authHeaders()).toEqual({})
  })

  it('authHeaders uses the legacy vault_token from localStorage', async () => {
    stubStorage({ vault_token: 'legacy-token' })
    // apiToken() only reads storage when there is a window, as before.
    vi.stubGlobal('window', { localStorage: globalThis.localStorage })
    const { authHeaders, apiToken } = await loadApi()
    expect(apiToken()).toBe('legacy-token')
    expect(authHeaders()).toEqual({ Authorization: 'Bearer legacy-token' })
  })

  it('authHeaders adds the CSRF token a PIN login stored, next to the bearer token', async () => {
    stubStorage({ vault_token: 'legacy-token', jobscout_csrf: 'csrf-123' })
    vi.stubGlobal('window', { localStorage: globalThis.localStorage })
    const { authHeaders } = await loadApi()
    expect(authHeaders()).toEqual({
      Authorization: 'Bearer legacy-token',
      'X-CSRF-Token': 'csrf-123',
    })
  })

  it('authHeaders sends the CSRF token on its own for a cookie session', async () => {
    stubStorage({ jobscout_csrf: 'csrf-123' })
    vi.stubGlobal('window', { localStorage: globalThis.localStorage })
    const { authHeaders } = await loadApi()
    expect(authHeaders()).toEqual({ 'X-CSRF-Token': 'csrf-123' })
  })

  it('authHeaders prefers the Supabase access token over the saved token', async () => {
    stubStorage({ vault_token: 'legacy-token' })
    vi.stubGlobal('window', { localStorage: globalThis.localStorage })
    vi.doMock('./supabase', () => ({ currentAccessToken: 'jwt-abc' }))
    const { authHeaders } = await loadApi()
    expect(authHeaders()).toEqual({ Authorization: 'Bearer jwt-abc' })
    vi.doUnmock('./supabase')
  })

  it('failureText tells a 401 or 403 to sign in with the owner account', async () => {
    const { failureText, OWNER_SIGN_IN_MESSAGE } = await loadApi()
    expect(OWNER_SIGN_IN_MESSAGE).toMatch(/owner account/i)
    expect(failureText(401, 'unauthorized')).toBe(OWNER_SIGN_IN_MESSAGE)
    expect(failureText(403, 'not_owner')).toBe(OWNER_SIGN_IN_MESSAGE)
  })

  it('failureText keeps the server message for other failures', async () => {
    const { failureText } = await loadApi()
    expect(failureText(500, 'disk full')).toBe('The server answered 500: disk full.')
    expect(failureText(502)).toBe('The server answered 502.')
    expect(failureText(404, 'Not found')).toBe('The server answered 404: Not found.')
  })
})
