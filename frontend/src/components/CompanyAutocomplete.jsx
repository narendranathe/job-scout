/**
 * A text box that suggests company names.
 *
 * On its own it is the job search box: picking a suggestion searches for it,
 * and a known company typed in full that is not in the priority list can be
 * added. With ``addMode`` it is the field that adds to the priority list:
 * picking or pressing Enter adds, a name nobody knows is allowed, and Escape
 * closes it.
 *
 * Props:
 *   - value, onChange: the text
 *   - known: [{name, job_count, tier}] the companies to suggest
 *   - listed: names already in the priority list (search box only)
 *   - onAddToPriority(name): add a company
 *   - onCancel: close the field (add mode only)
 */
import { useState, useEffect, useRef, useMemo } from 'react'
import { findCompany, priorityIndex } from '../lib/priority.js'

const TIER_LABELS = { 0: 'Platinum', 1: 'T1', 2: 'T2', 3: 'T3' }

function avatarColor(name) {
  let h = 0
  for (let i = 0; i < name.length; i++) h = name.charCodeAt(i) + ((h << 5) - h)
  const palette = ['#e74c3c','#3498db','#2ecc71','#9b59b6','#f39c12','#1abc9c','#e67e22','#34495e']
  return palette[Math.abs(h) % palette.length]
}

function ranked(query, roster) {
  if (!query) return []
  const q = query.toLowerCase()
  const prefix = roster.filter(c => c.name.toLowerCase().startsWith(q))
  const sub = roster.filter(c => !c.name.toLowerCase().startsWith(q) && c.name.toLowerCase().includes(q))
  const byCount = (a, b) => (b.job_count || 0) - (a.job_count || 0)
  return [...prefix.sort(byCount), ...sub.sort(byCount)].slice(0, 8)
}

function Bold({ text, query }) {
  const i = text.toLowerCase().indexOf(query.toLowerCase())
  if (i === -1) return <>{text}</>
  return <>{text.slice(0, i)}<strong>{text.slice(i, i + query.length)}</strong>{text.slice(i + query.length)}</>
}

export default function CompanyAutocomplete({ value, onChange, known = [], listed = [], style, inputStyle, onAddToPriority, onCancel, addMode = false, t }) {
  const [open, setOpen] = useState(false)
  const [hi, setHi] = useState(-1)
  const ref = useRef(null)

  const typed = value.trim()
  const suggestions = useMemo(() => ranked(typed, known), [typed, known])
  const exact = findCompany(typed, known)
  // The name the "+ Add" row offers. The add field offers new names as typed;
  // the search box only a whole known name, never a part of one.
  const offer = addMode
    ? (exact ? '' : typed)
    : (exact && priorityIndex(exact.name, listed) === -1 ? exact.name : '')
  const showAdd = Boolean(offer && onAddToPriority)

  // Total items count (for keyboard nav bounds)
  const itemCount = suggestions.length + (showAdd ? 1 : 0)

  useEffect(() => {
    const handler = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  const close = () => { setOpen(false); setHi(-1) }
  const add = (name) => { onAddToPriority(name); close() }
  const pick = (name) => {
    if (addMode) add(name)
    else { onChange(name); close() }
  }
  // A click on a row must not take the focus out of the add field.
  const press = (e, choose) => {
    if (addMode) e.preventDefault()
    choose()
  }

  const keyDown = (e) => {
    if (addMode && e.key === 'Escape') { e.preventDefault(); onCancel?.(); return }
    // Enter with no suggestion highlighted adds what is typed.
    if (addMode && e.key === 'Enter' && !(open && hi >= 0)) {
      e.preventDefault()
      if (typed) add(typed)
      return
    }
    if (!open) return
    if (e.key === 'ArrowDown') { e.preventDefault(); setHi(h => Math.min(h + 1, itemCount - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setHi(h => Math.max(h - 1, 0)) }
    else if (e.key === 'Escape') setOpen(false)
    else if (e.key === 'Enter' && hi >= 0) {
      e.preventDefault()
      if (hi < suggestions.length) pick(suggestions[hi].name)
      else if (showAdd) add(offer)
    }
  }

  const bg = t?.cd || '#fff'
  const border = t?.bd || '#e0e0e0'
  const tx = t?.tx || '#111'
  const txS = t?.txS || '#555'
  const hover = t?.acL || '#f5f5f5'
  const sh = t?.shS || '0 6px 16px rgba(0,0,0,0.1)'

  const dropStyle = {
    position: 'absolute', top: '100%', left: 0, right: 0, zIndex: 1000,
    background: bg, border: `1px solid ${border}`, borderRadius: 8,
    listStyle: 'none', margin: '4px 0 0', padding: '4px 0',
    boxShadow: sh, maxHeight: 340, overflowY: 'auto',
  }
  const rowStyle = (active) => ({
    padding: '7px 12px', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 8,
    background: active ? hover : 'transparent',
    color: tx,
  })

  return (
    <div ref={ref} style={{ position: 'relative', ...style }}>
      <input
        placeholder={addMode ? 'Company name' : 'Search jobs, skills, companies...'}
        aria-label={addMode ? 'Company name' : undefined}
        autoFocus={addMode}
        value={value}
        onChange={e => { onChange(e.target.value); setOpen(true); setHi(-1) }}
        onFocus={() => { if (value) setOpen(true) }}
        onKeyDown={keyDown}
        style={{ width: '100%', boxSizing: 'border-box', ...inputStyle }}
      />
      {open && itemCount > 0 && (
        <ul style={dropStyle}>
          {suggestions.map((co, i) => (
            <li key={co.name}
              style={rowStyle(hi === i)}
              onMouseDown={e => press(e, () => pick(co.name))}
              onMouseEnter={() => setHi(i)}
            >
              <span style={{
                width: 26, height: 26, borderRadius: '50%',
                background: avatarColor(co.name),
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                color: '#fff', fontSize: 11, fontWeight: 700, flexShrink: 0,
              }}>
                {co.name[0].toUpperCase()}
              </span>
              <span style={{ flex: 1, fontSize: 13, color: tx }}><Bold text={co.name} query={typed} /></span>
              {co.job_count > 0 && <span style={{ fontSize: 11, color: txS }}>{co.job_count} jobs</span>}
              {co.tier !== undefined && (
                <span style={{ fontSize: 10, color: txS, border: `1px solid ${border}`, borderRadius: 3, padding: '1px 4px' }}>
                  {TIER_LABELS[co.tier] ?? `T${co.tier}`}
                </span>
              )}
            </li>
          ))}
          {showAdd && (
            <li
              style={{ ...rowStyle(hi === suggestions.length), borderTop: suggestions.length > 0 ? `1px solid ${border}` : 'none', color: txS, fontSize: 13 }}
              onMouseDown={e => press(e, () => add(offer))}
              onMouseEnter={() => setHi(suggestions.length)}
            >
              {/* one child, so the row's flex gap does not split the sentence */}
              <span>+ Add <strong>{offer}</strong>{addMode ? '' : ' to my priority list'}</span>
            </li>
          )}
        </ul>
      )}
    </div>
  )
}
