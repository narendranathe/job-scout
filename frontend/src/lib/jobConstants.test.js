import { describe, it, expect } from 'vitest'
import {
  jobFitTone, skillsMatchedText, isInProcessStatus, statusPill, offersSponsorship, refusesSponsorship,
  ATS_META,
} from './jobConstants.js'

const theme = { ok: '#0a0', wm: '#fa0', er: '#a00' }

describe('jobFitTone bands', () => {
  // The combined fit score rarely goes above about 71 percent, so the bands
  // are 60 and 40, not 75 and 50.
  it('60 and above is strong', () => {
    expect(jobFitTone(60, theme).label).toBe('Strong')
    expect(jobFitTone(71, theme).label).toBe('Strong')
    expect(jobFitTone(100, theme).label).toBe('Strong')
  })

  it('40 to 59 is moderate', () => {
    expect(jobFitTone(59, theme).label).toBe('Moderate')
    expect(jobFitTone(40, theme).label).toBe('Moderate')
  })

  it('below 40 is weak', () => {
    expect(jobFitTone(39, theme).label).toBe('Weak')
    expect(jobFitTone(0, theme).label).toBe('Weak')
  })

  it('carries a non-colour cue for every band', () => {
    for (const pct of [10, 45, 80]) {
      const tone = jobFitTone(pct, theme)
      expect(tone.icon).toBeTruthy()
      expect(tone.label).toBeTruthy()
    }
  })

  it('uses the theme colour for each band', () => {
    expect(jobFitTone(70, theme).fg).toBe(theme.ok)
    expect(jobFitTone(50, theme).fg).toBe(theme.wm)
    expect(jobFitTone(10, theme).fg).toBe(theme.er)
  })
})

describe('skillsMatchedText', () => {
  it('says how many of the job skills the resume covers', () => {
    expect(skillsMatchedText(4, 6)).toBe('skills matched 4 of 6')
  })

  it('is empty when the job names no known skills', () => {
    expect(skillsMatchedText(0, 0)).toBe('')
    expect(skillsMatchedText(undefined, undefined)).toBe('')
    expect(skillsMatchedText(null, null)).toBe('')
  })

  it('handles a zero match', () => {
    expect(skillsMatchedText(0, 5)).toBe('skills matched 0 of 5')
  })
})

describe('application status helpers', () => {
  it('applied, interview and offer count as in process', () => {
    expect(isInProcessStatus('applied')).toBe(true)
    expect(isInProcessStatus('interview')).toBe(true)
    expect(isInProcessStatus('offer')).toBe(true)
  })

  it('saved, rejected and missing do not', () => {
    expect(isInProcessStatus('saved')).toBe(false)
    expect(isInProcessStatus('rejected')).toBe(false)
    expect(isInProcessStatus(null)).toBe(false)
    expect(isInProcessStatus(undefined)).toBe(false)
    expect(isInProcessStatus('removed')).toBe(false)
  })

  it('statusPill labels the states a card shows', () => {
    expect(statusPill('applied').label).toBe('Applied')
    expect(statusPill('interview').label).toBe('Interview')
    expect(statusPill('offer').label).toBe('Offer')
    expect(statusPill('rejected').label).toBe('Pass')
  })

  it('statusPill is null for states a card does not show', () => {
    expect(statusPill('saved')).toBe(null)
    expect(statusPill(null)).toBe(null)
    expect(statusPill('removed')).toBe(null)
  })
})

describe('what a posting says about visa sponsorship', () => {
  it('reads only the value in the feed', () => {
    expect([-1, 0, 1].map((sponsorship) => offersSponsorship({ sponsorship }))).toEqual([false, false, true])
    expect([-1, 0, 1].map((sponsorship) => refusesSponsorship({ sponsorship }))).toEqual([true, false, false])
  })

  it('guesses nothing from the employer or the description', () => {
    const job = { company: 'Google', description: 'H1B visa sponsor. No sponsorship.' }
    expect(offersSponsorship(job)).toBe(false)
    expect(refusesSponsorship(job)).toBe(false)
  })
})

describe('board labels', () => {
  it('names Eightfold postings instead of showing them as Other', () => {
    expect(ATS_META.eightfold.l).toBe('Eightfold')
    expect(ATS_META.eightfold.c).toMatch(/^#[0-9A-F]{6}$/i)
  })
})
