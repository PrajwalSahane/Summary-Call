import { useEffect, useRef } from 'react'
import PropTypes from 'prop-types'
import {
    AlertCircle,
    CheckCircle2,
    ChevronDown,
    Clock3,
    FileSearch,
    Loader2,
    LockKeyhole,
    X,
} from 'lucide-react'

export function PageHeader({ eyebrow, title, description, children }) {
    return (
        <header className="workspace-page-header">
            <div>
                {eyebrow && <p className="eyebrow">{eyebrow}</p>}
                <h1 className="page-title">{title}</h1>
                {description && <p className="page-subtitle">{description}</p>}
            </div>
            {children && <div className="page-actions">{children}</div>}
        </header>
    )
}
PageHeader.propTypes = {
    eyebrow: PropTypes.string,
    title: PropTypes.string.isRequired,
    description: PropTypes.string,
    children: PropTypes.node,
}

export function EmptyState({ title, description, children, loading = false }) {
    const Icon = loading ? Loader2 : FileSearch
    return (
        <div className="workspace-empty" role={loading ? 'status' : undefined}>
            <span className="empty-symbol">
                <Icon size={24} className={loading ? 'spin' : ''} aria-hidden="true" />
            </span>
            <h3>{title}</h3>
            {description && <p>{description}</p>}
            {children}
        </div>
    )
}
EmptyState.propTypes = {
    title: PropTypes.string.isRequired,
    description: PropTypes.string,
    children: PropTypes.node,
    loading: PropTypes.bool,
}

export function Notice({ children, tone = 'info', onDismiss }) {
    return (
        <div
            className={`workspace-notice workspace-notice--${tone}`}
            role={tone === 'error' ? 'alert' : 'status'}
        >
            <AlertCircle size={17} aria-hidden="true" />
            <div>{children}</div>
            {onDismiss && (
                <button
                    type="button"
                    className="icon-button"
                    aria-label="Dismiss message"
                    onClick={onDismiss}
                >
                    <X size={15} />
                </button>
            )}
        </div>
    )
}
Notice.propTypes = {
    children: PropTypes.node.isRequired,
    tone: PropTypes.oneOf(['info', 'error', 'success']),
    onDismiss: PropTypes.func,
}

const statuses = {
    pending: ['Pending', 'neutral', Clock3],
    draft: ['Draft', 'neutral', FileSearch],
    verified: ['Verified', 'info', CheckCircle2],
    posted: ['Posted', 'success', CheckCircle2],
    complete: ['Ready for review', 'success', CheckCircle2],
    processing: ['Reading file', 'info', Loader2],
    posting: ['Sending…', 'info', Loader2],
    uncertain: ['Check Tally first', 'warning', LockKeyhole],
    failed: ['Failed', 'danger', AlertCircle],
    matched: ['Matched', 'success', CheckCircle2],
    mismatch: ['Needs review', 'warning', AlertCircle],
    ambiguous: ['Review match', 'warning', FileSearch],
    missing_in_books: ['Missing in books', 'danger', FileSearch],
    missing_in_bank: ['Missing in bank', 'warning', FileSearch],
    missing_in_portal: ['Missing in portal', 'warning', FileSearch],
}
export function StatusBadge({ status, label }) {
    const [text, tone, Icon] = statuses[status] || [
        String(status || 'Pending').replaceAll('_', ' '),
        'neutral',
        Clock3,
    ]
    return (
        <span className={`status-pill status-pill--${tone}`}>
            <Icon
                size={13}
                aria-hidden="true"
                className={['processing', 'posting'].includes(status) ? 'spin' : ''}
            />
            {label || text}
        </span>
    )
}
StatusBadge.propTypes = { status: PropTypes.string, label: PropTypes.string }

// Native modal dialogs provide focus containment, Escape handling and inert background content.
export function Modal({ label, children, onClose, busy = false, className = '' }) {
    const ref = useRef(null)
    useEffect(() => {
        const dialog = ref.current
        const previousFocus = document.activeElement
        const overflow = document.body.style.overflow
        dialog.showModal()
        document.body.style.overflow = 'hidden'
        return () => {
            dialog.close()
            document.body.style.overflow = overflow
            if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true })
        }
    }, [])
    return (
        <dialog
            ref={ref}
            className={`workspace-dialog ${className}`}
            aria-label={label}
            onCancel={(e) => {
                e.preventDefault()
                if (!busy) onClose()
            }}
            onClick={(e) => {
                if (e.target === e.currentTarget && !busy) onClose()
            }}
        >
            <div className="dialog-surface">{children}</div>
        </dialog>
    )
}
Modal.propTypes = {
    label: PropTypes.string.isRequired,
    children: PropTypes.node.isRequired,
    onClose: PropTypes.func.isRequired,
    busy: PropTypes.bool,
    className: PropTypes.string,
}

export function MoreActions({ children }) {
    const ref = useRef(null)
    useEffect(() => {
        const details = ref.current
        const dismiss = (e) => {
            if (!details.contains(e.target)) details.open = false
        }
        const escape = (e) => {
            if (e.key === 'Escape' && details.open) {
                details.open = false
                details.querySelector('summary').focus()
            }
        }
        document.addEventListener('pointerdown', dismiss)
        document.addEventListener('keydown', escape)
        return () => {
            document.removeEventListener('pointerdown', dismiss)
            document.removeEventListener('keydown', escape)
        }
    }, [])
    return (
        <details
            ref={ref}
            className="actions-details"
            onClick={(e) => {
                if (e.target.closest('a, button') && !e.target.closest('button:disabled'))
                    ref.current.open = false
            }}
        >
            <summary className="btn btn-ghost btn-sm">
                More options
                <ChevronDown size={14} />
            </summary>
            <div className="actions-details-content">{children}</div>
        </details>
    )
}
MoreActions.propTypes = { children: PropTypes.node.isRequired }
