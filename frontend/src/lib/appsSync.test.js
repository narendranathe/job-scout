import { describe, it, expect } from 'vitest'
import {
  mergeApplications, rowsToResend, toCsv, parseBackup, buildBackup,
  backupFileName, chunkRows, restoredNotice, importedNotice, CSV_COLUMNS,
} from './appsSync.js'

const row = (id, extra = {}) => ({
  external_id: id,
  title: `Role ${id}`,
  company: 'Acme Labs',
  status: 'saved',
  updated_at: '2026-03-10T12:00:00.000Z',
  ...extra,
})

describe('mergeApplications', () => {
  it('adds server rows that are missing locally', () => {
    const merged = mergeApplications({ a: row('a') }, [row('b')])
    expect(Object.keys(merged).sort()).toEqual(['a', 'b'])
  })

  it('keeps local rows the server does not have', () => {
    const merged = mergeApplications({ a: row('a'), c: row('c') }, [row('b')])
    expect(Object.keys(merged).sort()).toEqual(['a', 'b', 'c'])
  })

  it('lets a newer server row replace an older local row', () => {
    const local = { a: row('a', { notes: 'local', updated_at: '2026-03-01T00:00:00.000Z' }) }
    const server = [row('a', { notes: 'server', updated_at: '2026-03-02T00:00:00.000Z' })]
    expect(mergeApplications(local, server).a.notes).toBe('server')
  })

  it('does not let an older server row overwrite a newer local row', () => {
    const local = { a: row('a', { notes: 'local', updated_at: '2026-03-05T00:00:00.000Z' }) }
    const server = [row('a', { notes: 'server', updated_at: '2026-03-02T00:00:00.000Z' })]
    expect(mergeApplications(local, server).a.notes).toBe('local')
  })

  it('keeps the local row when both have the same time', () => {
    const local = { a: row('a', { notes: 'local' }) }
    const server = [row('a', { notes: 'server' })]
    expect(mergeApplications(local, server).a.notes).toBe('local')
  })

  it('counts a missing updated_at as the oldest time', () => {
    const noStamp = (extra) => { const r = row('a', extra); delete r.updated_at; return r }
    // A local row with no time loses to a server row with one.
    expect(mergeApplications({ a: noStamp({ notes: 'local' }) }, [row('a', { notes: 'server' })]).a.notes).toBe('server')
    // A server row with no time loses to a local row with one.
    expect(mergeApplications({ a: row('a', { notes: 'local' }) }, [noStamp({ notes: 'server' })]).a.notes).toBe('local')
  })

  it('compares times as moments, not as text', () => {
    // The same minute written two ways, with the server one a second later.
    const local = { a: row('a', { notes: 'local', updated_at: '2026-03-10T12:00:00.000Z' }) }
    const server = [row('a', { notes: 'server', updated_at: '2026-03-10T07:00:01.250000-05:00' })]
    expect(mergeApplications(local, server).a.notes).toBe('server')
    const older = [row('a', { notes: 'server', updated_at: '2026-03-10T06:59:59-05:00' })]
    expect(mergeApplications(local, older).a.notes).toBe('local')
  })

  it('reads the Python style timestamp the server writes', () => {
    const local = { a: row('a', { notes: 'local', updated_at: '2026-03-10T12:00:00.100Z' }) }
    const server = [row('a', { notes: 'server', updated_at: '2026-03-10T12:00:00.123456+00:00' })]
    expect(mergeApplications(local, server).a.notes).toBe('server')
  })

  it('returns the winning row object itself and leaves the inputs alone', () => {
    const localRow = row('a', { updated_at: '2026-03-05T00:00:00.000Z' })
    const serverRow = row('b')
    const local = { a: localRow }
    const server = [serverRow]
    const merged = mergeApplications(local, server)
    expect(merged.a).toBe(localRow)
    expect(merged.b).toBe(serverRow)
    expect(Object.keys(local)).toEqual(['a'])
    expect(server).toHaveLength(1)
  })

  it('accepts a list for the local rows and ignores entries with no external_id', () => {
    const merged = mergeApplications([row('a'), { title: 'no id' }, null], [row('b'), {}, 'x'])
    expect(Object.keys(merged).sort()).toEqual(['a', 'b'])
  })

  it('copes with empty or missing input', () => {
    expect(mergeApplications(undefined, undefined)).toEqual({})
    expect(mergeApplications({}, null)).toEqual({})
    expect(Object.keys(mergeApplications(null, [row('a')]))).toEqual(['a'])
  })
})

