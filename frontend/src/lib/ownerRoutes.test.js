import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * Guard: a call written as fetch(...) to a route that needs the owner must
 * pass authHeaders() (or the authHeaders function a parent hands down).
 * Calls that go through lib/ownerApi.js attach them in one place and are
 * covered by ownerApi.test.js.
 */
const SRC = fileURLToPath(new URL('..', import.meta.url))

const OWNER_PATHS = [
  '/api/applications', '/api/resume', '/api/verify-pin', '/api/set-pin',
  '/api/scrape', '/api/admin', '/api/profile', '/api/vault',
]
// Public on purpose: a pure filename parser the wizard calls before sign-in.
const PUBLIC_PATHS = ['/api/vault/parse-filename']

function sourceFiles(dir) {
  const out = []
  for (const name of readdirSync(dir)) {
    const full = join(dir, name)
    if (statSync(full).isDirectory()) out.push(...sourceFiles(full))
    else if (/\.(js|jsx)$/.test(name) && !/\.test\.(js|jsx)$/.test(name)) out.push(full)
  }
  return out
}

/** Text of the call that starts at the "(" at ``open``, up to its matching ")". */
function callText(src, open) {
  let depth = 0
  let quote = null
  for (let i = open; i < src.length; i++) {
    const ch = src[i]
    if (quote) {
      if (ch === '\\') i++
      else if (ch === quote) quote = null
      continue
    }
    if (ch === '"' || ch === "'" || ch === '`') quote = ch
    else if (ch === '(') depth++
    else if (ch === ')' && --depth === 0) return src.slice(open, i + 1)
  }
  return src.slice(open)
}

function ownerFetchCalls() {
  const found = []
  for (const file of sourceFiles(SRC)) {
    const src = readFileSync(file, 'utf8')
    const re = /\bfetch\s*\(/g
    let m
    while ((m = re.exec(src))) {
      const text = callText(src, m.index + m[0].length - 1)
      const literal = text.match(/["'`](\/api\/[^"'`$?]*)/)
      if (!literal) continue
      const path = literal[1]
      if (PUBLIC_PATHS.some((p) => path.startsWith(p))) continue
      if (!OWNER_PATHS.some((p) => path === p || path.startsWith(`${p}/`))) continue
      found.push({ file: relative(SRC, file), path, text })
    }
  }
  return found
}

describe('calls to owner-only routes', () => {
  it('finds the calls it is meant to check', () => {
    const paths = new Set(ownerFetchCalls().map((c) => c.path))
    for (const p of ['/api/scrape', '/api/admin/doctor', '/api/profile', '/api/vault/list']) {
      expect(paths.has(p)).toBe(true)
    }
  })

  it('every fetch to one sends authHeaders', () => {
    const missing = ownerFetchCalls()
      .filter((c) => !c.text.includes('authHeaders'))
      .map((c) => `${c.file}: ${c.path}`)
    expect(missing).toEqual([])
  })

  it('no tracker or resume-version call is made outside lib/ownerApi.js', () => {
    const stray = ownerFetchCalls()
      .filter((c) => /^\/api\/(applications|resume\/versions)/.test(c.path))
      .map((c) => `${c.file}: ${c.path}`)
    expect(stray).toEqual([])
  })
})
