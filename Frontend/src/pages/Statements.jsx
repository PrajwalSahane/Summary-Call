import { useState, useCallback, useEffect, useRef, useMemo } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { AlertCircle, ArrowDown, ArrowRight, Building2, CheckCircle2, ChevronLeft, ChevronRight, Clock3, Ellipsis, FileText, RefreshCw, Search, SlidersHorizontal, Trash2, UploadCloud, X } from 'lucide-react'
import { useToast } from '../contexts'
import { EmptyState, Modal, Notice, StatusBadge } from '../components/WorkspaceUI'
import { statementsApi } from '../api'
import { fmtDate, fmtDateTime } from '../utils'
import UploadModal from '../components/StatementUpload'
import { SmoothProgressBlock } from '../SmoothProgress'
import '../styles/statement-library.css'

const emptyFilters = { period_from: '', period_to: '', completed_from: '', completed_to: '', tx_min: '', tx_max: '' }
const views = [
    { value: '', label: 'All statements', icon: FileText },
    { value: 'complete', label: 'Ready to review', icon: CheckCircle2 },
    { value: 'processing', label: 'Processing', icon: Clock3 },
    { value: 'failed', label: 'Needs attention', icon: AlertCircle },
]

function statementPeriod(statement) {
    if (!statement.from_date && !statement.to_date) return 'Period not available'
    return `${fmtDate(statement.from_date)} – ${fmtDate(statement.to_date)}`
}