describe('mergeApplications keeps the content_hash', () => {
  const older = '2026-03-01T00:00:00.000Z'
  const newer = '2026-03-02T00:00:00.000Z'

  it('takes it from the local row when the newer server row has none', () => {
    const local = { a: row('a', { notes: 'local', content_hash: 'h1', updated_at: older }) }
    const server = [row('a', { notes: 'server', content_hash: null, updated_at: newer })]
    expect(mergeApplications(local, server).a).toMatchObject({ notes: 'server', content_hash: 'h1' })
    // The inputs stay as they were.
    expect(server[0].content_hash).toBeNull()
  })

  it('takes it from the server row when the newer local row has none', () => {
    const local = { a: row('a', { notes: 'local', updated_at: newer }) }
    const server = [row('a', { notes: 'server', content_hash: 'h1', updated_at: older })]
    expect(mergeApplications(local, server).a).toMatchObject({ notes: 'local', content_hash: 'h1' })
    expect(local.a.content_hash).toBeUndefined()
  })

  it('leaves the winner its own content_hash', () => {
    const local = { a: row('a', { content_hash: 'mine', updated_at: newer }) }
    const server = [row('a', { content_hash: 'theirs', updated_at: older })]
    expect(mergeApplications(local, server).a).toBe(local.a)
  })
})

describe('rowsToResend', () => {
  it('returns every local row when the server list is empty', () => {
    const rows = rowsToResend({ a: row('a'), b: row('b') }, [])
    expect(rows.map((r) => r.external_id).sort()).toEqual(['a', 'b'])
  })

  it('returns only the rows the server lacks', () => {
    const rows = rowsToResend({ a: row('a'), b: row('b') }, [row('a')])
    expect(rows.map((r) => r.external_id)).toEqual(['b'])
  })

  it('returns a row the server holds with an older updated_at', () => {
    const local = { a: row('a', { updated_at: '2026-03-10T12:00:00.000Z' }) }
    const server = [row('a', { updated_at: '2026-03-09T12:00:00.000Z' })]
    expect(rowsToResend(local, server).map((r) => r.external_id)).toEqual(['a'])
  })

  it('does not return a row the server holds with the same or a newer updated_at', () => {
    const local = { a: row('a'), b: row('b', { updated_at: '2026-03-01T00:00:00.000Z' }) }
    const server = [row('a'), row('b', { updated_at: '2026-03-02T00:00:00.000Z' })]
    expect(rowsToResend(local, server)).toEqual([])
  })

  it('compares moments, so a different spelling of the same time is not resent', () => {
    const local = { a: row('a', { updated_at: '2026-03-10T12:00:00.000Z' }) }
    const server = [row('a', { updated_at: '2026-03-10T12:00:00+00:00' })]
    expect(rowsToResend(local, server)).toEqual([])
  })

  it('resends a local row with no updated_at only when the server lacks it', () => {
    const noStamp = (id) => { const r = row(id); delete r.updated_at; return r }
    const rows = rowsToResend({ a: noStamp('a'), b: noStamp('b') }, [row('a')])
    expect(rows.map((r) => r.external_id)).toEqual(['b'])
  })

  it('returns the local row objects and skips entries with no external_id', () => {
    const a = row('a')
    const rows = rowsToResend([a, { title: 'no id' }], [])
    expect(rows).toHaveLength(1)
    expect(rows[0]).toBe(a)
  })
})

