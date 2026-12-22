// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Simulate } from 'react-dom/test-utils'

// The real client must never be built here, whatever the developer's env files hold.
vi.mock('@supabase/supabase-js', () => ({ createClient: vi.fn() }))

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const WORKDAY_ID = 'workday-acme-/job/Austin-TX/Engineer_R-1'

let host
let root
let calls
let status

function reply(code, body = {}) {
  return Promise.resolve({ ok: code >= 200 && code < 300, status: code, json: () => Promise.resolve(body) })
}

async function mount(showNotice) {
  const { PipelineTab } = await import('./PipelineTab.jsx')
  const { TH } = await import('../lib/theme.js')
  function Harness() {
    const [applications, setApplications] = useState([
      { external_id: WORKDAY_ID, company: 'Acme', title: 'Engineer', status: 'saved' },
    ])
    return React.createElement(PipelineTab, {
      state: { t: TH.light, applications, appLoading: false, fetchApplications: () => {}, setApplications, showNotice },
    })
  }
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  await act(async () => { root.render(React.createElement(Harness)) })
}

async function pick(value) {
  const select = host.querySelector('select')
  await act(async () => {
    select.value = value
    Simulate.change(select, { target: select })
  })
  // Let the PATCH promise settle.
  await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
}

describe('PipelineTab status change', () => {
  beforeEach(() => {
    vi.resetModules()
    vi.stubEnv('VITE_API_URL', '')
    vi.stubEnv('VITE_STATIC_MODE', '')
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    window.localStorage.setItem('vault_token', 'saved-owner-token')
    calls = []
    status = 200
    globalThis.fetch = vi.fn((url, init = {}) => {
      calls.push({ url: String(url), init })
      return status === 200 ? reply(200, { status: 'applied' }) : reply(status, { error: 'unauthorized' })
    })
  })
  afterEach(async () => {
    if (root) await act(async () => { root.unmount() })
    host?.remove()
    root = undefined
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    window.localStorage.clear()
  })

  it('sends PATCH with the token and an encoded id', async () => {
    const showNotice = vi.fn()
    await mount(showNotice)
    await pick('applied')
    expect(calls).toHaveLength(1)
    expect(calls[0].url).toBe('/api/applications/workday-acme-%2Fjob%2FAustin-TX%2FEngineer_R-1')
    expect(calls[0].init.method).toBe('PATCH')
    expect(calls[0].init.headers.Authorization).toBe('Bearer saved-owner-token')
    expect(JSON.parse(calls[0].init.body)).toEqual({ status: 'applied' })
    expect(showNotice).not.toHaveBeenCalled()
    expect(host.querySelector('select').value).toBe('applied')
  })

  it('on 403 it says sign-in is needed and puts the card back', async () => {
    status = 403
    const showNotice = vi.fn()
    await mount(showNotice)
    await pick('offer')
    expect(showNotice).toHaveBeenCalledTimes(1)
    const text = showNotice.mock.calls[0][0]
    expect(text).toMatch(/Could not save the new status/)
    expect(text).toMatch(/sign-in with the owner account is needed/i)
    expect(host.querySelector('select').value).toBe('saved')
  })

  it('on 401 it says the same', async () => {
    status = 401
    const showNotice = vi.fn()
    await mount(showNotice)
    await pick('applied')
    expect(showNotice.mock.calls[0][0]).toMatch(/owner account/i)
  })
})
