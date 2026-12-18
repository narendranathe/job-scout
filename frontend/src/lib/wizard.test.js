import { describe, it, expect, vi } from 'vitest'

// wizard.js reaches the API helpers, which import the Supabase module.
vi.mock('./supabase.js', () => ({
  authEnabled: false,
  supabase: null,
  currentAccessToken: null,
}))

import {
  isSetupPath,
  wizardReducer,
  initialWizardState,
  TOTAL_STEPS,
} from './wizard.js'

describe('isSetupPath', () => {
  it('isSetupPath honours a sub-path base', () => {
    expect(isSetupPath('/job-scout/setup', '/job-scout/')).toBe(true)
    expect(isSetupPath('/job-scout/setup/', '/job-scout/')).toBe(true)
    expect(isSetupPath('/job-scout/setup', '/job-scout')).toBe(true)
    expect(isSetupPath('/setup', '/job-scout/')).toBe(false)
    expect(isSetupPath('/job-scout/', '/job-scout/')).toBe(false)
    expect(isSetupPath('/job-scout/setup/extra', '/job-scout/')).toBe(false)
  })

  it('isSetupPath honours root base', () => {
    expect(isSetupPath('/setup', '/')).toBe(true)
    expect(isSetupPath('/setup/', '/')).toBe(true)
    expect(isSetupPath('/', '/')).toBe(false)
    expect(isSetupPath('/job-scout/setup', '/')).toBe(false)
  })

  it('isSetupPath treats a missing base as root', () => {
    expect(isSetupPath('/setup')).toBe(true)
    expect(isSetupPath('/setup', '')).toBe(true)
  })
})

describe('wizardReducer', () => {
  const reduce = (state, action) => wizardReducer(state, action)

  it('wizardReducer handles every action type', () => {
    let s = initialWizardState()
    expect(s.step).toBe(1)

    s = reduce(s, { type: 'NEXT' })
    expect(s.step).toBe(2)
    s = reduce(s, { type: 'BACK' })
    expect(s.step).toBe(1)
    s = reduce(s, { type: 'BACK' })
    expect(s.step).toBe(1)
    s = reduce(s, { type: 'GO_TO_STEP', step: 99 })
    expect(s.step).toBe(TOTAL_STEPS)
    s = reduce(s, { type: 'NEXT' })
    expect(s.step).toBe(TOTAL_STEPS)
    s = reduce(s, { type: 'GO_TO_STEP', step: -4 })
    expect(s.step).toBe(1)

    s = reduce(s, { type: 'TOGGLE_ROLE', roleKey: 'data_engineer' })
    expect(s.roles).toEqual(['data_engineer'])
    s = reduce(s, { type: 'TOGGLE_ROLE', roleKey: 'data_engineer' })
    expect(s.roles).toEqual([])

    s = reduce(s, { type: 'ADD_CUSTOM_ROLE', value: '  Platform Lead ' })
    expect(s.customRoles).toEqual(['Platform Lead'])
    expect(reduce(s, { type: 'ADD_CUSTOM_ROLE', value: 'Platform Lead' })).toBe(s)
    expect(reduce(s, { type: 'ADD_CUSTOM_ROLE', value: '   ' })).toBe(s)
    s = reduce(s, { type: 'REMOVE_CUSTOM_ROLE', value: 'Platform Lead' })
    expect(s.customRoles).toEqual([])

    s = reduce(s, { type: 'TOGGLE_PICKED_COMPANY', name: 'Acme' })
    expect(s.pickedCompanies).toEqual(['Acme'])
    expect(reduce(s, { type: 'ADD_TRACKED_COMPANY', name: 'Acme' })).toBe(s)
    s = reduce(s, { type: 'ADD_TRACKED_COMPANY', name: ' Globex ' })
    expect(s.trackedCompanies).toEqual(['Globex'])
    expect(reduce(s, { type: 'ADD_TRACKED_COMPANY', name: 'Globex' })).toBe(s)
    expect(reduce(s, { type: 'ADD_TRACKED_COMPANY', name: '' })).toBe(s)
    s = reduce(s, { type: 'REMOVE_TRACKED_COMPANY', name: 'Globex' })
    expect(s.trackedCompanies).toEqual([])
    s = reduce(s, { type: 'TOGGLE_PICKED_COMPANY', name: 'Acme' })
    expect(s.pickedCompanies).toEqual([])

    s = reduce(s, { type: 'TOGGLE_LOCATION', location: 'Remote' })
    expect(s.locations).toEqual(['Remote'])
    s = reduce(s, { type: 'TOGGLE_LOCATION', location: 'Remote' })
    expect(s.locations).toEqual([])
    s = reduce(s, { type: 'ADD_CUSTOM_LOCATION', value: ' Austin, TX ' })
    expect(s.locations).toEqual(['Austin, TX'])
    expect(reduce(s, { type: 'ADD_CUSTOM_LOCATION', value: 'Austin, TX' })).toBe(s)
    expect(reduce(s, { type: 'ADD_CUSTOM_LOCATION', value: '' })).toBe(s)

    s = reduce(s, { type: 'SET_MIN_COMP', value: '150000' })
    expect(s.minTotalComp).toBe(150000)
    s = reduce(s, { type: 'SET_MIN_COMP', value: -5 })
    expect(s.minTotalComp).toBe(0)
    s = reduce(s, { type: 'SET_MIN_COMP', value: 'abc' })
    expect(s.minTotalComp).toBe(0)

    s = reduce(s, { type: 'SET_SHOW_UNSALARIED', value: false })
    expect(s.showUnsalaried).toBe(false)

    s = reduce(s, { type: 'SET_UPLOADED_RESUME', versionKey: 'acme_de' })
    expect(s.uploadedResumeVersion).toBe('acme_de')

    s = reduce(s, { type: 'SET_PIN_SET' })
    expect(s.pinSet).toBe(true)
    s = reduce(s, { type: 'SET_SKIP_PIN_ACK' })
    expect(s.skipPinAcknowledged).toBe(true)

    s = reduce(s, { type: 'SAVE_START' })
    expect(s.saving).toBe(true)
    expect(s.saveError).toBeNull()
    s = reduce(s, { type: 'SAVE_FAIL', message: 'boom' })
    expect(s.saving).toBe(false)
    expect(s.saveError).toBe('boom')
    s = reduce(s, { type: 'SAVE_START' })
    s = reduce(s, { type: 'SAVE_OK' })
    expect(s.saving).toBe(false)
    expect(s.saveError).toBeNull()
  })

  it('an unknown action returns the same state object', () => {
    const s = initialWizardState()
    expect(wizardReducer(s, { type: 'NOT_A_REAL_ACTION' })).toBe(s)
  })
})
