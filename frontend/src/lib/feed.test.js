import { describe, it, expect } from 'vitest'
import {
  STALE_AFTER_MS,
  chooseFeed,
  createFeedState,
  formatAge,
  isStale,
  feedBadge,
} from './feed.js'

const jobs = (n) => Array.from({ length: n }, (_, i) => ({ external_id: `j${i}` }))
const feed = (n, exported_at) => ({ jobs: jobs(n), exported_at })

const OLD = '2026-12-18T00:00:00Z'
const NEW = '2026-12-18T01:00:00Z'

describe('chooseFeed', () => {
  it('keeps the static snapshot when the live feed is newer but smaller', () => {
    // The real case: live had about 350 jobs, the snapshot has 500.
    const pick = chooseFeed(feed(500, OLD), feed(350, NEW))
    expect(pick.source).toBe('static')
    expect(pick.feed.jobs).toHaveLength(500)
    expect(pick.note).toBe('live-smaller')
  })

  it('keeps the static snapshot when the live feed is bigger but older', () => {
    const pick = chooseFeed(feed(300, NEW), feed(500, OLD))
    expect(pick.source).toBe('static')
    expect(pick.note).toBe('live-older')
  })

  it('uses the live feed when it is newer and not smaller', () => {
    const pick = chooseFeed(feed(500, OLD), feed(520, NEW))
    expect(pick.source).toBe('api')
    expect(pick.feed.jobs).toHaveLength(520)
    expect(pick.note).toBe('')
  })

  it('uses the live feed when it is newer and the same size', () => {
    const pick = chooseFeed(feed(500, OLD), feed(500, NEW))
    expect(pick.source).toBe('api')
  })

  it('keeps the static snapshot when both carry the same time', () => {
    const pick = chooseFeed(feed(500, NEW), feed(600, NEW))
    expect(pick.source).toBe('static')
  })

  it('uses live when there is no static feed', () => {
    const pick = chooseFeed(null, feed(10, NEW))
    expect(pick.source).toBe('api')
  })

  it('uses static when the live feed is missing or empty', () => {
    expect(chooseFeed(feed(5, OLD), null).source).toBe('static')
    expect(chooseFeed(feed(5, OLD), null).note).toBe('live-unavailable')
    expect(chooseFeed(feed(5, OLD), { jobs: [], exported_at: NEW }).note).toBe('live-empty')
    expect(chooseFeed(feed(5, OLD), { exported_at: NEW }).note).toBe('live-empty')
  })

  it('returns null when neither feed has jobs', () => {
    expect(chooseFeed(null, null)).toBe(null)
    expect(chooseFeed({ jobs: [] }, { jobs: [] })).toBe(null)
    expect(chooseFeed(undefined, undefined)).toBe(null)
  })

  it('a live feed with no usable time is not newer', () => {
    expect(chooseFeed(feed(5, OLD), feed(9, undefined)).source).toBe('static')
    expect(chooseFeed(feed(5, OLD), feed(9, 'garbage')).source).toBe('static')
  })

  it('a live feed with a time beats a static feed with none', () => {
    expect(chooseFeed(feed(5, undefined), feed(9, NEW)).source).toBe('api')
    expect(chooseFeed(feed(5, 'garbage'), feed(9, NEW)).source).toBe('api')
  })

  it('does not change its inputs', () => {
    const s = feed(3, OLD)
    const l = feed(3, NEW)
    chooseFeed(s, l)
    expect(s.jobs).toHaveLength(3)
    expect(l.jobs).toHaveLength(3)
  })
})

describe('formatAge', () => {
  const now = Date.parse('2026-12-18T12:00:00Z')
  const ago = (ms) => new Date(now - ms).toISOString()

  it('uses minutes, hours and days', () => {
    expect(formatAge(ago(20 * 1000), now)).toBe('just now')
    expect(formatAge(ago(5 * 60 * 1000), now)).toBe('5m ago')
    expect(formatAge(ago(3 * 3600 * 1000), now)).toBe('3h ago')
    expect(formatAge(ago(2 * 86400 * 1000), now)).toBe('2d ago')
  })

  it('says so when there is no usable time', () => {
    expect(formatAge(undefined, now)).toBe('age unknown')
    expect(formatAge('', now)).toBe('age unknown')
    expect(formatAge('garbage', now)).toBe('age unknown')
  })

  it('treats a time slightly in the future as just now', () => {
    expect(formatAge(new Date(now + 30 * 1000).toISOString(), now)).toBe('just now')
  })
})

describe('isStale', () => {
  const now = Date.parse('2026-12-18T12:00:00Z')
  const ago = (ms) => new Date(now - ms).toISOString()

  it('is a warning after three hours', () => {
    expect(STALE_AFTER_MS).toBe(3 * 60 * 60 * 1000)
    expect(isStale(ago(2 * 3600 * 1000 + 59 * 60 * 1000), now)).toBe(false)
    expect(isStale(ago(3 * 3600 * 1000), now)).toBe(false)
    expect(isStale(ago(3 * 3600 * 1000 + 1000), now)).toBe(true)
    expect(isStale(ago(2 * 86400 * 1000), now)).toBe(true)
  })

  it('treats an unknown age as stale', () => {
    expect(isStale(undefined, now)).toBe(true)
    expect(isStale('garbage', now)).toBe(true)
  })
})

