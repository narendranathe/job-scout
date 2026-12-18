import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const { createClient } = vi.hoisted(() => ({ createClient: vi.fn() }))
vi.mock('@supabase/supabase-js', () => ({ createClient }))

describe('lib/supabase', () => {
  beforeEach(() => {
    vi.resetModules()
    createClient.mockReset()
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('authEnabled is false and supabase is null without env', async () => {
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    const mod = await import('./supabase.js')
    expect(mod.authEnabled).toBe(false)
    expect(mod.supabase).toBeNull()
    expect(createClient).not.toHaveBeenCalled()
  })

  it('import does not throw without env', async () => {
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    await expect(import('./supabase.js')).resolves.toBeDefined()
  })

  it('authEnabled is false when only one of the two variables is set', async () => {
    vi.stubEnv('VITE_SUPABASE_URL', 'https://project.example.org')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    const mod = await import('./supabase.js')
    expect(mod.authEnabled).toBe(false)
    expect(mod.supabase).toBeNull()
  })

  it('authEnabled is true and createClient called once with env', async () => {
    const getSession = vi.fn().mockResolvedValue({ data: { session: { access_token: 'tok-1' } } })
    const onAuthStateChange = vi.fn()
    const client = { auth: { getSession, onAuthStateChange } }
    createClient.mockReturnValue(client)
    vi.stubEnv('VITE_SUPABASE_URL', 'https://project.example.org')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', 'anon-key')

    const mod = await import('./supabase.js')

    expect(mod.authEnabled).toBe(true)
    expect(mod.supabase).toBe(client)
    expect(createClient).toHaveBeenCalledTimes(1)
    expect(createClient).toHaveBeenCalledWith('https://project.example.org', 'anon-key')
    expect(getSession).toHaveBeenCalledTimes(1)
    expect(onAuthStateChange).toHaveBeenCalledTimes(1)

    await Promise.resolve()
    await Promise.resolve()
    expect(mod.currentAccessToken).toBe('tok-1')
  })
})
