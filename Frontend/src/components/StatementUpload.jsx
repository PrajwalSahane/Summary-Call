import { rememberUpload, forgetUpload } from '../utils/uploadAssociations'
import { useEffect, useMemo, useRef, useState } from 'react'
import PropTypes from 'prop-types'
import { useNavigate } from 'react-router-dom'
import { useDropzone } from 'react-dropzone'
import { ArrowRight, Building2, Check, CheckCircle2, FileText, Loader2, Minus, RefreshCw, UploadCloud, X, AlertCircle } from 'lucide-react'
import { useToast, useTally } from '../contexts'
import { companiesApi, tallyMastersApi, statementsApi, pollStatementProcessing } from '../api'
import { tallyOnlyFromCache, pvsSelectValue, tallySelectValue, parseCompanySelectValue } from '../uploadCompanyOptions'
import { uploadErrorFields } from '../utils/planLimitError'
import UploadCompanyPicker from '../UploadCompanyPicker'
import { SmoothProgressBlock } from '../SmoothProgress'
import { Modal } from './WorkspaceUI'
import '../styles/statement-upload.css'

export default function StatementUpload({ uploadId, onPendingChange, minimized, onMinimize, onRestore, onClose, onSuccess }) {
    const toast = useToast()
    const navigate = useNavigate()
    const { activeCompany: activeTallyCompany, companiesCache, refreshCompaniesCache } = useTally()
    const [companies, setCompanies] = useState([])
    const [companyId, setCompanyId] = useState('')
    const [tallyCompanies, setTallyCompanies] = useState([])
    const [bindingTally, setBindingTally] = useState(false)
    const [pendingTallyPick, setPendingTallyPick] = useState('')
    const [refreshingTallyList, setRefreshingTallyList] = useState(false)
    const [companyError, setCompanyError] = useState('')
    const [files, setFiles] = useState([])
    const [selectionError, setSelectionError] = useState('')
    const [started, setStarted] = useState(false)
    const [running, setRunning] = useState(false)
    const runRef = useRef(false)
    const mounted = useRef(true)
    const monitor = useRef(null)
    const hasUnsubmitted = files.some(file => ['pending', 'uploading'].includes(file.status) || (file.status === 'error' && !file.submitted))
    useEffect(() => { onPendingChange?.(uploadId, hasUnsubmitted) }, [onPendingChange, uploadId, hasUnsubmitted])

    useEffect(() => {
        mounted.current = true
        return () => { mounted.current = false; monitor.current?.abort() }
    }, [])
    useEffect(() => {
        companiesApi.list().then(r => setCompanies(r.data)).catch(() => setCompanyError('Companies could not be loaded. Please refresh and try again.'))
        tallyMastersApi.listCompanies()
            .then(r => setTallyCompanies(r.data?.items || []))
            .catch(() => setCompanyError('Some companies could not be loaded. Please refresh and try again.'))
    }, [])

    useEffect(() => {
        if (Array.isArray(companiesCache) && companiesCache.length) {
            setTallyCompanies(companiesCache)
        }
    }, [companiesCache])

    useEffect(() => {
        if (!activeTallyCompany || companyId) return
        if (!Array.isArray(companies) || !companies.length) return
        const wanted = activeTallyCompany.trim().toLowerCase()
        const match = companies.find(c =>
            (c.tally_company_name || c.tally_company || c.name || '').trim().toLowerCase() === wanted
        )
        if (match) setCompanyId(String(match.id))
    }, [activeTallyCompany, companies, companyId])

    async function refreshTallyCompanyList() {
        setRefreshingTallyList(true)
        setCompanyError('')
        try {
            await refreshCompaniesCache?.()
            const [r, current] = await Promise.all([tallyMastersApi.listCompanies(), companiesApi.list()])
            setCompanies(current.data)
            setTallyCompanies(r.data?.items || [])
            toast('Company list updated.', 'success')
        } catch {
            setCompanyError('Companies could not be loaded. Please try again.')
        } finally {
            setRefreshingTallyList(false)
        }
    }

    const tallyOrphans = useMemo(
        () => tallyOnlyFromCache(companies, tallyCompanies),
        [companies, tallyCompanies],
    )
    const companySelectValue = companyId ? pvsSelectValue(companyId) : ''
    const companySelectShownValue =
        bindingTally && pendingTallyPick ? tallySelectValue(pendingTallyPick) : companySelectValue

    async function onCompanySelectChange(nextVal) {
        const parsed = parseCompanySelectValue(nextVal)
        if (parsed.kind === 'none') {
            setCompanyId('')
            return
        }
        if (parsed.kind === 'pvs') {
            setCompanyId(parsed.id)
            setCompanyError('')
            return
        }
        setPendingTallyPick(parsed.name)
        setBindingTally(true)
        try {
            const r = await companiesApi.fromTally(parsed.name)
            const fresh = await companiesApi.list()
            setCompanies(fresh.data)
            setCompanyId(String(r.data.id))
            setCompanyError('')
        } catch {
            setCompanyError('This company could not be selected. Please try again.')
        } finally {
            setBindingTally(false)
            setPendingTallyPick('')
        }
    }

    const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
        accept: {
            'application/pdf': ['.pdf'],
            'application/vnd.ms-excel': ['.xls'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ['.xlsx'],
            'text/csv': ['.csv'],
        },
        maxSize: 25 * 1024 * 1024,
        minSize: 1,
        maxFiles: 10,
        disabled: started,
        noClick: true,
        noKeyboard: true,
        onDrop: (accepted, rejected) => {
            if (files.length + accepted.length > 10) {
                setSelectionError('Select up to 10 files at a time.')
                return
            }
            setSelectionError(rejected.length ? 'Some files were not added. Choose PDF, Excel or CSV files, up to 25 MiB each. Files must not be empty.' : '')
            setFiles(prev => [...prev, ...accepted.map(file => ({
                id: crypto.randomUUID(), requestKey: crypto.randomUUID(), file, status: 'pending', progress: 0,
            }))])
        },
    })

    async function uploadAll(retryId = null) {
        if (runRef.current || !companyId || bindingTally) return
        const pending = files.filter(f => retryId ? f.id === retryId : f.status === 'pending')
        if (!pending.length) return
        monitor.current = new AbortController()
        runRef.current = true
        setRunning(true)
        setStarted(true)
        let imported = false
        try {
            for (const entry of pending) {
                if (!mounted.current) break
                const update = changes => mounted.current && setFiles(prev => prev.map(f => f.id === entry.id ? { ...f, ...changes } : f))
                rememberUpload(entry.requestKey, { name: entry.file.name })
                update({ status: 'uploading', progress: 0, error: null })
                try {
                    const form = new FormData()
                    form.append('files', entry.file)
                    if (entry.password) form.append('pdf_password', entry.password)
                    const response = await statementsApi.uploadAsync(form, `company_id=${companyId}`, entry.requestKey)
                    rememberUpload(entry.requestKey, { name: entry.file.name, jobId: response.data[0].id })
                    update({ status: 'extracting', submitted: true, password: '' })
                    const result = await pollStatementProcessing(response.data[0].id, {
                        signal: monitor.current.signal,
                        onConnectionChange: connected => update({ disconnected: !connected }),
                        onTick: data => {
                            if (data.status !== 'processing' || !Number.isFinite(data.job_progress)) return
                            setFiles(prev => prev.map(f => f.id === entry.id ? {
                                ...f, progress: Math.max(f.progress, Math.min(99, Math.max(0, data.job_progress))),
                            } : f))
                        },
                    })
                    update({ status: 'done', progress: 100, result })
                    forgetUpload(entry.requestKey)
                    imported = true
                } catch (error) {
                    if (monitor.current.signal.aborted) break
                    update({
                        status: 'error', progress: 0, ...uploadErrorFields(error),
                        // Reuse uncertain attempts so a lost response cannot create a duplicate import.
                        requestKey: error.processingFailed && error.action === 'retry' ? crypto.randomUUID() : entry.requestKey,
                    })
                }
            }
        } finally {
            runRef.current = false
            if (mounted.current) {
                setRunning(false)
                if (imported) onSuccess?.()
            }
        }
    }

    const activeFile = files.find(f => ['uploading', 'extracting'].includes(f.status))
    const done = files.filter(f => f.status === 'done')
    const failed = files.filter(f => f.status === 'error')
    const totalTransactions = done.reduce((total, f) => total + (Number(f.result.total) || 0), 0)
    const allDone = started && !running && done.length === files.length
    const companyName = companies.find(c => String(c.id) === companyId)?.name || activeTallyCompany || 'Selected company'
    const overallProgress = files.length ? Math.min(99, (files.reduce((total, f) => total + (['done', 'error'].includes(f.status) ? 100 : f.progress), 0)) / files.length) : 0
    const title = !started ? 'Import bank statements' : running ? `Preparing your statement${files.length === 1 ? '' : 's'}` : allDone ? (files.length === 1 ? 'Your statement is ready' : 'Your statements are ready') : 'Your import needs attention'
    const close = () => running ? onMinimize() : onClose()
    const review = id => { onClose(); navigate(`/review/${id}`) }
    const currentStep = !started ? 0 : allDone ? 2 : 1

    if (minimized) {
        return (
            <button type="button" className="statement-import-pill" onClick={onRestore} aria-label={`Open import for ${files[0]?.file.name || companyName}`}>
                <span className={`import-pill-icon ${allDone ? 'is-success' : ''}`}>
                    {running ? <Loader2 size={22} className="spin" aria-hidden /> : allDone ? <CheckCircle2 size={22} aria-hidden /> : <AlertCircle size={22} aria-hidden />}
                </span>
                <span className="import-pill-copy">
                    <strong role="status">{running ? 'Preparing statements' : allDone ? 'Ready to review' : 'Import needs attention'}</strong>
                    <span className="import-pill-file" title={`${companyName} · ${files[0]?.file.name || ''}`}>{companyName} · {files[0]?.file.name}</span>
                    <span>{running ? `${done.length} of ${files.length} ready` : `${done.length} ready${failed.length ? ` · ${failed.length} need attention` : ''}`}</span>
                </span>
                <ArrowRight size={18} aria-hidden />
            </button>
        )
    }

    return (
        <Modal label="Import bank statements" onClose={close} className="statement-import-dialog">
            <div className="statement-import">
                <header className="import-header">
                    <div className="import-header-label"><span className="import-brand-icon"><UploadCloud size={19} aria-hidden /></span><span>Bank statements <span className="import-header-divider">/</span> <strong>Import</strong></span></div>
                    <button type="button" className="icon-button" onClick={close} aria-label={running ? 'Minimize import' : 'Close import'}>
                        {running ? <Minus size={20} /> : <X size={20} />}
                    </button>
                </header>
                <ol className="import-steps" aria-label="Import steps">
                    {['Select files', 'Prepare', 'Review'].map((label, index) => (
                        <li key={label} className={index <= currentStep ? 'is-current' : ''} aria-current={index === currentStep ? 'step' : undefined}>
                            <span>{index < currentStep ? <Check size={13} aria-hidden /> : index + 1}</span>{label}
                        </li>
                    ))}
                </ol>
                <div className="import-body">
                    {!started ? (
                        <>
                            <div className="import-intro"><h1>{title}</h1><p>Add your statements. Review the transactions before sending them to Tally.</p></div>
                            <section className="import-company" aria-label="Company">
                                <div className="import-section-heading"><h2><Building2 size={16} aria-hidden /> Import into</h2>
                                    <button type="button" className="btn btn-ghost btn-xs" onClick={refreshTallyCompanyList} disabled={refreshingTallyList || bindingTally}>
                                        <RefreshCw size={13} className={refreshingTallyList ? 'spin' : ''} aria-hidden /> Refresh
                                    </button>
                                </div>
                                <UploadCompanyPicker value={companySelectShownValue} disabled={bindingTally || refreshingTallyList} companies={companies} tallyOrphans={tallyOrphans} onChange={onCompanySelectChange} placeholder="Choose a company" />
                                {companyError && <p className="import-inline-error" role="alert">{companyError}</p>}
                                {!companies.length && !tallyCompanies.length && !companyError && <p className="import-help">Connect your company on the Tally page, then refresh this list.</p>}
                            </section>
                            <div {...getRootProps({ className: `import-dropzone${isDragActive ? ' is-dragging' : ''}` })}>
                                <input {...getInputProps({ 'aria-label': 'Choose bank statement files' })} />
                                <span className="import-drop-icon"><UploadCloud size={28} strokeWidth={1.6} aria-hidden /></span>
                                <h2>{isDragActive ? 'Drop to add your statements' : 'Drag your statements here'}</h2>
                                <p>PDF, Excel or CSV</p>
                                <button type="button" className="btn btn-secondary" onClick={open}>Choose files <ArrowRight size={15} aria-hidden /></button>
                                <span className="import-file-limits">Up to 10 files · 25 MiB each · 500 pages per PDF</span>
                            </div>
                            {selectionError && <p className="import-inline-error" role="alert">{selectionError}</p>}
                        </>
                    ) : (
                        <>
                            <div className="import-company-context"><Building2 size={15} aria-hidden /><span>{companyName}</span></div>
                            <section className={`import-hero${allDone ? ' is-success' : ''}${failed.length && !running ? ' has-errors' : ''}`}>
                                <div className="import-document-art" aria-hidden="true"><FileText size={36} strokeWidth={1.4} /><span>{running ? <Loader2 size={17} className="spin" /> : allDone ? <Check size={17} /> : <AlertCircle size={17} />}</span></div>
                                <h1 aria-live="polite">{title}</h1>
                                <p>{running ? 'Your transactions will be ready to review here. Larger files can take a little longer.' : allDone ? `${totalTransactions.toLocaleString('en-IN')} transactions are ready for your review.` : done.length ? 'Review the ready statements and check the files that need attention below.' : 'Check the message beside each file for your next step.'}</p>
                                {running && <div className="import-progress"><SmoothProgressBlock value={overallProgress} indeterminate={!activeFile?.progress} label="Preparing for review" height={8} /></div>}
                                {allDone && <span className="import-ready-badge"><CheckCircle2 size={14} aria-hidden /> {done.length} of {files.length} {files.length === 1 ? 'statement' : 'statements'} ready</span>}
                            </section>
                        </>
                    )}
                    {files.length > 0 && <section className="import-files" aria-label="Selected statements">
                        <div className="import-section-heading"><h2>{started ? 'Your statements' : 'Selected files'} <span>{files.length}</span></h2>{!started && <button type="button" className="btn btn-ghost btn-xs" onClick={() => setFiles([])}>Clear all</button>}</div>
                        <ul>{files.map(entry => (
                            <li key={entry.id} className={`import-file is-${entry.status}`}>
                                <span className="import-file-icon"><FileText size={20} aria-hidden /></span>
                                <div className="import-file-copy">
                                    <strong title={entry.file.name}>{entry.file.name}</strong>
                                    <span>{entry.status === 'pending' ? (started ? 'Waiting to start' : `${(entry.file.size / 1024 / 1024).toLocaleString('en-IN', { maximumFractionDigits: 2 })} MiB`) : entry.status === 'uploading' ? 'Uploading file' : entry.status === 'extracting' ? (entry.disconnected ? 'Connection interrupted—checking again' : 'Preparing for review') : entry.status === 'done' ? `${Number(entry.result.total || 0).toLocaleString('en-IN')} transactions` : entry.errorTitle}</span>
                                    {entry.status === 'done' && entry.result.duplicate_of && <p className="import-file-warning">This may match an existing statement. Compare it before posting.</p>}
                                    {entry.status === 'done' && entry.result.validation?.status?.includes('FAIL') && <p className="import-file-warning">Some figures need checking. Review the statement before posting.</p>}
                                    {entry.status === 'error' && <p className="import-inline-error" role="alert">{entry.error}</p>}
                                    {entry.file.name.toLowerCase().endsWith('.pdf') && (entry.status === 'pending' || entry.status === 'error') && <label className="import-pdf-password">
                                        PDF password (if protected)
                                        <input type="password" autoComplete="off" maxLength={1024} value={entry.password || ''}
                                            aria-label={`PDF password for ${entry.file.name}`} disabled={running}
                                            onChange={event => setFiles(prev => prev.map(f => f.id === entry.id ? { ...f, password: event.target.value } : f))} />
                                    </label>}
                                </div>
                                <div className="import-file-action">
                                    {entry.status === 'done' && (running ? <CheckCircle2 size={18} className="import-success-icon" aria-label="Ready" /> : <button type="button" className="btn btn-ghost btn-sm" onClick={() => review(entry.result.id)} aria-label={`Review ${entry.file.name}`}>Review <ArrowRight size={14} aria-hidden /></button>)}
                                    {['uploading', 'extracting'].includes(entry.status) && <Loader2 size={18} className="spin" aria-label="In progress" />}
                                    {entry.status === 'error' && (['upgrade', 'review_jobs'].includes(entry.errorAction) ? <button type="button" className="btn btn-secondary btn-sm" disabled={running} onClick={() => { onClose(); navigate(entry.errorCode === 'plan_limit_exceeded' ? '/billing' : '/statements') }}>{entry.errorCode === 'plan_limit_exceeded' ? 'View usage' : 'View saved jobs'}</button> : <button type="button" className="btn btn-secondary btn-sm" disabled={running} onClick={() => uploadAll(entry.id)}><RefreshCw size={13} aria-hidden /> Retry</button>)}
                                    {!started && <button type="button" className="icon-button" aria-label={`Remove ${entry.file.name}`} onClick={() => setFiles(prev => prev.filter(f => f.id !== entry.id))}><X size={16} /></button>}
                                </div>
                            </li>
                        ))}</ul>
                    </section>}
                    <div className="import-reassurance"><CheckCircle2 size={18} aria-hidden /><p><strong>You stay in control.</strong> Nothing is posted to Tally until you review and approve it.</p></div>
                </div>
                <footer className="import-footer">
                    <p>{running ? 'You can keep working in the app. Keep this browser tab open until all files are uploaded.' : !started ? 'Uploaded source page limits and transaction-unit billing apply.' : done.length ? 'Find your imported statements in Bank statements.' : 'Retry a file above or upload another statement.'}</p>
                    {!running && <div className="import-footer-actions">
                        {!started ? <>
                            <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
                            <button type="button" className="btn btn-primary" disabled={!companyId || !files.length || bindingTally || refreshingTallyList} onClick={() => uploadAll()}>Import {files.length > 1 ? `${files.length} statements` : 'statement'} <ArrowRight size={16} aria-hidden /></button>
                        </> : <>
                            <button type="button" className="btn btn-ghost" onClick={() => { setFiles([]); setStarted(false); setSelectionError('') }}>Upload more</button>
                            <button type="button" className="btn btn-primary" onClick={() => done.length === 1 && !failed.length ? review(done[0].result.id) : onClose()}>{done.length === 1 && !failed.length ? 'Review statement' : 'Back to statements'} <ArrowRight size={16} aria-hidden /></button>
                        </>}
                    </div>}
                </footer>
            </div>
        </Modal>
    )
}

StatementUpload.propTypes = {
    uploadId: PropTypes.string,
    onPendingChange: PropTypes.func,
    minimized: PropTypes.bool.isRequired,
    onMinimize: PropTypes.func.isRequired,
    onRestore: PropTypes.func.isRequired,
    onClose: PropTypes.func.isRequired,
    onSuccess: PropTypes.func,
}