export default function Statements() {
    const toast = useToast()
    const [stmts, setStmts] = useState([])
    const [loading, setLoading] = useState(true)
    const [loadError, setLoadError] = useState('')
    const [total, setTotal] = useState(0)
    const requestId = useRef(0)
    const [search, setSearch] = useState('')
    const [listing, setListing] = useState({ page: 1, pageSize: 10, search: '', status: '', ...emptyFilters })
    const [filtersOpen, setFiltersOpen] = useState(false)
    const [draftFilters, setDraftFilters] = useState(emptyFilters)
    const [filterError, setFilterError] = useState('')
    const [deleteTarget, setDeleteTarget] = useState(null)
    const [deleting, setDeleting] = useState(false)
    const [deleteError, setDeleteError] = useState('')
    const [uploadParams, setUploadParams] = useSearchParams()
    const [uploads, setUploads] = useState(() => uploadParams.get('upload') === '1' ? [crypto.randomUUID()] : [])
    const [activeUploadId, setActiveUploadId] = useState(() => uploads[0] || null)

    function openUpload() {
        const id = crypto.randomUUID()
        setUploads(current => [...current, id])
        setActiveUploadId(id)
    }
    function closeUpload(id) {
        setUploads(current => current.filter(uploadId => uploadId !== id))
        setActiveUploadId(current => current === id ? null : current)
        if (uploadParams.has('upload')) {
            const next = new URLSearchParams(uploadParams)
            next.delete('upload')
            setUploadParams(next, { replace: true })
        }
    }

    useEffect(() => {
        const timer = setTimeout(() => {
            const value = search.trim()
            setListing(current => current.search === value ? current : { ...current, search: value, page: 1 })
        }, 300)
        return () => clearTimeout(timer)
    }, [search])

    const load = useCallback(async () => {
        const request = ++requestId.current
        const { pageSize, tx_min, tx_max, ...query } = listing
        setLoading(true)
        setLoadError('')
        try {
            const { data } = await statementsApi.list(null, { ...query, page_size: pageSize, tx_min: tx_min === '' ? undefined : Number(tx_min), tx_max: tx_max === '' ? undefined : Number(tx_max) })
            if (request !== requestId.current) return
            const lastPage = Math.max(1, Math.ceil(data.total / pageSize))
            if (query.page > lastPage) {
                setListing(current => ({ ...current, page: lastPage }))
                return
            }
            setStmts(Array.isArray(data.items) ? data.items : [])
            setTotal(data.total || 0)
        } catch {
            if (request === requestId.current) setLoadError('Your statements could not be loaded. Please try again.')
        } finally {
            if (request === requestId.current) setLoading(false)
        }
    }, [listing])
    useEffect(() => {
        load()
        return () => { requestId.current += 1 }
    }, [load])

    const goToFirstPageAndRefresh = useCallback(() => {
        if (listing.page !== 1) setListing(current => ({ ...current, page: 1 }))
        else load()
    }, [listing.page, load])

    const processingIdsKey = useMemo(() => JSON.stringify(stmts.filter(s => s.status === 'processing').map(s => s.id)), [stmts])
    useEffect(() => {
        const ids = JSON.parse(processingIdsKey)
        if (!ids.length) return
        let cancelled = false
        let inFlight = false
        async function tick() {
            if (cancelled || inFlight) return
            inFlight = true
            try {
                const responses = await Promise.allSettled(ids.map(id => statementsApi.processingStatus(id)))
                if (cancelled) return
                const results = responses.filter(response => response.status === 'fulfilled').map(response => response.value.data)
                if (results.some(result => ['complete', 'failed'].includes(result.status))) {
                    await load()
                    return
                }
                setStmts(current => current.map(statement => {
                    const update = results.find(result => result.id === statement.id)
                    return update && statement.status === 'processing' ? { ...statement, job_progress: update.job_progress } : statement
                }))
            } finally { inFlight = false }
        }
        tick()
        const interval = setInterval(tick, 2000)
        return () => { cancelled = true; clearInterval(interval) }
    }, [processingIdsKey, load])

    function clearFilters() {
        setSearch('')
        setDraftFilters(emptyFilters)
        setFilterError('')
        setListing(current => ({ ...current, ...emptyFilters, search: '', status: '', page: 1 }))
    }
    function applyFilters(event) {
        event.preventDefault()
        if ((draftFilters.period_from && draftFilters.period_to && draftFilters.period_from > draftFilters.period_to)
            || (draftFilters.completed_from && draftFilters.completed_to && draftFilters.completed_from > draftFilters.completed_to)) {
            setFilterError('Choose an end date on or after the start date.')
            return
        }
        if (draftFilters.tx_min !== '' && draftFilters.tx_max !== '' && Number(draftFilters.tx_min) > Number(draftFilters.tx_max)) {
            setFilterError('Maximum transactions must be greater than or equal to the minimum.')
            return
        }
        setFilterError('')
        setListing(current => ({ ...current, ...draftFilters, page: 1 }))
        setFiltersOpen(false)
    }
    async function deleteStatement() {
        setDeleting(true)
        setDeleteError('')
        try {
            await statementsApi.delete(deleteTarget.id)
            setDeleteTarget(null)
            toast('Statement deleted', 'success')
            if (stmts.length === 1 && listing.page > 1) setListing(current => ({ ...current, page: current.page - 1 }))
            else await load()
        } catch {
            setDeleteError('This statement could not be deleted. Please try again.')
        } finally { setDeleting(false) }
    }

    const filterGroups = [
        { label: 'Statement period', keys: ['period_from', 'period_to'], text: `${listing.period_from ? fmtDate(listing.period_from) : 'Any start'} – ${listing.period_to ? fmtDate(listing.period_to) : 'Any end'}` },
        { label: 'Processed date', keys: ['completed_from', 'completed_to'], text: `${listing.completed_from ? fmtDate(listing.completed_from) : 'Any start'} – ${listing.completed_to ? fmtDate(listing.completed_to) : 'Any end'}` },
        { label: 'Transactions', keys: ['tx_min', 'tx_max'], text: `${listing.tx_min || '0'} – ${listing.tx_max || 'Any'}` },
    ]
    const activeGroups = filterGroups.filter(group => group.keys.some(key => listing[key] !== ''))
    const hasFilters = Boolean(listing.search || listing.status || activeGroups.length)
    const pageCount = Math.max(1, Math.ceil(total / listing.pageSize))

    return (
        <div className="statements-page">
            <header className="library-page-header">
                <div><p className="library-eyebrow">Banking workspace</p><h1>Bank statements</h1><p>Keep your statements organised, from upload to review.</p></div>
                <div className="library-page-actions">
                    <button type="button" className="icon-button library-refresh" onClick={load} disabled={loading} aria-label="Refresh statements" title="Refresh statements"><RefreshCw size={18} className={loading ? 'spin' : ''} aria-hidden /></button>
                    <button type="button" className="btn btn-primary" onClick={openUpload}><UploadCloud size={17} aria-hidden /> Upload New</button>
                </div>
            </header>

            <div className="library-views" role="group" aria-label="Filter by statement status">
                {views.map(({ value, label, icon: Icon }) => <button key={value} type="button" aria-pressed={listing.status === value}
                    onClick={() => setListing(current => ({ ...current, status: value, page: 1 }))}>
                    <Icon size={16} aria-hidden />{label}
                </button>)}
            </div>

            <section className="statement-library" aria-label="Bank statement library">
                <div className="library-toolbar">
                    <label className="library-search"><Search size={18} aria-hidden /><span className="sr-only">Search statements</span>
                        <input type="search" placeholder="Search company, bank or account…" value={search} onChange={event => setSearch(event.target.value)} />
                    </label>
                    <button type="button" className={`btn library-filter-toggle${activeGroups.length ? ' has-filters' : ''}`} aria-expanded={filtersOpen} aria-controls="statement-filters" onClick={() => {
                        if (!filtersOpen) setDraftFilters(Object.fromEntries(Object.keys(emptyFilters).map(key => [key, listing[key]])))
                        setFilterError('')
                        setFiltersOpen(current => !current)
                    }}><SlidersHorizontal size={16} aria-hidden /> Filters{activeGroups.length > 0 && <span>{activeGroups.length}</span>}</button>
                </div>
                {filtersOpen && <form id="statement-filters" className="library-filters" onSubmit={applyFilters}>
                    <div className="library-filter-grid">
                        {filterGroups.map(group => <fieldset key={group.label}><legend>{group.label}</legend><div>
                            {group.keys.map((key, index) => <label key={key}>{group.label === 'Transactions' ? (index ? 'Maximum' : 'Minimum') : (index ? 'To' : 'From')}
                                <input className="form-control" type={group.label === 'Transactions' ? 'number' : 'date'} min={group.label === 'Transactions' ? '0' : undefined} step={group.label === 'Transactions' ? '1' : undefined}
                                    aria-label={`${group.label} ${index ? 'to' : 'from'}`} value={draftFilters[key]} onChange={event => { setFilterError(''); setDraftFilters(current => ({ ...current, [key]: event.target.value })) }} />
                            </label>)}
                        </div></fieldset>)}
                    </div>
                    {filterError && <p className="library-filter-error" role="alert">{filterError}</p>}
                    <div className="library-filter-actions"><button type="button" className="btn btn-ghost btn-sm" onClick={() => { setDraftFilters(emptyFilters); setFilterError('') }}>Reset fields</button><button type="submit" className="btn btn-primary btn-sm">Apply filters</button></div>
                </form>}
                {activeGroups.length > 0 && <div className="library-filter-chips">
                    {activeGroups.map(group => <button key={group.label} type="button" onClick={() => {
                        const removed = Object.fromEntries(group.keys.map(key => [key, '']))
                        setListing(current => ({ ...current, ...removed, page: 1 }))
                        setDraftFilters(current => ({ ...current, ...removed }))
                    }} aria-label={`Remove ${group.label} filter`}>
                        <span>{group.label}: {group.text}</span><X size={13} aria-hidden />
                    </button>)}
                </div>}
                <div className="library-results-heading">
                    <p role="status">{loading ? 'Loading statements…' : loadError ? 'Statements unavailable' : <><strong>{total.toLocaleString('en-IN')}</strong> {hasFilters ? 'matching ' : ''}statement{total === 1 ? '' : 's'}</>}</p>
                    {hasFilters ? <button type="button" className="library-clear" onClick={clearFilters}>Clear filters <X size={12} aria-hidden /></button> : <span><ArrowDown size={13} aria-hidden /> Newest first</span>}
                </div>
                {loadError && <div className="library-load-error"><Notice tone="error">{loadError}<button type="button" className="btn btn-ghost btn-sm" onClick={load} disabled={loading}>Try again</button></Notice></div>}
                {!loadError && <div className="library-table-wrap" aria-busy={loading}>
                    <table className="library-table">
                        <caption className="sr-only">Bank statements with company, statement period, transaction count and status.</caption>
                        <thead><tr><th scope="col">Statement</th><th scope="col">Period &amp; processed date</th><th scope="col">Transactions</th><th scope="col">Status</th><th scope="col"><span className="sr-only">Actions</span></th></tr></thead>
                        <tbody>{!loading && stmts.map(statement => <tr key={statement.id}>
                            <td className="library-identity"><div className="library-identity-inner">
                                <span className="library-document-icon"><FileText size={22} strokeWidth={1.5} aria-hidden /></span>
                                <div><Link className="library-bank" to={`/review/${statement.id}`} title={statement.bank_name || 'Bank statement'}>{statement.bank_name || 'Bank statement'}</Link>
                                    <span className="library-company" title={statement.company_name}><Building2 size={12} aria-hidden />{statement.company_name || 'Company not available'}{statement.account_no && <span>· ••••{String(statement.account_no).slice(-4)}</span>}</span>
                                    {statement.duplicate_of && <Link className="library-duplicate" to={`/review/${statement.duplicate_of}`}>Possible duplicate <ArrowRight size={11} aria-hidden /></Link>}
                                </div>
                            </div></td>
                            <td className="library-period" data-label="Statement period"><span>{statementPeriod(statement)}</span><small>{statement.completed_at ? `Processed ${fmtDateTime(statement.completed_at)}` : 'Not processed yet'}</small></td>
                            <td className="library-transactions" data-label="Transactions">{(statement.total ?? 0).toLocaleString('en-IN')}</td>
                            <td className="library-status">{statement.status === 'processing'
                                ? <SmoothProgressBlock value={Number(statement.job_progress) || 0} indeterminate={!Number(statement.job_progress)} label="Preparing statement" height={5} />
                                : <StatusBadge status={statement.status} label={statement.status === 'complete' ? 'Ready to review' : statement.status === 'failed' ? 'Needs attention' : undefined} />}
                            </td>
                            <td className="library-actions"><div>
                                <Link className="library-review" to={`/review/${statement.id}`} aria-label={`Review ${statement.company_name || 'bank'} statement ${statement.id}`}>Review <ArrowRight size={15} aria-hidden /></Link>
                                <details className="library-row-menu" onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false }} onKeyDown={event => {
                                    if (event.key === 'Escape') { event.currentTarget.open = false; event.currentTarget.querySelector('summary').focus() }
                                }}>
                                    <summary aria-label={`More actions for statement ${statement.id}`}><Ellipsis size={18} aria-hidden /></summary>
                                    <button type="button" onClick={event => { event.currentTarget.closest('details').open = false; setDeleteError(''); setDeleteTarget(statement) }}><Trash2 size={14} aria-hidden /> Delete statement</button>
                                </details>
                            </div></td>
                        </tr>)}</tbody>
                    </table>
                    {loading && <EmptyState loading title="Loading statements…" />}
                    {!loading && !stmts.length && <EmptyState title={hasFilters ? 'No statements found' : 'Your statement library starts here'} description={hasFilters ? 'Try a different search or adjust your filters.' : 'Upload a bank statement to organise and review its transactions.'}>
                        {hasFilters ? <button type="button" className="btn btn-ghost" onClick={clearFilters}>Clear filters</button> : <button type="button" className="btn btn-primary" onClick={openUpload}>Upload one now <ArrowRight size={15} aria-hidden /></button>}
                    </EmptyState>}
                </div>}
                {!loading && !loadError && total > 0 && <footer className="library-pagination">
                    <span>{((listing.page - 1) * listing.pageSize + 1).toLocaleString('en-IN')}–{Math.min(listing.page * listing.pageSize, total).toLocaleString('en-IN')} of {total.toLocaleString('en-IN')}</span>
                    <div><label>Rows per page <select value={listing.pageSize} onChange={event => setListing(current => ({ ...current, pageSize: Number(event.target.value), page: 1 }))}>{[10, 20, 50, 100].map(size => <option key={size}>{size}</option>)}</select></label>
                        <nav aria-label="Statement pages"><button type="button" className="icon-button" aria-label="Previous page" disabled={listing.page <= 1} onClick={() => setListing(current => ({ ...current, page: current.page - 1 }))}><ChevronLeft size={17} /></button>
                            <span>{listing.page} <span>/ {pageCount}</span></span>
                            <button type="button" className="icon-button" aria-label="Next page" disabled={listing.page >= pageCount} onClick={() => setListing(current => ({ ...current, page: current.page + 1 }))}><ChevronRight size={17} /></button>
                        </nav>
                    </div>
                </footer>}
            </section>
            <p className="library-footnote"><CheckCircle2 size={14} aria-hidden /> Your statements stay here after review. Posting to Tally is always a separate step.</p>

            {deleteTarget && <Modal label="Delete statement" busy={deleting} onClose={() => setDeleteTarget(null)} className="library-delete-dialog">
                <header className="dialog-header"><h2>Delete this statement?</h2><button type="button" className="icon-button" aria-label="Close delete dialog" disabled={deleting} onClick={() => setDeleteTarget(null)}><X size={18} /></button></header>
                <div className="library-delete-body"><strong>{deleteTarget.bank_name || 'Bank statement'}</strong><p>{deleteTarget.company_name} · {statementPeriod(deleteTarget)}</p><p>This will delete the statement and its transactions. This action cannot be undone.</p>{deleteError && <Notice tone="error">{deleteError}</Notice>}</div>
                <footer className="dialog-footer"><button type="button" className="btn btn-ghost" disabled={deleting} onClick={() => setDeleteTarget(null)}>Cancel</button><button type="button" className="btn btn-danger" disabled={deleting} onClick={deleteStatement}>{deleting ? 'Deleting…' : 'Delete statement'}</button></footer>
            </Modal>}
            <div className="statement-imports">{uploads.map(id => <UploadModal key={id} minimized={activeUploadId !== id} onMinimize={() => setActiveUploadId(null)} onRestore={() => setActiveUploadId(id)} onClose={() => closeUpload(id)} onSuccess={goToFirstPageAndRefresh} />)}</div>
        </div>
    )
}
