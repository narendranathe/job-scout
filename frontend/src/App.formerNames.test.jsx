// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { Simulate } from 'react-dom/test-utils'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

// No description mentions a former name, so only the company can match.
function job(id, title, company) {
  const now = new Date().toISOString()
  return {
    external_id: id, title, company,
    location: 'Remote', is_remote: 1, description: 'Python SQL pipelines.',
    url: `https://example.com/${id}`, ats: 'greenhouse', relevance_score: 0.8,
    matched_skills: ['python'], posted_at: now, first_seen_at: now, effective_date: now, is_active: 1,
  }
}

const feed = {
  jobs: [job('f', 'Role Alpha', 'Fivetran'), job('p', 'Role Beta', 'Prefect'), job('g', 'Role Gamma', 'Globex')],
  total_active: 3,
  stats: { total_jobs: 3 },
  exported_at: new Date().toISOString(),
}

const reply = (body, status = 200) =>
  Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body), headers: new Headers() })

async function settle() {
  for (let i = 0; i < 10; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 10)) })
  }
}

let unmount

async function mountApp() {
  vi.resetModules()
  const { default: App } = await import('./App.jsx')
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  unmount = async () => {
    await act(async () => root.unmount())
    host.remove()
  }
  await act(async () => { root.render(React.createElement(App)) })
  await settle()
  return host
}

async function search(host, text) {
  const input = host.querySelector('input[placeholder="Search jobs, skills, companies..."]')
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set
    setter.call(input, text)
    Simulate.change(input, { target: input })
  })
  await settle()
}

const shown = (host) => ['Role Alpha', 'Role Beta', 'Role Gamma'].filter((title) => host.textContent.includes(title))

beforeEach(() => {
  localStorage.clear()
  window.history.replaceState(null, '', '/')
  globalThis.fetch = vi.fn((url) =>
    String(url).includes('api-data.json') ? reply(feed) : reply({}, 404))
})

afterEach(async () => {
  await unmount()
})

describe('searching for a company by a former name', () => {
  it.each([
    ['dbt Labs', 'Role Alpha'],
    ['Dagster', 'Role Beta'],
  ])('%s shows the jobs of the company it joined', async (typed, title) => {
    const host = await mountApp()
    expect(shown(host)).toEqual(['Role Alpha', 'Role Beta', 'Role Gamma'])

    await search(host, typed)

    expect(shown(host)).toEqual([title])
  })
})
