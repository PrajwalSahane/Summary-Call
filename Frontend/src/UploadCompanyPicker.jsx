import PropTypes from 'prop-types'
import { useMemo, useState, useEffect, useRef, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { ChevronDown } from 'lucide-react'
import { pvsSelectValue, tallySelectValue } from './uploadCompanyOptions'

/** Small green “boxed” label (native <option> cannot do this). */
export function TallyBadge() {
    return (
        <span
            title="Linked from Tally"
            style={{
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0,
                fontSize: 'var(--text-xs)',
                fontWeight: 800,
                letterSpacing: '0.04em',
                lineHeight: 1,
                padding: '3px 7px',
                borderRadius: 2,
                border: '1px solid rgba(16, 185, 129, 0.45)',
                background: 'var(--green-dim)',
                color: 'var(--green)',
                textTransform: 'lowercase',
                fontFamily: 'inherit',
            }}
        >
            tally
        </span>
    )
}

/**
 * Custom company list: plain names + green boxed “tally” for Tally-linked / Tally-only rows.
 * Keep the menu inside an open native dialog so it remains in the active focus scope.
 */
export default function UploadCompanyPicker({
    value = '',
    disabled = false,
    companies = [],
    tallyOrphans = [],
    onChange,
    placeholder = 'Choose company',
}) {
    const [open, setOpen] = useState(false)
    const rootRef = useRef(null)
    const menuRef = useRef(null)
    const [menuPos, setMenuPos] = useState(null)

    const rows = useMemo(() => {
        const out = []
        for (const c of companies || []) {
            const name = (c?.name || '').trim() || '—'
            const showTally = !!(c?.tally_company_name || '').trim()
            out.push({
                value: pvsSelectValue(c.id),
                name,
                showTally,
            })
        }
        for (const tc of tallyOrphans || []) {
            const name = (tc?.name || '').trim()
            if (!name) continue
            out.push({
                value: tallySelectValue(name),
                name,
                showTally: true,
            })
        }
        return out
    }, [companies, tallyOrphans])

    const current = rows.find(r => r.value === value)

    const updateMenuPos = useCallback(() => {
        const el = rootRef.current
        if (!el) return
        const r = el.getBoundingClientRect()
        const spaceBelow = window.innerHeight - r.bottom - 10
        const maxH = Math.max(100, Math.min(320, spaceBelow))
        setMenuPos({
            top: r.bottom + 4,
            left: r.left,
            width: Math.max(r.width, 160),
            maxHeight: maxH,
        })
    }, [])

    useEffect(() => {
        if (!open) {
            setMenuPos(null)
            return
        }
        updateMenuPos()
        window.addEventListener('resize', updateMenuPos)
        window.addEventListener('scroll', updateMenuPos, true)
        return () => {
            window.removeEventListener('resize', updateMenuPos)
            window.removeEventListener('scroll', updateMenuPos, true)
        }
    }, [open, updateMenuPos])

    useEffect(() => {
        if (!open) return
        const onDoc = (e) => {
            const t = e.target
            if (rootRef.current?.contains(t)) return
            if (menuRef.current?.contains(t)) return
            setOpen(false)
        }
        document.addEventListener('mousedown', onDoc)
        return () => document.removeEventListener('mousedown', onDoc)
    }, [open])

    function pick(next) {
        onChange?.(next)
        setOpen(false)
    }

    const menuEl = open && !disabled && menuPos && (
        <div
            ref={menuRef}
            className="upload-company-picker__menu"
            style={{
                position: 'fixed',
                zIndex: 20000,
                top: menuPos.top,
                left: menuPos.left,
                width: menuPos.width,
                maxHeight: menuPos.maxHeight,
                overflowY: 'auto',
                WebkitOverflowScrolling: 'touch',
                borderRadius: 'var(--r-md, 8px)',
                border: '1px solid var(--border)',
                background: 'var(--bg-2)',
                boxShadow: '0 12px 40px rgba(0,0,0,0.35)',
            }}
        >
            <button
                type="button"
                onClick={() => pick('')}
                style={{
                    display: 'flex',
                    width: '100%',
                    alignItems: 'center',
                    gap: 8,
                    padding: '9px 12px',
                    border: 'none',
                    borderBottom: '1px solid var(--border)',
                    background: 'transparent',
                    cursor: 'pointer',
                    fontSize: 'var(--text-md)',
                    color: 'var(--text-3)',
                    textAlign: 'left',
                }}
            >
                Clear selection
            </button>
            {rows.map((row) => (
                <button
                    key={row.value}
                    type="button"
                    onClick={() => pick(row.value)}
                    style={{
                        display: 'flex',
                        width: '100%',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 10,
                        padding: '9px 12px',
                        border: 'none',
                        borderBottom: '1px solid var(--border)',
                        background: row.value === value ? 'var(--bg-3)' : 'transparent',
                        cursor: 'pointer',
                        fontSize: 'var(--text-md)',
                        color: 'var(--text-1)',
                        textAlign: 'left',
                    }}
                >
                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1, minWidth: 0 }}>
                        {row.name}
                    </span>
                    {row.showTally ? <TallyBadge /> : null}
                </button>
            ))}
        </div>
    )

    return (
        <div ref={rootRef} style={{ position: 'relative', marginBottom: 8 }}>
            <button
                type="button"
                disabled={disabled}
                className="form-control"
                aria-expanded={open}
                onKeyDown={e => { if (e.key === "Escape" && open) { e.preventDefault(); e.stopPropagation(); setOpen(false) } }}
                onClick={() => !disabled && setOpen(o => !o)}
                style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 10,
                    width: '100%',
                    cursor: disabled ? 'not-allowed' : 'pointer',
                    textAlign: 'left',
                    opacity: disabled ? 0.75 : 1,
                }}
            >
                <span style={{ flex: 1, minWidth: 0, display: 'flex', alignItems: 'center', gap: 8, overflow: 'hidden' }}>
                    {!value ? (
                        <span style={{ color: 'var(--text-3)' }}>{placeholder}</span>
                    ) : (
                        <>
                            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--text-1)' }}>
                                {current?.name ?? '—'}
                            </span>
                            {current?.showTally ? <TallyBadge /> : null}
                        </>
                    )}
                </span>
                <ChevronDown size={15} color="var(--text-3)" style={{ flexShrink: 0, opacity: 0.85 }} />
            </button>
            {menuEl ? createPortal(menuEl, rootRef.current?.closest('dialog') || document.body) : null}
        </div>
    )
}

UploadCompanyPicker.propTypes = { value: PropTypes.string, disabled: PropTypes.bool, companies: PropTypes.arrayOf(PropTypes.shape({ id: PropTypes.oneOfType([PropTypes.number, PropTypes.string]), name: PropTypes.string, tally_company_name: PropTypes.string })), tallyOrphans: PropTypes.arrayOf(PropTypes.shape({ name: PropTypes.string })), onChange: PropTypes.func.isRequired, placeholder: PropTypes.string }
