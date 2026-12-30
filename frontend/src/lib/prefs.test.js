import { describe, it, expect } from 'vitest'
import {
  THEME_KEY,
  SORT_KEY,
  BASE_TABS,
  readTheme,
  saveTheme,
  readSort,
  saveSort,
  HIDE_NO_SPONSORSHIP_KEY,
  readHideNoSponsorship,
  saveHideNoSponsorship,
  tabFromHash,
  readTabFromLocation,
  writeTabHash,
} from './prefs.js'

function memoryStorage(initial = {}) {
  const data = { ...initial }
  return {
    data,
    getItem: (k) => (k in data ? data[k] : null),
    setItem: (k, v) => { data[k] = String(v) },
    removeItem: (k) => { delete data[k] },
  }
}

const blockedStorage = () => {
  const fail = () => { throw new Error('storage is blocked') }
  return { getItem: fail, setItem: fail, removeItem: fail }
}

const mediaDark = (dark) => (query) => ({ matches: dark && query === '(prefers-color-scheme: dark)' })

describe('lib/prefs: theme', () => {
  it('defaults to light when nothing is saved and there is no matchMedia', () => {
    expect(readTheme(memoryStorage(), null)).toBe('light')
  })

  it('follows the system setting when nothing is saved', () => {
    expect(readTheme(memoryStorage(), mediaDark(true))).toBe('dark')
    expect(readTheme(memoryStorage(), mediaDark(false))).toBe('light')
  })

  it('a saved value wins over the system setting', () => {
    expect(readTheme(memoryStorage({ [THEME_KEY]: 'light' }), mediaDark(true))).toBe('light')
    expect(readTheme(memoryStorage({ [THEME_KEY]: 'dark' }), mediaDark(false))).toBe('dark')
  })

  it('an unknown saved value is ignored', () => {
    expect(readTheme(memoryStorage({ [THEME_KEY]: 'purple' }), mediaDark(true))).toBe('dark')
    expect(readTheme(memoryStorage({ [THEME_KEY]: '' }), null)).toBe('light')
  })

  it('a matchMedia that throws or returns nothing falls back to light', () => {
    expect(readTheme(memoryStorage(), () => { throw new Error('nope') })).toBe('light')
    expect(readTheme(memoryStorage(), () => null)).toBe('light')
  })

  it('blocked storage falls back to the system setting and never throws', () => {
    expect(readTheme(blockedStorage(), mediaDark(true))).toBe('dark')
    expect(() => saveTheme('dark', blockedStorage())).not.toThrow()
  })

  it('saves only light or dark', () => {
    const s = memoryStorage()
    saveTheme('dark', s)
    expect(s.data[THEME_KEY]).toBe('dark')
    saveTheme('light', s)
    expect(s.data[THEME_KEY]).toBe('light')
    saveTheme('purple', s)
    expect(s.data[THEME_KEY]).toBe('light')
  })
})

describe('lib/prefs: sort order', () => {
  it('defaults to relevance', () => {
    expect(readSort(memoryStorage())).toBe('relevance')
  })

  it('returns a saved known value', () => {
    for (const v of ['relevance', 'salary', 'date']) {
      expect(readSort(memoryStorage({ [SORT_KEY]: v }))).toBe(v)
    }
  })

  it('ignores an unknown saved value', () => {
    expect(readSort(memoryStorage({ [SORT_KEY]: 'random' }))).toBe('relevance')
    expect(readSort(memoryStorage({ [SORT_KEY]: 'constructor' }))).toBe('relevance')
  })

  it('saves a known value and ignores an unknown one', () => {
    const s = memoryStorage()
    saveSort('salary', s)
    expect(s.data[SORT_KEY]).toBe('salary')
    saveSort('random', s)
    expect(s.data[SORT_KEY]).toBe('salary')
  })

  it('blocked storage gives the default and never throws', () => {
    expect(readSort(blockedStorage())).toBe('relevance')
    expect(() => saveSort('date', blockedStorage())).not.toThrow()
  })
})

describe('lib/prefs: tab in the URL hash', () => {
  it('knows every dashboard tab, and profile', () => {
    expect(BASE_TABS[0]).toBe('jobs')
    expect(tabFromHash('#tracker')).toBe('tracker')
    expect(tabFromHash('#profile')).toBe('profile')
    for (const tab of BASE_TABS) expect(tabFromHash('#' + tab)).toBe(tab)
  })

  it('ignores an empty, unknown or odd hash', () => {
    for (const h of ['', '#', '#nope', '#Tracker', '#tracker/extra', '#constructor', '#__proto__', null, undefined, 5]) {
      expect(tabFromHash(h)).toBeNull()
    }
  })

  it('reads the tab from a location', () => {
    expect(readTabFromLocation({ hash: '#vault' })).toBe('vault')
    expect(readTabFromLocation({ hash: '#bogus' })).toBeNull()
    expect(readTabFromLocation({})).toBeNull()
    expect(readTabFromLocation(null)).toBeNull()
  })

  function fakeWindow(hash = '') {
    const calls = []
    const win = {
      location: { hash, pathname: '/job-scout/', search: '?x=1' },
      history: {
        state: { s: 1 },
        replaceState: (state, _title, url) => {
          calls.push({ state, url })
          win.location.hash = url.slice(url.indexOf('#'))
        },
      },
    }
    return { win, calls }
  }

  it('writes the tab with replaceState and keeps path and query', () => {
    const { win, calls } = fakeWindow('')
    writeTabHash('tracker', win)
    expect(calls).toEqual([{ state: { s: 1 }, url: '/job-scout/?x=1#tracker' }])
  })

  it('does not write when the hash already says so', () => {
    const { win, calls } = fakeWindow('#tracker')
    writeTabHash('tracker', win)
    expect(calls).toEqual([])
  })

  it('leaves the URL clean for the default tab when there is no hash', () => {
    const { win, calls } = fakeWindow('')
    writeTabHash('jobs', win)
    expect(calls).toEqual([])
  })

  it('writes the default tab when coming back from another one', () => {
    const { win, calls } = fakeWindow('#tracker')
    writeTabHash('jobs', win)
    expect(calls.map((c) => c.url)).toEqual(['/job-scout/?x=1#jobs'])
  })

  it('never writes an unknown tab and never throws', () => {
    const { win, calls } = fakeWindow('')
    writeTabHash('nope', win)
    expect(calls).toEqual([])
    const broken = { location: { hash: '' }, history: { replaceState: () => { throw new Error('SecurityError') } } }
    expect(() => writeTabHash('vault', broken)).not.toThrow()
    expect(() => writeTabHash('vault', null)).not.toThrow()
  })
})

describe('lib/prefs: hiding postings without sponsorship', () => {
  it('is off when nothing is saved or the saved value is unknown', () => {
    expect(readHideNoSponsorship(memoryStorage())).toBe(false)
    expect(readHideNoSponsorship(memoryStorage({ [HIDE_NO_SPONSORSHIP_KEY]: 'yes' }))).toBe(false)
  })

  it('remembers the choice either way', () => {
    const storage = memoryStorage()
    saveHideNoSponsorship(true, storage)
    expect(readHideNoSponsorship(storage)).toBe(true)
    saveHideNoSponsorship(false, storage)
    expect(readHideNoSponsorship(storage)).toBe(false)
  })

  it('blocked storage reads as off and never throws', () => {
    expect(readHideNoSponsorship(blockedStorage())).toBe(false)
    expect(() => saveHideNoSponsorship(true, blockedStorage())).not.toThrow()
  })
})

