import { describe, it, expect, vi, afterEach } from 'vitest'
import { fmtSal, timeAgo } from './format.js'

describe('lib/format', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('fmtSal formats thousands and returns a dash for falsy input', () => {
    expect(fmtSal(150000)).toBe('$150K')
    expect(fmtSal(0)).toBe('\u2014')
    expect(fmtSal(null)).toBe('\u2014')
  })

  it('timeAgo uses relative units', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2025-03-10T12:00:00Z'))
    const ago = (ms) => new Date(Date.now() - ms).toISOString()
    expect(timeAgo('')).toBe('')
    expect(timeAgo(ago(20 * 1000))).toBe('just now')
    expect(timeAgo(ago(5 * 60 * 1000))).toBe('5m ago')
    expect(timeAgo(ago(3 * 3600 * 1000))).toBe('3h ago')
    expect(timeAgo(ago(2 * 86400 * 1000))).toBe('2d ago')
  })
})
