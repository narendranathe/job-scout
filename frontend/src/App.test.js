import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

describe('App shell without any VITE variable', () => {
  beforeEach(() => {
    vi.resetModules()
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_ANON_KEY', '')
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_RENDER_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('imports without throwing and renders the loading screen, not a login wall', async () => {
    const { default: App } = await import('./App.jsx')
    const html = renderToStaticMarkup(createElement(App))
    expect(html).toContain('Loading jobs')
    expect(html).not.toContain('Continue with')
    expect(html).not.toContain('role="dialog"')
  })
})
