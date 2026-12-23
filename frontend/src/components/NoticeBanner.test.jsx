// @vitest-environment jsdom
import { describe, it, expect, vi, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { NoticeBanner } from './NoticeBanner.jsx'
import { TH } from '../lib/theme.js'

globalThis.IS_REACT_ACT_ENVIRONMENT = true

let host
let root

async function mount(props) {
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  await act(async () => { root.render(React.createElement(NoticeBanner, { t: TH.light, ...props })) })
}

afterEach(async () => {
  if (root) await act(async () => { root.unmount() })
  host?.remove()
  vi.useRealTimers()
})

// jsdom writes colours back as rgb(r, g, b).
const rgb = (hex) => {
  const n = parseInt(hex.slice(1), 16)
  return `rgb(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255})`
}

describe('NoticeBanner', () => {
  it('renders nothing without text', async () => {
    await mount({ text: '', onClose: () => {} })
    expect(host.querySelector('[role="alert"]')).toBeNull()
  })

  it('shows the message in an alert region', async () => {
    await mount({ text: 'Could not save the job. Sign-in with the owner account is needed.', onClose: () => {} })
    const alert = host.querySelector('[role="alert"]')
    expect(alert).not.toBeNull()
    expect(alert.textContent).toContain('Sign-in with the owner account is needed.')
  })

  it('uses the red edge by default and the green edge for good news', async () => {
    await mount({ text: 'Could not save.', onClose: () => {} })
    expect(host.querySelector('[role="alert"]').style.borderLeft).toContain(rgb(TH.light.er))
    await act(async () => { root.unmount() })
    host.remove()
    await mount({ text: 'Restored 2 saved jobs to the server.', tone: 'ok', onClose: () => {} })
    const edge = host.querySelector('[role="alert"]').style.borderLeft
    expect(edge).toContain(rgb(TH.light.ok))
    expect(edge).not.toContain(rgb(TH.light.er))
  })

  it('the close button calls onClose', async () => {
    const onClose = vi.fn()
    await mount({ text: 'Could not delete the job.', onClose })
    const btn = host.querySelector('button')
    await act(async () => { btn.click() })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('closes itself after the delay', async () => {
    vi.useFakeTimers()
    const onClose = vi.fn()
    await mount({ text: 'Could not delete the job.', onClose, autoCloseMs: 5000 })
    expect(onClose).not.toHaveBeenCalled()
    await act(async () => { vi.advanceTimersByTime(5001) })
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