describe('feedBadge', () => {
  const now = Date.parse('2026-12-18T12:00:00Z')
  const ago = (ms) => new Date(now - ms).toISOString()

  it('labels a fresh live feed', () => {
    const b = feedBadge('api', '', ago(5 * 60 * 1000), now)
    expect(b.label).toBe('Live')
    expect(b.age).toBe('5m ago')
    expect(b.stale).toBe(false)
  })

  it('labels a static snapshot and says why live was not used', () => {
    const b = feedBadge('static', 'live-smaller', ago(30 * 60 * 1000), now)
    expect(b.label).toBe('Static')
    expect(b.title).toMatch(/snapshot/i)
    expect(b.title).toMatch(/fewer jobs/i)
    expect(b.stale).toBe(false)
  })

  it('flags an old feed', () => {
    const b = feedBadge('static', '', ago(7 * 3600 * 1000), now)
    expect(b.age).toBe('7h ago')
    expect(b.stale).toBe(true)
    expect(b.title).toMatch(/older than 3 hours/i)
  })

  it('labels static-only mode', () => {
    const b = feedBadge('static-only', '', ago(60 * 1000), now)
    expect(b.label).toBe('Static')
    expect(b.title).toMatch(/no live server/i)
  })

  it('keeps every note readable', () => {
    for (const note of ['live-smaller', 'live-older', 'live-empty', 'live-unavailable', '']) {
      const b = feedBadge('static', note, ago(60 * 1000), now)
      expect(b.title.length).toBeGreaterThan(5)
    }
  })
})


describe('createFeedState', () => {
  it('waits until the snapshot has answered', () => {
    const st = createFeedState({ liveEnabled: true })
    expect(st.resolve().status).toBe('waiting')
    // A fast live answer must not be shown before the snapshot is known:
    // it could lose to a bigger snapshot a moment later.
    st.setLive(feed(350, NEW))
    expect(st.resolve().status).toBe('waiting')
    st.setStatic(feed(500, OLD))
    const r = st.resolve()
    expect(r.status).toBe('ready')
    expect(r.source).toBe('static')
    expect(r.feed.jobs).toHaveLength(500)
    expect(r.note).toBe('live-smaller')
  })

  it('shows the snapshot at once and upgrades when live turns out better', () => {
    const st = createFeedState({ liveEnabled: true })
    st.setStatic(feed(500, OLD))
    const first = st.resolve()
    expect(first.status).toBe('ready')
    expect(first.source).toBe('static')
    // No explanation while the live answer is still pending.
    expect(first.note).toBe('')
    st.setLive(feed(600, NEW))
    const second = st.resolve()
    expect(second.source).toBe('api')
    expect(second.feed.jobs).toHaveLength(600)
  })

  it('waits for live when the snapshot failed', () => {
    const st = createFeedState({ liveEnabled: true })
    st.setStatic(null, 'HTTP 404')
    expect(st.resolve().status).toBe('waiting')
    st.setLive(feed(40, NEW))
    const r = st.resolve()
    expect(r.status).toBe('ready')
    expect(r.source).toBe('api')
  })

  it('waits for live when the snapshot has no jobs', () => {
    const st = createFeedState({ liveEnabled: true })
    st.setStatic({ jobs: [], exported_at: OLD })
    expect(st.resolve().status).toBe('waiting')
    st.setLive(feed(5, NEW))
    expect(st.resolve().source).toBe('api')
  })

  it('reports the snapshot error when nothing loads', () => {
    const st = createFeedState({ liveEnabled: true })
    st.setStatic(null, 'HTTP 404')
    st.setLive(null)
    const r = st.resolve()
    expect(r.status).toBe('error')
    expect(r.error).toBe('HTTP 404')
  })

  it('gives a plain error when no source has jobs and none reported a reason', () => {
    const st = createFeedState({ liveEnabled: true })
    st.setStatic({ jobs: [] })
    st.setLive({ jobs: [] })
    const r = st.resolve()
    expect(r.status).toBe('error')
    expect(r.error).toMatch(/no jobs/i)
  })

  it('calls the snapshot static-only when there is no live server', () => {
    const st = createFeedState({ liveEnabled: false })
    expect(st.resolve().status).toBe('waiting')
    st.setStatic(feed(500, OLD))
    const r = st.resolve()
    expect(r.status).toBe('ready')
    expect(r.source).toBe('static-only')
  })

  it('a later failed live check falls back to the snapshot', () => {
    const st = createFeedState({ liveEnabled: true })
    st.setStatic(feed(500, OLD))
    st.setLive(feed(600, NEW))
    expect(st.resolve().source).toBe('api')
    st.setLive(null)
    const r = st.resolve()
    expect(r.source).toBe('static')
    expect(r.note).toBe('live-unavailable')
  })

  it('knows whether the snapshot is already loaded', () => {
    const st = createFeedState({ liveEnabled: true })
    expect(st.hasStatic()).toBe(false)
    st.setStatic(null, 'HTTP 500')
    expect(st.hasStatic()).toBe(false)
    st.setStatic(feed(3, OLD))
    expect(st.hasStatic()).toBe(true)
  })
})
