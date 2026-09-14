import { useRef, useState } from 'react'
import PropTypes from 'prop-types'

/** Double-click editing from the reference grid, committed through revision-checked saves. */
export default function BankInlineCell({ value, display, label, type = 'text', options, alwaysSelect = false, disabled, onSave }) {
    const [editing, setEditing] = useState(false)
    const [draft, setDraft] = useState('')
    const [error, setError] = useState('')
    const [saving, setSaving] = useState(false)
    const committing = useRef(false)
    const cancelled = useRef(false)
    async function select(next) {
        if (committing.current || next === String(value ?? '')) return
        committing.current = true
        setSaving(true)
        setError('')
        try { await onSave(next) }
        catch (e) { setError(e.message || 'Unable to save. Reload and try again.') }
        finally { committing.current = false; setSaving(false) }
    }
    function begin() {
        if (disabled) return
        cancelled.current = false
        setDraft(String(value ?? ''))
        setError('')
        setEditing(true)
    }
    async function commit() {
        if (committing.current || cancelled.current) return
        if (draft === String(value ?? '')) { setEditing(false); return }
        committing.current = true
        setSaving(true)
        try {
            await onSave(draft)
            setEditing(false)
        } catch (e) {
            setError(e.message || 'Unable to save. Reload and try again.')
        } finally {
            committing.current = false
            setSaving(false)
        }
    }
    const attributes = {
        'aria-label': label, value: draft, disabled: saving,
        onChange: e => setDraft(e.target.value),
        onBlur: commit,
        onKeyDown: e => {
            if (e.key === 'Enter') { e.preventDefault(); commit() }
            if (e.key === 'Escape') { cancelled.current = true; setEditing(false) }
        },
        ref: node => { if (node && !committing.current) node.focus() },
    }
    if (alwaysSelect && options) return <div className="reference-select-cell">
        <select aria-label={label} value={value ?? ''} disabled={disabled || saving} onChange={e => select(e.target.value)}>
            {value && !options.some(option => option.value === value) && <option value={value}>{value}</option>}
            {options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
        </select>
        {error && <span role="alert" className="reference-cell-error">{error}</span>}
    </div>
    return editing ? <div className="reference-cell-editor">
        {options ? <select {...attributes}>{options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select>
            : <input {...attributes} type={type} step={type === 'number' ? '0.01' : undefined} />}
        {error && <span role="alert" className="reference-cell-error">{error}</span>}
    </div> : <button className="reference-cell" title={disabled ? 'Posted or pending posting: editing locked' : 'Double-click or press Enter to edit'}
        aria-label={`Edit ${label}`} disabled={disabled} onDoubleClick={begin}
        onKeyDown={e => { if (e.key === 'Enter' || e.key === 'F2') { e.preventDefault(); begin() } }}>
        {display ?? value ?? '—'}
    </button>
}
BankInlineCell.propTypes = {
    value: PropTypes.oneOfType([PropTypes.string, PropTypes.number]), display: PropTypes.node,
    label: PropTypes.string.isRequired, type: PropTypes.string,
    options: PropTypes.arrayOf(PropTypes.shape({ value: PropTypes.string.isRequired, label: PropTypes.string.isRequired })),
    alwaysSelect: PropTypes.bool, disabled: PropTypes.bool, onSave: PropTypes.func.isRequired,
}
