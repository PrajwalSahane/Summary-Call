import { useState } from 'react'
import PropTypes from 'prop-types'
import { CheckCircle2, FileText, LockKeyhole, Save, Trash2, X } from 'lucide-react'
import { Modal, Notice, StatusBadge } from './WorkspaceUI'
import { blankBankDetails, bankRowDirection, directionForVchType, parseTxDateToYYYYMMDD } from '../utils/bankStatement'
import { fmtINR } from '../utils'

function dateValue(value) {
    const key = parseTxDateToYYYYMMDD(value)
    return key ? `${key.slice(0, 4)}-${key.slice(4, 6)}-${key.slice(6)}` : ''
}

function draftFor(row) {
    return {
        tx_date: dateValue(row.tx_date),
        narration: row.narration || '',
        amount: String(row.amount || 0).replace(/^-/, ''),
        balance: row.balance == null ? '' : String(row.balance),
        ledger: row.ledger || row._suggestedLedger || '',
        tx_type: row.tx_type || 'Payment',
        direction: bankRowDirection(row),
        cheque_no: row.cheque_no || '',
    }
}

export default function BankTransactionEditor({
    row,
    statement,
    ledgers,
    voucherTypes,
    onSave,
    onDelete,
    onClose,
    onSource,
}) {
    const [draft, setDraft] = useState(() => draftFor(row))
    const originalDraft = draftFor(row)
    const changed = Object.entries(draft).some(([key, value]) => value !== originalDraft[key])
    const [busy, setBusy] = useState(false)
    const [error, setError] = useState('')
    const [discard, setDiscard] = useState(false)
    const [deleting, setDeleting] = useState(false)
    const locked = Boolean(row.tally_synced || row.tally_pushed_at || row.posting_batch_id)
    const field = (name, value) => {
        setDiscard(false)
        setDraft((previous) => ({
            ...previous,
            [name]: value,
            ...(name === 'tx_type' && directionForVchType(value)
                ? { direction: directionForVchType(value) }
                : {}),
        }))
    }
    const close = () => {
        if (changed) setDiscard(true)
        else onClose()
    }
    async function submit(event) {
        event.preventDefault()
        setBusy(true)
        setError('')
        try {
            const verified = event.nativeEvent.submitter?.value === 'verify'
            const blanks = blankBankDetails(draft)
            if (verified && blanks.length && !window.confirm(
                `The ${blanks.join(' and ')} is blank. Have you checked the PDF and confirmed it can remain blank?`,
            )) return
            await onSave(
                row,
                { ...draft, amount: draft.amount, balance: draft.balance === '' ? null : draft.balance },
                verified,
            )
            onClose()
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }
    async function remove() {
        setBusy(true)
        setError('')
        try {
            await onDelete(row)
            onClose()
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }
    return (
        <Modal label={row._isNew ? 'Add transaction' : 'Transaction details'} className="bank-entry-dialog" busy={busy} onClose={close}>
            <form onSubmit={submit}>
                {!locked && blankBankDetails(draft).length > 0 && <Notice>
                    Please review the blank {blankBankDetails(draft).join(' and ')} against the PDF.
                    Fill in available details, or confirm the fields can remain blank when verifying.
                </Notice>}
                <header className="dialog-header">
                    <div>
                        <p className="eyebrow">Bank statement</p>
                        <h2>{row._isNew ? 'Add transaction' : 'Transaction details'}</h2>
                        <p>{row._isNew ? 'Enter the missing statement entry. You can verify it after saving.' : 'Review the ledger, voucher type and amount before verification.'}</p>
                    </div>
                    <button
                        type="button"
                        className="icon-button"
                        aria-label="Close transaction"
                        disabled={busy}
                        onClick={close}
                    >
                        <X size={19} />
                    </button>
                </header>
                <div className="bank-editor-body">
                    {error && <Notice tone="error">{error}</Notice>}
                    {discard && (
                        <Notice>
                            Discard your unsaved changes?{' '}
                            <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>
                                Discard changes
                            </button>
                            <button
                                type="button"
                                className="btn btn-ghost btn-sm"
                                onClick={() => setDiscard(false)}
                            >
                                Continue editing
                            </button>
                        </Notice>
                    )}
                    {locked && (
                        <Notice>
                            <LockKeyhole size={14} /> {row.posting_batch_id ? 'Posting is awaiting confirmation. Check the recorded result before changing this entry.' : 'This entry has been posted to Tally and is locked.'}
                        </Notice>
                    )}
                    {row.math_mismatch_flag === 1 && (
                        <Notice tone="error">
                            Check this entry against the statement, save any corrections, then recheck the balances.
                        </Notice>
                    )}
                    <div className="bank-source-strip">
                        <FileText size={17} />
                        <span title={statement?.file_name}>
                            {statement?.file_name || 'Statement'}
                            {row.pdf_page > 0 ? ` · Page ${row.pdf_page}` : ''}
                        </span>
                        <StatusBadge status={row.posting_batch_id ? 'uncertain' : locked ? 'posted' : row.is_saved ? 'verified' : 'pending'} />
                    </div>
                    <fieldset disabled={busy || locked} className="bank-editor-fields">
                        <label>
                            Transaction date
                            <input
                                required
                                type="date"
                                className="form-control"
                                value={draft.tx_date}
                                onChange={(e) => field('tx_date', e.target.value)}
                            />
                        </label>
                        <label>
                            Reference number
                            <input
                                className="form-control"
                                maxLength={120}
                                value={draft.cheque_no}
                                onChange={(e) => field('cheque_no', e.target.value)}
                                placeholder="Optional"
                            />
                        </label>
                        <label className="bank-field-wide">
                            Narration
                            <textarea
                                className="form-control"
                                rows={3}
                                maxLength={4000}
                                value={draft.narration}
                                onChange={(e) => field('narration', e.target.value)}
                            />
                        </label>
                        <label className="bank-field-wide">
                            Ledger
                            <input
                                required
                                className="form-control"
                                list="bank-editor-ledgers"
                                maxLength={256}
                                value={draft.ledger}
                                onChange={(e) => field('ledger', e.target.value)}
                                placeholder="Search or enter a ledger"
                            />
                            <datalist id="bank-editor-ledgers">
                                {ledgers.map((name) => (
                                    <option key={name} value={name} />
                                ))}
                            </datalist>
                            {row._suggestedLedger && !row.ledger && (
                                <small>Suggested from your saved ledger mappings.</small>
                            )}
                        </label>
                        <label>
                            Voucher type
                            <select
                                className="form-control"
                                value={draft.tx_type}
                                onChange={(e) => field('tx_type', e.target.value)}
                            >
                                {voucherTypes.map((type) => (
                                    <option key={type}>{type}</option>
                                ))}
                            </select>
                        </label>
                        <label>
                            Statement column
                            <select
                                className="form-control"
                                required
                                value={draft.direction}
                                disabled={Boolean(directionForVchType(draft.tx_type))}
                                onChange={(e) => field('direction', e.target.value)}
                            >
                                <option value="" disabled>Select Debit or Credit</option>
                                <option value="Withdrawal">Debit</option>
                                <option value="Deposit">Credit</option>
                            </select>
                        </label>
                        <label>
                            {draft.direction === 'Withdrawal' ? 'Debit amount' : draft.direction === 'Deposit' ? 'Credit amount' : 'Amount'} (₹)
                            <input
                                required
                                className="form-control"
                                type="number"
                                min="0.01"
                                step="0.01"
                                value={draft.amount}
                                onChange={(e) => field('amount', e.target.value)}
                            />
                        </label>
                        <label>
                            Running balance (₹)
                            <input
                                className="form-control"
                                type="number"
                                step="0.01"
                                value={draft.balance}
                                onChange={(e) => field('balance', e.target.value)}
                                placeholder="Not provided"
                            />
                        </label>
                    </fieldset>
                    {row.math_corrected === 1 && (
                        <p className="bank-correction-note">
                            Amount updated: {fmtINR(row.original_amount)} → {fmtINR(row.amount)}. Check
                            against the source statement.
                        </p>
                    )}
                    {deleting && (
                        <Notice tone="error">
                            Delete this transaction? The deletion will remain in the audit history.
                            <button
                                type="button"
                                className="btn btn-danger btn-sm"
                                disabled={busy}
                                onClick={remove}
                            >
                                Delete transaction
                            </button>
                            <button
                                type="button"
                                className="btn btn-ghost btn-sm"
                                disabled={busy}
                                onClick={() => setDeleting(false)}
                            >
                                Cancel
                            </button>
                        </Notice>
                    )}
                </div>
                <footer className="dialog-footer bank-editor-footer">
                    <div>
                        {!locked && !row._isNew && (
                            <button
                                type="button"
                                className="icon-button"
                                aria-label="Delete transaction"
                                disabled={busy}
                                onClick={() => setDeleting(true)}
                            >
                                <Trash2 size={17} />
                            </button>
                        )}
                        {!row._isNew && /\.pdf$/i.test(statement?.file_name || '') && (
                            <button
                                type="button"
                                className="btn btn-ghost btn-sm"
                                onClick={() => onSource(row.pdf_page)}
                            >
                                View source
                            </button>
                        )}
                    </div>
                    <div>
                        <button type="button" className="btn btn-ghost" disabled={busy} onClick={close}>
                            Close
                        </button>
                        {!locked && (
                            <>
                                <button className={`btn ${row._isNew ? 'btn-primary' : 'btn-ghost'}`} value="save" disabled={busy}>
                                    <Save size={16} />
                                    {busy ? 'Saving…' : row._isNew ? 'Add transaction' : 'Save changes'}
                                </button>
                                {!row._isNew && <button
                                    className="btn btn-primary"
                                    value="verify"
                                    disabled={busy || row.math_mismatch_flag === 1}
                                >
                                    <CheckCircle2 size={16} />
                                    {busy ? 'Saving…' : 'Save & verify'}
                                </button>}
                            </>
                        )}
                    </div>
                </footer>
            </form>
        </Modal>
    )
}
BankTransactionEditor.propTypes = {
    row: PropTypes.object.isRequired,
    statement: PropTypes.object,
    ledgers: PropTypes.array.isRequired,
    voucherTypes: PropTypes.array.isRequired,
    onSave: PropTypes.func.isRequired,
    onDelete: PropTypes.func.isRequired,
    onClose: PropTypes.func.isRequired,
    onSource: PropTypes.func.isRequired,
}
