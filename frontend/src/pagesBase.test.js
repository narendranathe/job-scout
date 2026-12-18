import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'

const workflow = readFileSync(
  new URL('../../.github/workflows/scrape-and-deploy.yml', import.meta.url),
  'utf8',
)

describe('Pages deploy workflow', () => {
  it('pages build sets VITE_BASE', () => {
    expect(workflow).toMatch(/^\s+VITE_BASE:\s*\S+/m)
  })
})
