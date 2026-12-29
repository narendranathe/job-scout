import { describe, it, expect } from 'vitest'
import { readItem, writeItem, removeItem } from './safeStorage.js'

const blocked = () => {
  const fail = () => { throw new Error('blocked') }
  return { getItem: fail, setItem: fail, removeItem: fail }
}

describe('lib/safeStorage', () => {
  it('reads, writes and removes on a working storage', () => {
    const data = {}
    const s = {
      getItem: (k) => (k in data ? data[k] : null),
      setItem: (k, v) => { data[k] = v },
      removeItem: (k) => { delete data[k] },
    }
    writeItem(s, 'k', 42)
    expect(readItem(s, 'k')).toBe('42')
    removeItem(s, 'k')
    expect(readItem(s, 'k')).toBeNull()
  })

  it('a missing key reads as null, also when the storage answers undefined', () => {
    expect(readItem({ getItem: () => undefined }, 'k')).toBeNull()
  })

  it('never throws on a blocked or missing storage', () => {
    for (const s of [blocked(), null, undefined]) {
      expect(readItem(s, 'k')).toBeNull()
      expect(() => writeItem(s, 'k', 1)).not.toThrow()
      expect(() => removeItem(s, 'k')).not.toThrow()
    }
  })
})
