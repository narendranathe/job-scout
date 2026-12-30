import { describe, it, expect } from 'vitest'
import {
  PRIORITY_KEY, defaultPriority, readPriority, writePriority, copyServerPriority,
  knownCompanies, findCompany, priorityIndex, addCompany,
} from './priority.js'
import { DEFAULT_SCORE_WEIGHTS } from './jobConstants.js'

function memory(seed = {}) {
  const data = { ...seed }
  return {
    data,
    getItem: (k) => (k in data ? data[k] : null),
    setItem: (k, v) => { data[k] = v },
    removeItem: (k) => { delete data[k] },
  }
}

const blocked = () => {
  const fail = () => { throw new Error('blocked') }
  return { getItem: fail, setItem: fail, removeItem: fail }
}

const full = (seed) => ({ ...memory(seed), setItem: () => { throw new Error('full') } })

const saved = (value) => memory({ [PRIORITY_KEY]: typeof value === 'string' ? value : JSON.stringify(value) })

const weights = { ...DEFAULT_SCORE_WEIGHTS, skills: 80, role_fit: 10, logistics: 5, company_tier: 0 }

describe('lib/priority: read and write', () => {
  it('uses the key jobscout_priority', () => {
    expect(PRIORITY_KEY).toBe('jobscout_priority')
  })

  it('reads null when nothing is saved', () => {
    expect(readPriority(memory())).toBeNull()
  })

  it('writes {v:1, mode, weights, companies} and reads it back', () => {
    const s = memory()
    writePriority({ mode: 'hard_sort', weights, companies: ['Stripe', 'Globex'] }, s)
    expect(JSON.parse(s.data[PRIORITY_KEY])).toEqual({ v: 1, mode: 'hard_sort', weights, companies: ['Stripe', 'Globex'] })
    expect(readPriority(s)).toEqual({ mode: 'hard_sort', weights, companies: ['Stripe', 'Globex'] })
  })

  it('keeps an emptied list as something saved', () => {
    const s = memory()
    writePriority({ ...defaultPriority(), companies: [] }, s)
    expect(readPriority(s)).toEqual(defaultPriority())
  })

  it('the default is score boost, the default sliders and no companies', () => {
    expect(defaultPriority()).toEqual({ mode: 'score_boost', weights: { ...DEFAULT_SCORE_WEIGHTS }, companies: [] })
  })

  it('bad JSON or a record of another shape counts as nothing saved', () => {
    for (const bad of ['{not json', 'null', '7', '"text"', '[]', '{}', '{"v":2,"companies":[]}', '{"v":1,"companies":"Stripe"}']) {
      expect(readPriority(saved(bad)), bad).toBeNull()
    }
  })

  it('repairs a bad mode, bad slider values and junk in the list', () => {
    const s = saved({
      v: 1,
      mode: 'sideways',
      weights: { skills: 'lots', role_fit: -4, logistics: 1000, company_tier: 3, extra: 9 },
      companies: [' Stripe ', '', null, 7, 'stripe', 'Globex'],
    })
    expect(readPriority(s)).toEqual({
      mode: 'score_boost',
      weights: { ...DEFAULT_SCORE_WEIGHTS, company_tier: 3 },
      companies: ['Stripe', 'Globex'],
    })
  })

  it('never throws on blocked, full or missing storage', () => {
    for (const s of [blocked(), full(), null]) {
      expect(readPriority(s)).toBeNull()
      expect(() => writePriority(defaultPriority(), s)).not.toThrow()
    }
  })
})

