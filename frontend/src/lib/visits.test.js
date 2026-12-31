import { describe, it, expect, vi } from 'vitest'
import {
  VISIT_LAST_KEY,
  VISIT_PREV_KEY,
  VISIT_GAP_MS,
  startVisit,
  touchVisit,
  isNewSince,
  countNew,
} from './visits.js'

const MIN = 60 * 1000
const T0 = Date.UTC(2026, 11, 20, 8, 0, 0)

// A small in-memory stand-in for localStorage.
function memoryStorage(initial = {}) {
  const data = { ...initial }
  return {
    data,
    getItem: (k) => (k in data ? data[k] : null),
    setItem: (k, v) => { data[k] = String(v) },
    removeItem: (k) => { delete data[k] },
  }
}

// A storage whose every call fails, like a blocked or full one.
function blockedStorage() {
  const fail = () => { throw new Error('storage is blocked') }
  return { getItem: fail, setItem: fail, removeItem: fail }
}

describe('lib/visits: startVisit', () => {
  it('the gap that ends a visit is 30 minutes', () => {
    expect(VISIT_GAP_MS).toBe(30 * MIN)
  })

  it('first ever visit: no baseline, nothing is stored as prev, last is set', () => {
    const s = memoryStorage()
    expect(startVisit(T0, s)).toEqual({ prev: null })
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0))
    expect(VISIT_PREV_KEY in s.data).toBe(false)
  })

  it('same visit: a reload within the gap keeps prev and moves last', () => {
    const s = memoryStorage()
    startVisit(T0, s)
    // Second visit begins 5 hours later, so prev becomes the end of the first.
    const second = T0 + 5 * 60 * MIN
    expect(startVisit(second, s)).toEqual({ prev: T0 })
    // A reload 10 minutes into the second visit keeps that same baseline.
    expect(startVisit(second + 10 * MIN, s)).toEqual({ prev: T0 })
    expect(s.data[VISIT_PREV_KEY]).toBe(String(T0))
    expect(s.data[VISIT_LAST_KEY]).toBe(String(second + 10 * MIN))
  })

  it('same visit during the first visit still has no baseline', () => {
    const s = memoryStorage()
    startVisit(T0, s)
    expect(startVisit(T0 + 5 * MIN, s)).toEqual({ prev: null })
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0 + 5 * MIN))
  })

  it('a new visit after 31 minutes: prev becomes the old last', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0) })
    expect(startVisit(T0 + 31 * MIN, s)).toEqual({ prev: T0 })
    expect(s.data[VISIT_PREV_KEY]).toBe(String(T0))
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0 + 31 * MIN))
  })

  it('a gap of exactly 30 minutes is still the same visit', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0), [VISIT_PREV_KEY]: String(T0 - 24 * 60 * MIN) })
    expect(startVisit(T0 + 30 * MIN, s)).toEqual({ prev: T0 - 24 * 60 * MIN })
    expect(s.data[VISIT_PREV_KEY]).toBe(String(T0 - 24 * 60 * MIN))
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0 + 30 * MIN))
  })

  it('a gap one millisecond over 30 minutes starts a new visit', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0) })
    expect(startVisit(T0 + 30 * MIN + 1, s)).toEqual({ prev: T0 })
  })

  it('a daily user sees the previous day as the baseline', () => {
    const s = memoryStorage()
    startVisit(T0, s)
    touchVisit(T0 + 20 * MIN, s)
    const nextMorning = T0 + 24 * 60 * MIN
    expect(startVisit(nextMorning, s)).toEqual({ prev: T0 + 20 * MIN })
  })

  it('a last stamp in the future (clock moved back) counts as the same visit', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0 + 10 * 60 * MIN), [VISIT_PREV_KEY]: String(T0 - MIN) })
    expect(startVisit(T0, s)).toEqual({ prev: T0 - MIN })
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0))
  })

  it('an unparseable last stamp is treated as a first visit', () => {
    for (const bad of ['garbage', '', 'NaN', '-5', '0', 'Infinity']) {
      const s = memoryStorage({ [VISIT_LAST_KEY]: bad, [VISIT_PREV_KEY]: String(T0 - 1000) })
      expect(startVisit(T0, s)).toEqual({ prev: null })
      expect(s.data[VISIT_LAST_KEY]).toBe(String(T0))
      expect(VISIT_PREV_KEY in s.data).toBe(false)
    }
  })

  it('an unparseable prev stamp inside the same visit means no baseline', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0), [VISIT_PREV_KEY]: 'not a time' })
    expect(startVisit(T0 + MIN, s)).toEqual({ prev: null })
  })

  it('an unusable now changes nothing', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0) })
    expect(startVisit(NaN, s)).toEqual({ prev: null })
    expect(startVisit(undefined, s)).toEqual({ prev: null })
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0))
  })

  it('accepts a Date for now', () => {
    const s = memoryStorage()
    startVisit(new Date(T0), s)
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0))
  })

  it('blocked storage never throws and gives no baseline', () => {
    expect(startVisit(T0, blockedStorage())).toEqual({ prev: null })
    expect(() => touchVisit(T0, blockedStorage())).not.toThrow()
  })

  it('missing storage never throws and gives no baseline', () => {
    expect(startVisit(T0, null)).toEqual({ prev: null })
    expect(() => touchVisit(T0, null)).not.toThrow()
  })

  it('a storage that reads but cannot write still never throws', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0) })
    s.setItem = () => { throw new Error('quota exceeded') }
    expect(startVisit(T0 + 31 * MIN, s)).toEqual({ prev: T0 })
  })

  it('uses the browser storage when none is passed', () => {
    const s = memoryStorage()
    vi.stubGlobal('localStorage', s)
    try {
      expect(startVisit(T0)).toEqual({ prev: null })
      touchVisit(T0 + MIN)
      expect(s.data[VISIT_LAST_KEY]).toBe(String(T0 + MIN))
      expect(startVisit(T0 + 40 * MIN)).toEqual({ prev: T0 + MIN })
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('a browser that throws when storage is looked up never breaks the default path', () => {
    const original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      get() { throw new Error('SecurityError') },
    })
    try {
      expect(startVisit(T0)).toEqual({ prev: null })
      expect(() => touchVisit(T0)).not.toThrow()
    } finally {
      if (original) Object.defineProperty(globalThis, 'localStorage', original)
      else delete globalThis.localStorage
    }
  })
})

