/**
 * The priority company list: score boost or hard sort, drag to reorder,
 * remove, add, and the score sliders.
 *
 * Props:
 *   - companies: names, highest priority first
 *   - onCompaniesChange(names): after a remove or a reorder
 *   - onAddCompany(name) -> {name, added}
 *   - known: [{name, job_count, tier}] the companies with tracked jobs
 *   - mode, onModeChange, weights, onWeightsChange
 *   - t: theme tokens for the add field
 */
import { useState } from 'react'
import {
  DndContext, closestCenter, KeyboardSensor, PointerSensor,
  useSensor, useSensors,
} from '@dnd-kit/core'
import {
  SortableContext, sortableKeyboardCoordinates, useSortable,
  verticalListSortingStrategy, arrayMove,
} from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import ScoreWeightDials from './ScoreWeightDials'
import CompanyAutocomplete from './CompanyAutocomplete'
import { findCompany } from '../lib/priority.js'

function SortableRow({ name, noJobs, onRemove }) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: name })
  return (
    <div
      ref={setNodeRef}
      style={{
        transform: CSS.Transform.toString(transform),
        transition,
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        padding: '5px 0',
        opacity: isDragging ? 0.5 : 1,
      }}
    >
      <span
        {...attributes}
        {...listeners}
        title="Drag to reorder"
        style={{ cursor: 'grab', color: '#bbb', fontSize: 16, userSelect: 'none' }}
      >⠿</span>
      <span style={{ flex: 1, fontSize: 13 }}>{name}</span>
      {noJobs && (
        <span style={{ fontSize: 10, color: '#999', border: '1px solid #ddd', borderRadius: 3, padding: '1px 5px' }}>
          no jobs tracked
        </span>
      )}
      <button
        onClick={() => onRemove(name)}
        style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#bbb', fontSize: 16, lineHeight: 1, padding: '0 2px' }}
        title="Remove"
      >×</button>
    </div>
  )
}

export default function CompanyPriorityPanel({
  companies, onCompaniesChange, onAddCompany,
  mode, onModeChange,
  weights, onWeightsChange,
  known = [],
  t,
}) {
  const [open, setOpen] = useState(false)
  const [dialOpen, setDialOpen] = useState(false)
  const [adding, setAdding] = useState(false)
  const [draft, setDraft] = useState('')
  const [notice, setNotice] = useState('')

  const sensors = useSensors(
    useSensor(PointerSensor),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  )

  const handleDragEnd = ({ active, over }) => {
    if (!over || active.id === over.id) return
    onCompaniesChange(arrayMove(companies, companies.indexOf(active.id), companies.indexOf(over.id)))
  }

  const handleRemove = (name) => {
    onCompaniesChange(companies.filter(c => c !== name))
  }

  const type = (text) => {
    setDraft(text)
    setNotice('')
  }

  const add = (input) => {
    const { name, added } = onAddCompany(input)
    type('')
    if (!added && name) setNotice(`${name} is already in the list.`)
  }

  const closeAdd = () => {
    setAdding(false)
    type('')
  }

  const panelStyle = {
    border: '1px solid #e0e0e0',
    borderRadius: 8,
    marginBottom: 10,
    // No "overflow: hidden": it would cut off the suggestion list.
  }
  const headerStyle = {
    width: '100%', padding: '9px 12px', textAlign: 'left',
    background: 'none', border: 'none', cursor: 'pointer', color: 'inherit',
    fontWeight: 600, fontSize: 13, display: 'flex', justifyContent: 'space-between',
    alignItems: 'center',
  }
  const modeBtn = (m) => ({
    padding: '3px 11px', borderRadius: 12, border: '1px solid #ccc',
    cursor: 'pointer', fontSize: 11, fontWeight: 500,
    background: mode === m ? '#111' : '#fff',
    color: mode === m ? '#fff' : '#333',
  })

  const smallBtn = {
    padding: '5px 12px', borderRadius: 6, border: '1px dashed #ccc',
    background: '#fafafa', cursor: 'pointer', fontSize: 12, color: '#555',
  }

  return (
    <div style={panelStyle}>
      <button style={headerStyle} onClick={() => setOpen(o => !o)}>
        <span>Priority Companies{companies.length > 0 ? ` (${companies.length})` : ''}</span>
        <span style={{ color: '#aaa' }}>{open ? '▲' : '▼'}</span>
      </button>

      {open && (
        <div style={{ padding: '4px 12px 12px' }}>
          {/* Mode toggle */}
          <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
            <button style={modeBtn('score_boost')} aria-pressed={mode === 'score_boost'} onClick={() => onModeChange('score_boost')}>Score Boost</button>
            <button style={modeBtn('hard_sort')} aria-pressed={mode === 'hard_sort'} onClick={() => onModeChange('hard_sort')}>Hard Sort</button>
          </div>

          {/* Sorted list */}
          {companies.length === 0 ? (
            <p style={{ color: '#bbb', fontSize: 12, margin: '4px 0 8px' }}>No companies yet.</p>
          ) : (
            <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={handleDragEnd}>
              <SortableContext items={companies} strategy={verticalListSortingStrategy}>
                {companies.map(name => (
                  // Worked out here, so it is right once the company list loads.
                  <SortableRow key={name} name={name} onRemove={handleRemove}
                    noJobs={known.length > 0 && !findCompany(name, known)} />
                ))}
              </SortableContext>
            </DndContext>
          )}

          {/* Add a company */}
          {adding ? (
            <div style={{ marginTop: 6 }}>
              <div style={{ display: 'flex', gap: 6 }}>
                <CompanyAutocomplete
                  addMode
                  value={draft}
                  onChange={type}
                  known={known}
                  onAddToPriority={add}
                  onCancel={closeAdd}
                  style={{ flex: 1, minWidth: 0 }}
                  inputStyle={{ padding: '6px 10px', borderRadius: 6, border: `1px solid ${t?.bd || '#ccc'}`, background: t?.bg || '#fff', color: t?.tx || '#111', fontSize: 13 }}
                  t={t}
                />
                <button type="button" onClick={closeAdd} style={smallBtn}>Done</button>
              </div>
              <p role="status" style={{ margin: notice ? '4px 0 0' : 0, fontSize: 12, color: '#888' }}>{notice}</p>
            </div>
          ) : (
            <button
              onClick={() => setAdding(true)}
              style={{ ...smallBtn, marginTop: 6, width: '100%' }}
            >
              + Add company
            </button>
          )}

          {/* Weight dials */}
          <button
            onClick={() => setDialOpen(o => !o)}
            style={{ marginTop: 10, background: 'none', border: 'none', cursor: 'pointer', fontSize: 12, color: '#888', padding: 0 }}
          >
            {dialOpen ? '▲' : '▼'} Tune score weights
          </button>
          {dialOpen && <ScoreWeightDials weights={weights} onChange={onWeightsChange} />}
        </div>
      )}
    </div>
  )
}