describe('lib/priority: the one-time copy of the server list', () => {
  // The shape older dashboards posted to the server.
  const profile = {
    priority_companies: [{ name: 'Stripe', status: 'pending' }, { name: 'Globex', status: 'active' }],
    priority_mode: 'hard_sort',
    score_weights: weights,
  }
  const copied = { mode: 'hard_sort', weights, companies: ['Stripe', 'Globex'] }

  it('copies the list, mode and sliders into a browser with nothing saved', () => {
    const s = memory()
    expect(copyServerPriority(profile, s)).toEqual(copied)
    expect(readPriority(s)).toEqual(copied)
  })

  it('also reads the fields when the server sends them as JSON text', () => {
    const s = memory()
    const asText = {
      priority_companies: JSON.stringify(profile.priority_companies),
      priority_mode: 'hard_sort',
      score_weights: JSON.stringify(weights),
    }
    expect(copyServerPriority(asText, s)).toEqual(copied)
  })

  it('copies only once', () => {
    const s = memory()
    copyServerPriority(profile, s)
    expect(copyServerPriority({ ...profile, priority_companies: ['Initech'] }, s)).toBeNull()
    expect(readPriority(s)).toEqual(copied)
  })

  it('never replaces a saved list, not even an emptied one', () => {
    const s = memory()
    writePriority(defaultPriority(), s)
    expect(copyServerPriority(profile, s)).toBeNull()
    expect(readPriority(s).companies).toEqual([])
  })

  it('writes nothing without a profile or when the server holds only defaults', () => {
    const serverDefaults = {
      priority_companies: [],
      priority_mode: 'score_boost',
      score_weights: { ...DEFAULT_SCORE_WEIGHTS },
    }
    for (const p of [null, undefined, {}, serverDefaults, { priority_companies: 'junk{', score_weights: 'junk{' }]) {
      const s = memory()
      expect(copyServerPriority(p, s)).toBeNull()
      expect(s.data).toEqual({})
    }
  })

  it('copies a changed mode or sliders even with an empty list', () => {
    expect(copyServerPriority({ priority_companies: [], priority_mode: 'hard_sort' }, memory()).mode).toBe('hard_sort')
    expect(copyServerPriority({ score_weights: weights }, memory()).weights).toEqual(weights)
  })

  it('still answers the copy when storage is blocked', () => {
    expect(copyServerPriority(profile, blocked())).toEqual(copied)
  })
})

describe('lib/priority: known companies', () => {
  const jobs = [{ company: 'Globex' }, { company: 'Globex' }, { company: 'stripe' }, { company: '' }, {}]
  const roster = [{ name: 'Stripe', tier: 0, job_count_30d: 9 }, { name: 'Jane Street', tier: 1, job_count_30d: 0 }]

  it('are the companies in the feed plus the roster, one each', () => {
    const known = knownCompanies(jobs, roster)
    expect(known.map((c) => c.name).sort()).toEqual(['Globex', 'Jane Street', 'Stripe'])
    // The roster spelling wins, and the count is the number of jobs in the feed.
    expect(findCompany('STRIPE', known)).toEqual({ name: 'Stripe', tier: 0, job_count: 1 })
    expect(findCompany('globex', known).job_count).toBe(2)
    expect(findCompany('jane street', known).job_count).toBe(0)
  })

  it('come from the feed alone when the roster never answered', () => {
    expect(knownCompanies(jobs, []).map((c) => c.name)).toEqual(['Globex', 'stripe'])
    expect(knownCompanies(undefined, undefined)).toEqual([])
  })

  it('are found by the whole name only, ignoring case and outer spaces', () => {
    const known = knownCompanies(jobs, roster)
    expect(findCompany('  jane street ', known).name).toBe('Jane Street')
    expect(findCompany('Jane', known)).toBeUndefined()
    expect(findCompany('', known)).toBeUndefined()
  })
})

describe('lib/priority: adding a company', () => {
  const known = knownCompanies([{ company: 'Stripe' }], [])

  it('trims the name and stores the known spelling', () => {
    expect(addCompany(['Globex'], '  stripe ', known)).toEqual({ companies: ['Globex', 'Stripe'], name: 'Stripe', added: true })
  })

  it('keeps an unknown name as typed', () => {
    expect(addCompany([], ' Initech Labs ', known)).toEqual({ companies: ['Initech Labs'], name: 'Initech Labs', added: true })
  })

  it('ignores case when looking for a duplicate and answers the listed spelling', () => {
    const list = ['Stripe']
    expect(addCompany(list, ' STRIPE', known)).toEqual({ companies: list, name: 'Stripe', added: false })
  })

  it('adds nothing for a blank name', () => {
    expect(addCompany(['Stripe'], '   ', known)).toEqual({ companies: ['Stripe'], name: '', added: false })
  })

  it('finds the place of a company in the list by name, ignoring case', () => {
    expect(priorityIndex('globex', ['Stripe', 'Globex'])).toBe(1)
    expect(priorityIndex('Initech', ['Stripe'])).toBe(-1)
    expect(priorityIndex('', ['Stripe'])).toBe(-1)
    expect(priorityIndex(undefined, ['Stripe'])).toBe(-1)
  })
})