describe('lib/visits: touchVisit', () => {
  it('updates last and leaves prev alone', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0), [VISIT_PREV_KEY]: String(T0 - 1000) })
    touchVisit(T0 + 7 * MIN, s)
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0 + 7 * MIN))
    expect(s.data[VISIT_PREV_KEY]).toBe(String(T0 - 1000))
  })

  it('ignores an unusable now', () => {
    const s = memoryStorage({ [VISIT_LAST_KEY]: String(T0) })
    touchVisit(NaN, s)
    touchVisit('soon', s)
    expect(s.data[VISIT_LAST_KEY]).toBe(String(T0))
  })
})

describe('lib/visits: isNewSince', () => {
  const prev = Date.parse('2026-12-20T10:00:00Z')

  it('is true when first_seen_at is later than prev', () => {
    expect(isNewSince({ first_seen_at: '2026-12-20T10:00:01Z' }, prev)).toBe(true)
    expect(isNewSince({ first_seen_at: '2026-12-23T08:47:11.210741+00:00' }, prev)).toBe(true)
  })

  it('is false when first_seen_at is earlier than or equal to prev', () => {
    expect(isNewSince({ first_seen_at: '2026-12-20T10:00:00Z' }, prev)).toBe(false)
    expect(isNewSince({ first_seen_at: '2026-12-19T23:59:59Z' }, prev)).toBe(false)
  })

  it('respects the time zone offset in the stamp', () => {
    // 2026-12-20T05:30:00-05:00 is 10:30 UTC, after prev.
    expect(isNewSince({ first_seen_at: '2026-12-20T05:30:00-05:00' }, prev)).toBe(true)
    // 2026-12-20T05:30:00+05:00 is 00:30 UTC, before prev.
    expect(isNewSince({ first_seen_at: '2026-12-20T05:30:00+05:00' }, prev)).toBe(false)
  })

  it('a missing or unparseable first_seen_at is never new', () => {
    for (const job of [{}, { first_seen_at: null }, { first_seen_at: '' }, { first_seen_at: 'yesterday' }, { first_seen_at: 12345 }, null, undefined]) {
      expect(isNewSince(job, prev)).toBe(false)
    }
  })

  it('posted_at and effective_date do not count, only first_seen_at', () => {
    expect(isNewSince({ posted_at: '2026-12-22T00:00:00Z', effective_date: '2026-12-22T00:00:00Z' }, prev)).toBe(false)
  })

  it('with no baseline nothing is new', () => {
    const job = { first_seen_at: '2026-12-23T00:00:00Z' }
    for (const none of [null, undefined, NaN, '', 'abc', Infinity]) {
      expect(isNewSince(job, none)).toBe(false)
    }
  })
})

describe('lib/visits: countNew', () => {
  const prev = Date.parse('2026-12-20T10:00:00Z')
  const jobs = [
    { external_id: 'a', first_seen_at: '2026-12-21T00:00:00Z' },
    { external_id: 'b', first_seen_at: '2026-12-19T00:00:00Z' },
    { external_id: 'c', first_seen_at: '2026-12-22T00:00:00Z' },
    { external_id: 'd' },
    { external_id: 'e', first_seen_at: 'garbage' },
  ]

  it('counts the jobs first seen after prev', () => {
    expect(countNew(jobs, prev)).toBe(2)
  })

  it('is 0 with no baseline', () => {
    expect(countNew(jobs, null)).toBe(0)
  })

  it('is 0 for a missing or empty list', () => {
    expect(countNew([], prev)).toBe(0)
    expect(countNew(null, prev)).toBe(0)
    expect(countNew(undefined, prev)).toBe(0)
  })
})

describe('lib/visits: a private posting', () => {
  // The server that holds them forgets what it has seen when it restarts, so
  // the employer's own date says whether one is new.
  const posting = (posted_at) => ({
    private: true, posted_at, effective_date: posted_at || new Date(T0 + 60 * MIN).toISOString(),
    first_seen_at: new Date(T0 + 60 * MIN).toISOString(),
  })

  it('is new when the employer posted it after the last visit', () => {
    expect(isNewSince(posting(new Date(T0 + MIN).toISOString()), T0)).toBe(true)
    expect(isNewSince(posting(new Date(T0 - 48 * 60 * MIN).toISOString()), T0)).toBe(false)
  })

  it('is not new when the employer gives no date', () => {
    expect(isNewSince(posting(''), T0)).toBe(false)
  })
})