describe('toCsv', () => {
  const header = 'company,title,status,saved_at,applied_at,updated_at,location,salary_min,salary_max,resume_version,url,notes'

  it('starts with the header row in the fixed column order', () => {
    expect(CSV_COLUMNS.join(',')).toBe(header)
    expect(toCsv([]).split('\n')[0]).toBe(header)
    expect(toCsv([])).toBe(header)
  })

  it('writes one line per row in column order', () => {
    const csv = toCsv([{
      company: 'Acme Labs', title: 'Data Engineer', status: 'applied',
      saved_at: '2026-03-01T00:00:00Z', applied_at: '2026-03-02T00:00:00Z',
      updated_at: '2026-03-03T00:00:00Z', location: 'Remote',
      salary_min: 100000, salary_max: 150000, resume_version: '_DE',
      url: 'https://example.com/1', notes: 'call back',
    }])
    expect(csv.split('\n')[1]).toBe(
      'Acme Labs,Data Engineer,applied,2026-03-01T00:00:00Z,2026-03-02T00:00:00Z,2026-03-03T00:00:00Z,Remote,100000,150000,_DE,https://example.com/1,call back',
    )
  })

  it('leaves missing values empty', () => {
    const line = toCsv([{ company: 'Acme Labs', title: 'Engineer', applied_at: null }]).split('\n')[1]
    expect(line).toBe('Acme Labs,Engineer,,,,,,,,,,')
  })

  it('quotes commas, and doubles quotes inside quotes', () => {
    const csv = toCsv([{ company: 'Acme, Inc.', title: 'The "Data" Engineer', notes: 'plain' }])
    const line = csv.split('\n')[1]
    expect(line.startsWith('"Acme, Inc.","The ""Data"" Engineer",')).toBe(true)
    expect(line.endsWith(',plain')).toBe(true)
  })

  it('quotes values that hold line breaks and keeps the break inside the cell', () => {
    const csv = toCsv([{ company: 'Acme', title: 'Engineer', notes: 'line one\nline two\r\nline three' }])
    expect(csv.endsWith('"line one\nline two\r\nline three"')).toBe(true)
  })

  it('stops spreadsheet formulas by putting an apostrophe in front', () => {
    for (const bad of ['=SUM(A1:A9)', '+1+1', '-2+3', '@cmd', '=HYPERLINK("http://example.com")']) {
      const line = toCsv([{ company: 'Acme', title: 'Engineer', notes: bad }]).split('\n')[1]
      const cell = line.slice(line.lastIndexOf(',') + 1)
      expect(cell.replace(/^"/, '').startsWith("'" + bad[0])).toBe(true)
    }
  })

  it('guards the other columns too, and still quotes the guarded value', () => {
    const csv = toCsv([{ company: '=1+1', title: '+x,y' }])
    expect(csv.split('\n')[1].startsWith(`'=1+1,"'+x,y",`)).toBe(true)
  })

  it('does not touch values that only contain those characters later on', () => {
    const line = toCsv([{ company: 'A=B', title: 'a+b', notes: 'x-y@z' }]).split('\n')[1]
    expect(line).toBe('A=B,a+b,,,,,,,,,,x-y@z')
  })

  it('writes zero and other numbers as plain digits', () => {
    const line = toCsv([{ company: 'Acme', title: 'T', salary_min: 0, salary_max: 90000 }]).split('\n')[1]
    expect(line).toBe('Acme,T,,,,,,0,90000,,,')
  })
})

describe('parseBackup', () => {
  it('reads the backup file format', () => {
    const text = JSON.stringify(buildBackup([row('a'), row('b')]))
    const { rows, rejected, error } = parseBackup(text)
    expect(error).toBeUndefined()
    expect(rows.map((r) => r.external_id)).toEqual(['a', 'b'])
    expect(rejected).toBe(0)
  })

  it('reads a bare list, the shape the server export returns', () => {
    const { rows, rejected } = parseBackup(JSON.stringify([row('a'), row('b'), row('c')]))
    expect(rows).toHaveLength(3)
    expect(rejected).toBe(0)
  })

  it('reads an object with an applications list', () => {
    const { rows } = parseBackup(JSON.stringify({ applications: [row('a')] }))
    expect(rows.map((r) => r.external_id)).toEqual(['a'])
  })

  it('drops rows without an external_id and counts them', () => {
    const text = JSON.stringify([row('a'), { title: 'no id' }, { external_id: '' }, { external_id: 7 }, 'text', null, row('b')])
    const { rows, rejected } = parseBackup(text)
    expect(rows.map((r) => r.external_id)).toEqual(['a', 'b'])
    expect(rejected).toBe(5)
  })

  it('drops removed rows and rows with a status the tracker does not know', () => {
    const text = JSON.stringify([row('a'), row('b', { status: 'removed' }), row('c', { status: 'archived' })])
    const { rows, rejected } = parseBackup(text)
    expect(rows.map((r) => r.external_id)).toEqual(['a'])
    expect(rejected).toBe(2)
  })

  it('gives a row with no status the status saved without changing the input', () => {
    const input = { external_id: 'a', title: 'T', company: 'C' }
    const { rows } = parseBackup(JSON.stringify([input]))
    expect(rows[0].status).toBe('saved')
    expect(input.status).toBeUndefined()
  })

  it('accepts a file that starts with a byte order mark', () => {
    const { rows } = parseBackup('\uFEFF' + JSON.stringify([row('a')]))
    expect(rows).toHaveLength(1)
  })

  it('says what is wrong with a file that is not JSON', () => {
    const result = parseBackup('this is not json')
    expect(result.rows).toEqual([])
    expect(result.error).toMatch(/not a valid JSON file/i)
  })

  it('says what is wrong with JSON of the wrong shape', () => {
    for (const text of ['42', '"text"', 'null', '{"jobs": []}', '{"applications": "x"}']) {
      const result = parseBackup(text)
      expect(result.rows).toEqual([])
      expect(result.error).toMatch(/list of saved jobs/i)
    }
  })

  it('says so when the file is empty', () => {
    expect(parseBackup('   ').error).toMatch(/empty/i)
    expect(parseBackup(undefined).error).toMatch(/empty/i)
  })

  it('round trips what buildBackup writes', () => {
    const rows = [row('a', { notes: 'hello, "world"\nline two' }), row('b', { salary_min: 90000 })]
    const back = parseBackup(JSON.stringify(buildBackup(rows)))
    expect(back.rows).toEqual(rows)
  })
})

describe('backup helpers', () => {
  it('buildBackup labels the file and lists the rows', () => {
    const backup = buildBackup([row('a')], new Date('2026-03-10T12:00:00Z'))
    expect(backup.format).toBe('jobscout-applications')
    expect(backup.version).toBe(1)
    expect(backup.exported_at).toBe('2026-03-10T12:00:00.000Z')
    expect(backup.applications).toHaveLength(1)
  })

  it('names files with the day', () => {
    const day = new Date('2026-03-10T23:59:00Z')
    expect(backupFileName('json', day)).toBe('applications-2026-03-10.json')
    expect(backupFileName('csv', day)).toBe('applications-2026-03-10.csv')
  })

  it('words the notices in plain terms', () => {
    expect(restoredNotice(3)).toBe('Restored 3 saved jobs to the server.')
    expect(restoredNotice(1)).toBe('Restored 1 saved job to the server.')
    expect(importedNotice(4, 2)).toBe('Imported 4, skipped 2.')
  })

  it('chunkRows splits a list into batches', () => {
    expect(chunkRows([1, 2, 3, 4, 5], 2)).toEqual([[1, 2], [3, 4], [5]])
    expect(chunkRows([], 2)).toEqual([])
  })
})
