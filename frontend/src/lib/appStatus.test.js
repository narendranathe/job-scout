import { describe, it, expect } from 'vitest'
import { jobStatuses } from './appStatus.js'

const job = (id, hash) => ({ external_id: id, content_hash: hash })
const app = (id, status, hash) => ({ external_id: id, status, content_hash: hash })
const apps = (...rows) => Object.fromEntries(rows.map((r) => [r.external_id, r]))

describe('jobStatuses', () => {
  it('matches a job by external_id', () => {
    const out = jobStatuses([job('a', 'h1'), job('b', 'h2')], apps(app('a', 'applied')))
    expect([...out]).toEqual([['a', 'applied']])
  })

  it('matches a republished posting by content_hash', () => {
    const out = jobStatuses([job('new-id', 'h1')], apps(app('old-id', 'interview', 'h1')))
    expect(out.get('new-id')).toBe('interview')
  })

  it('takes offer, interview, applied, saved, rejected in that order', () => {
    const order = ['offer', 'interview', 'applied', 'saved', 'rejected']
    for (let i = 0; i < order.length - 1; i++) {
      const weaker = order.slice(i + 1).map((status, n) => app(`w${n}`, status, 'h1'))
      // The strongest row wins whether it matches by id or only by hash.
      expect(jobStatuses([job('a', 'h1')], apps(app('a', order[i]), ...weaker)).get('a')).toBe(order[i])
      expect(jobStatuses([job('a', 'h1')], apps(app('a', order[i + 1]), app('z', order[i], 'h1'))).get('a')).toBe(order[i])
    }
  })

  it('ignores removed rows and statuses it does not know', () => {
    const rows = apps(app('a', 'removed', 'h1'), app('x', 'removed', 'h2'), app('b', 'ghosted'))
    expect(jobStatuses([job('a', 'h1'), job('b', 'h2')], rows).size).toBe(0)
    expect(jobStatuses([job('a', 'h1')], apps(app('a', 'removed'), app('y', 'saved', 'h1'))).get('a')).toBe('saved')
  })

  it('never matches on a missing content_hash', () => {
    const rows = apps(app('old', 'applied', ''), app('older', 'offer'), app('oldest', 'offer', null))
    expect(jobStatuses([job('a', ''), job('b', undefined), job('c', null)], rows).size).toBe(0)
  })

  it('copes with empty or damaged input', () => {
    expect(jobStatuses(undefined, undefined).size).toBe(0)
    expect(jobStatuses([job('a', 'h1')], { x: null, y: 'text' }).size).toBe(0)
  })
})
