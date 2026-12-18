import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

async function render() {
  const { LogoImg } = await import('./LogoImg.jsx')
  return renderToStaticMarkup(createElement(LogoImg, { name: 'Acme', size: 32, t: { bd: '#ccc' } }))
}

describe('components/LogoImg', () => {
  beforeEach(() => {
    vi.resetModules()
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('no remote image without VITE_REMOTE_LOGOS', async () => {
    vi.stubEnv('VITE_REMOTE_LOGOS', '')
    const html = await render()
    expect(html).not.toContain('<img')
    expect(html).not.toContain('https://')
    expect(html).toContain('A')
  })

  it('remote image only with VITE_REMOTE_LOGOS=1', async () => {
    vi.stubEnv('VITE_REMOTE_LOGOS', '1')
    const html = await render()
    expect(html).toContain('<img')
    expect(html).toContain('https://')
  })

  it('the letter tile hue is stable for the same name', async () => {
    vi.stubEnv('VITE_REMOTE_LOGOS', '')
    const a = await render()
    const b = await render()
    expect(a).toBe(b)
  })
})
