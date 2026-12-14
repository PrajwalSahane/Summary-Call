import { useEffect, useState, useRef } from 'react'
import PropTypes from 'prop-types'
import { bankReviewApi, statementsApi, pollStatementProcessing } from '../api'
import { sourceReviewIssueLabel } from '../utils/statementValidation'

const fieldLabels = { opening_balance: 'Opening balance', closing_balance: 'Closing balance', total_debits: 'Total withdrawals', total_credits: 'Total deposits', description: 'Description', balance: 'Balance', date: 'Date', amount: 'Amount', direction: 'Debit or credit', reference_number: 'Reference' }
const outcomeLabels = { found: 'Available', not_found: 'Not located in the source', ambiguous: 'Needs review', request_failed: 'Could not read — retry or review' }

const actions = {
    confirm_blank: 'Confirm genuinely blank field',
    corrected: 'Confirm correction against source',
    entries_supplied: 'Link added or corrected entries',
    not_transaction: 'Identify non-transaction content',
    source_reviewed: 'Confirm complete source review',
    totals_unavailable: 'Confirm total is not printed',
}

export default function ExtractionReview({ statementId, revision, onSource, onReload, onEditSummary, onEditEntry, validationProblem, onRecheck, recheckDisabled, formatStatus, onConfirmFormat, onRevokeFormat, children }) {
    const [review, setReview] = useState(null)
    const [filter, setFilter] = useState('open')
    const [page, setPage] = useState(1)
    const issueRevision = useRef(null)
    const [decision, setDecision] = useState(null)
    const [error, setError] = useState('')
    const [entrySearch, setEntrySearch] = useState('')
    const [entryOptions, setEntryOptions] = useState([])
    useEffect(() => {
        if (decision?.action !== 'entries_supplied') return
        let active = true
        const timer = setTimeout(() => bankReviewApi.list(statementId, { search: entrySearch, page_size: 100 }).then(({ data }) => { if (active) setEntryOptions(data.items) }).catch(() => { if (active) setError('Could not load entries. Retry the search.') }), 250)
        return () => { active = false; clearTimeout(timer) }
    }, [decision?.action, entrySearch, statementId, revision])
    const [preview, setPreview] = useState(null)
    async function showRegion(issue, index) {
        try { const { data } = await bankReviewApi.region(statementId, issue.id, index); setPreview(data) }
        catch { setError('Source region could not be displayed. Open the source document.') }
    }
    const [busy, setBusy] = useState(false)
    useEffect(() => {
        let active = true
        bankReviewApi.issues(statementId, { page, state: filter, data_revision: page > 1 ? issueRevision.current : undefined }).then(({ data }) => { if (active) { issueRevision.current = data.data_revision; setReview(data); setError('') } })
            .catch(error => { if (active) { if (error.response?.status === 409) { issueRevision.current = null; setPage(1) }; setError('Source review changed or could not load. Reload before posting.') } })
        return () => { active = false }
    }, [statementId, revision, page, filter])
    async function submit(event) {
        event.preventDefault()
        setBusy(true)
        setError('')
        try {
            const transactionIds = decision.ids
            const { data } = await bankReviewApi.resolveIssue(statementId, {
                expected_revision: decision.revision, issue_id: decision.issue.id,
                resolution: decision.action, reason: decision.reason, source_checked: decision.checked,
                transaction_ids: transactionIds,
            })
            setReview(data)
            setDecision(null)
            setPage(1)
            issueRevision.current = null
            await onReload()
        } catch (err) { setError(err.response?.data?.detail || err.message || 'Review could not be saved.') }
        finally { setBusy(false) }
    }
    async function retrySummary() {
        setBusy(true)
        setError('')
        try {
            const { data: job } = await statementsApi.retrySummary(statementId, review.revision)
            await pollStatementProcessing(job.job_id)
            await onReload()
        } catch (err) { setError(err.response?.data?.detail || err.message || 'Summary request failed. Transactions are unchanged.') }
        finally { setBusy(false) }
    }
    const issues = review?.issues.filter(issue => filter === 'all' || !['resolved', 'superseded'].includes(issue.state)) || []
    const needsAttention = Boolean(validationProblem || review && !review.permission_to_post)
    return <details className={`extraction-review${needsAttention || error ? ' needs-attention' : ''}`} aria-label="Statement checks">
        <summary>{error ? 'Could not check statement' : !review ? 'Checking statement…' : needsAttention ? review.open_count > 0 ? `${review.open_count} ${review.open_count === 1 ? 'item needs' : 'items need'} your attention` : 'Statement needs a check' : 'Statement checks complete'}<span>Check details</span></summary>
        {validationProblem && <p>{validationProblem}{' '}<button type="button" className="btn btn-ghost btn-sm" disabled={busy || recheckDisabled} onClick={onRecheck}>Check again</button></p>}
        {review?.issues?.some(item => item.reason === 'confirm_balance_span' && !['resolved', 'superseded'].includes(item.state)) && <p>
            <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={async () => {
                const item = review.issues.find(issue => issue.reason === 'confirm_balance_span' && !['resolved', 'superseded'].includes(issue.state))
                setBusy(true)
                setError('')
                try {
                    const { data } = await bankReviewApi.resolveIssue(statementId, {
                        expected_revision: review.revision, issue_id: item.id,
                        resolution: 'source_reviewed', source_checked: true,
                        reason: 'Every balance matches. Confirmed the first and last balance against the passbook or bank app.',
                        transaction_ids: [],
                    })
                    setReview(data)
                    await onReload()
                } catch (err) { setError(err.response?.data?.detail || err.message || 'The balance confirmation could not be saved.') }
                finally { setBusy(false) }
            }}>Every balance matches; confirm first and last balance</button>
        </p>}
        {onConfirmFormat && formatStatus === 'candidate' && <p>
            <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={async () => {
                const note = window.prompt('Describe what you checked on this statement (at least 8 characters). Future statements with this layout can skip format review. This does not post vouchers.')
                if (!note || note.trim().length < 8) return
                setBusy(true)
                setError('')
                try { await onConfirmFormat(note.trim()); await onReload() }
                catch (err) { setError(err.response?.data?.detail || err.message || 'The format could not be confirmed.') }
                finally { setBusy(false) }
            }}>Confirm this format</button>
        </p>}
        {onRevokeFormat && formatStatus === 'promoted' && <p>
            <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={async () => {
                const note = window.prompt('Why are you revoking this format? Later statements will not reuse it. At least 8 characters.')
                if (!note || note.trim().length < 8) return
                setBusy(true)
                setError('')
                try { await onRevokeFormat(note.trim()); await onReload() }
                catch (err) { setError(err.response?.data?.detail || err.message || 'The format could not be revoked.') }
                finally { setBusy(false) }
            }}>Revoke format confirmation</button>
        </p>}
        {error && <p role="alert">{typeof error === 'string' ? error : error.message}</p>}
        {children}
        {review && <>
            <details><summary>Statement totals and options</summary>
            <button className="btn btn-ghost btn-sm" type="button" disabled={busy} onClick={retrySummary}>Retry summary only</button>{' '}
            <button className="btn btn-ghost btn-sm" type="button" disabled={busy} onClick={onEditSummary}>Enter printed summary values</button>{' '}
            <label>Show <select value={filter} onChange={e => { setFilter(e.target.value); setPage(1) }}><option value="open">Unresolved</option><option value="all">All issues</option></select></label>
            <table><thead><tr><th>Field</th><th>Outcome</th><th>Value</th><th>Source</th></tr></thead><tbody>
                {['opening_balance', 'closing_balance', 'total_debits', 'total_credits'].map(field => <tr key={field}><td>{fieldLabels[field]}</td><td>{outcomeLabels[review.summary_fields?.[field]?.status] || 'Not checked'}</td><td>{review.summary_fields?.[field]?.value ?? '—'}</td><td>{review.summary_fields?.[field]?.origin === 'reviewer' ? 'Reviewer-entered' : review.summary_fields?.[field]?.status === 'found' ? 'Printed source' : 'Not established'}</td></tr>)}
            </tbody></table></details>
            <div>
                <ul>{issues.map(issue => <li key={issue.id}>
                    <strong>{sourceReviewIssueLabel(issue)}</strong>{issue.fields.length > 0 && ` · ${issue.fields.map(field => fieldLabels[field]).filter(Boolean).join(', ')}`}
                    {Object.values(issue.extracted_values || {}).filter(row => row.id && row.revision).map(row => <button key={row.id} type="button" onClick={() => onEditEntry(row)}>Edit entry · {row.tx_date} · ₹{row.amount}</button>)}
                    {issue.source_rects.map((rect, index) => <button key={index} type="button" onClick={() => showRegion(issue, index)}>
                        View page {rect.page} region</button>)}
                    {!issue.source_rects.length && <button className="btn btn-ghost btn-sm" type="button" onClick={() => onSource(1)}>Review entire source</button>}
                    {issue.state === 'superseded' ? <p>Superseded by the reviewed deletion decision.</p> : issue.state === 'resolved' ? <p>Reviewed: {issue.resolution.reason}</p> :
                        <button className="btn btn-ghost btn-sm" type="button" disabled={busy} onClick={() => setDecision({ issue, revision: review.revision, action: issue.permitted_resolutions[0], reason: '', checked: false, ids: [] })}>Review issue</button>}
                </li>)}</ul>
                <button type="button" disabled={page === 1 || busy} onClick={() => setPage(page - 1)}>Previous issues</button>{' '}
                <span>Page {page}</span>{' '}
                <button type="button" disabled={page * (review.page_size || 50) >= (review.total || 0) || busy} onClick={() => setPage(page + 1)}>More issues</button>
            </div>
        </>}
        {preview && <div><button className="btn btn-ghost btn-sm" type="button" onClick={() => setPreview(null)}>Close source preview</button><img className="source-region-preview" src={`data:image/png;base64,${preview.image}`} alt="Statement page with affected source region highlighted" /><p>Text in this area: {preview.words.map(word => word.text).join(' ')}</p></div>}
        {decision && <form onSubmit={submit} className="source-decision">
            <strong>{sourceReviewIssueLabel(decision.issue)}</strong>
            <label>Action<select value={decision.action} onChange={e => setDecision({ ...decision, action: e.target.value })}>
                {decision.issue.permitted_resolutions.map(action => <option key={action} value={action}>{actions[action]}</option>)}
            </select></label>
            {decision.action === 'entries_supplied' && <div>
                <label>Find added or corrected entries<input value={entrySearch} onChange={e => setEntrySearch(e.target.value)} placeholder="Search date or narration"/></label>
                <label>Select the entries from this source region<select multiple required value={decision.ids.map(String)} onChange={e => setDecision({ ...decision, ids: Array.from(e.target.selectedOptions, option => Number(option.value)) })}>
                    {entryOptions.map(row => <option key={row.id} value={row.id}>{row.tx_date} · {row.narration || 'Blank narration'} · ₹{row.amount}</option>)}
                </select></label>
                <p>Add any missing entry in the transaction table first. Search narrows the first 100 matches.</p>
            </div>}
            <label>What did you verify?<textarea required minLength={8} maxLength={2000} value={decision.reason} onChange={e => setDecision({ ...decision, reason: e.target.value })}/></label>
            <label><input type="checkbox" required checked={decision.checked} onChange={e => setDecision({ ...decision, checked: e.target.checked })}/>
                I checked the source region and all affected entries. Any remaining balance differences must also be resolved.</label>
            <button className="btn btn-primary btn-sm" type="submit" disabled={busy}>Save review</button>{' '}
            <button className="btn btn-ghost btn-sm" type="button" disabled={busy} onClick={() => setDecision(null)}>Cancel</button>
        </form>}
    </details>
}

ExtractionReview.propTypes = {
    statementId: PropTypes.oneOfType([PropTypes.string, PropTypes.number]).isRequired,
    revision: PropTypes.number,
    onSource: PropTypes.func.isRequired,
    onReload: PropTypes.func.isRequired,
    onEditSummary: PropTypes.func.isRequired,
    onEditEntry: PropTypes.func.isRequired,
    validationProblem: PropTypes.string,
    onRecheck: PropTypes.func.isRequired,
    recheckDisabled: PropTypes.bool,
    formatStatus: PropTypes.string,
    onConfirmFormat: PropTypes.func,
    onRevokeFormat: PropTypes.func,
    children: PropTypes.node,
}
