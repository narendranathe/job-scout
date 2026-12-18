import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

describe('lib/repo', () => {
  beforeEach(() => {
    vi.resetModules()
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('repoUrl is null without VITE_REPO_URL', async () => {
    vi.stubEnv('VITE_REPO_URL', '')
    const { repoUrl } = await import('./repo.js')
    expect(repoUrl()).toBeNull()
  })

  it('repoUrl strips trailing slashes', async () => {
    vi.stubEnv('VITE_REPO_URL', 'https://example.org/a/b//')
    const { repoUrl } = await import('./repo.js')
    expect(repoUrl()).toBe('https://example.org/a/b')
  })
})
