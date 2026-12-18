import { describe, it, expect, vi, afterEach } from 'vitest'
import { isWithinWindow } from './recency.js'

describe('lib/recency', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('job inside window relative to exportedAt is kept', () => {
    const exportedAt = '2024-01-20T00:00:00Z'
    expect(isWithinWindow({ posted_at: '2024-01-10T00:00:00Z' }, exportedAt, 30)).toBe(true)
    expect(isWithinWindow({ first_seen_at: '2024-01-01T00:00:00Z' }, exportedAt, 30)).toBe(true)
    expect(isWithinWindow({ effective_date: '2024-01-20T00:00:00Z' }, exportedAt, 30)).toBe(true)
  })

  it('a stale data set still shows its own contents', () => {
    // Exported long ago: measured from now every job would look old.
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-06-01T00:00:00Z'))
    expect(isWithinWindow({ posted_at: '2024-01-10T00:00:00Z' }, '2024-01-20T00:00:00Z', 30)).toBe(true)
  })

  it('job outside window is dropped', () => {
    const exportedAt = '2024-01-20T00:00:00Z'
    expect(isWithinWindow({ posted_at: '2023-12-01T00:00:00Z' }, exportedAt, 30)).toBe(false)
  })

  it('the window edge is inclusive', () => {
    expect(isWithinWindow({ posted_at: '2024-01-01T00:00:00Z' }, '2024-01-31T00:00:00Z', 30)).toBe(true)
    expect(isWithinWindow({ posted_at: '2023-12-31T23:00:00Z' }, '2024-01-31T00:00:00Z', 30)).toBe(false)
  })

  it('missing exportedAt falls back to now', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2025-05-01T00:00:00Z'))
    expect(isWithinWindow({ posted_at: '2025-04-26T00:00:00Z' }, null, 30)).toBe(true)
    expect(isWithinWindow({ posted_at: '2025-03-01T00:00:00Z' }, undefined, 30)).toBe(false)
    expect(isWithinWindow({ posted_at: '2025-03-01T00:00:00Z' }, 'not a date', 30)).toBe(false)
  })

  it('a job with no usable date is kept', () => {
    expect(isWithinWindow({}, '2024-01-20T00:00:00Z', 30)).toBe(true)
    expect(isWithinWindow({ posted_at: 'garbage' }, '2024-01-20T00:00:00Z', 30)).toBe(true)
  })

  it('a date after the export time counts as age zero', () => {
    expect(isWithinWindow({ posted_at: '2024-02-01T00:00:00Z' }, '2024-01-20T00:00:00Z', 30)).toBe(true)
  })

  it('prefers effective_date over posted_at over first_seen_at', () => {
    const job = {
      effective_date: '2024-01-19T00:00:00Z',
      posted_at: '2023-01-01T00:00:00Z',
      first_seen_at: '2023-01-01T00:00:00Z',
    }
    expect(isWithinWindow(job, '2024-01-20T00:00:00Z', 30)).toBe(true)
  })
})
