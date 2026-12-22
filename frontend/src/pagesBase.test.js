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

  it('pages build passes VITE_API_URL from a repository variable', () => {
    expect(workflow).toMatch(/^\s+VITE_API_URL:\s*\$\{\{\s*vars\.VITE_API_URL\s*\}\}\s*$/m)
    // An API address is not a secret, so it must not come from secrets.
    expect(workflow).not.toMatch(/secrets\.VITE_API_URL/)
  })
})
