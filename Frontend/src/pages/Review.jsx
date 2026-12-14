import BankAccountBinding from '../components/BankAccountBinding'
import { bankAccountsApi } from '../api'
import { postBankBatchViaBridge } from '../tallyBridge'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
    ArrowLeft,
    CheckCircle2,
    ChevronLeft,
    ChevronRight,
    FileText,
    Link2,
    Filter,
    Plus,
    RefreshCw,
    Send,
    Trash2,
    X,
} from 'lucide-react'
import { EmptyState, Modal, MoreActions, Notice, StatusBadge } from '../components/WorkspaceUI'
import ColumnFilterPopup from '../components/ColumnFilterPopup'
import BankInlineCell from '../components/BankInlineCell'
import BankTransactionEditor from '../components/BankTransactionEditor'
import { useToast, useTally } from '../contexts'
import { bankReviewApi, entityLedgerApi, statementsApi, tallyMastersApi, txApi } from '../api'
import { bankPostingCompanyError, eligibleBankRows, submitBankPosting } from '../utils/bankPosting'
import { moneyCents, moneyText, positiveAmount } from '../utils/money'
import { hasSignedReversals, printedStatementSummary, statementFinancialPass, statementValidationLabel, statementValidationProblem } from '../utils/statementValidation'
import { downloadFile } from '../utils/download'
import {
    blankBankDetails,
    collectBadTallyDateRows,
    normalizeBankReviewRow as enrich,
    parseTxDateToYYYYMMDD,
    VCH_TYPES,
    yyyymmddToDMmmYYYY,
} from '../utils/bankStatement'
import { fmtDate, LEDGER_LIST } from '../utils'
import {
    getTallyBridgeConfig,
    getTallyLedgerDefaults,
    getTallyImportXmlOptions,
    fetchBridgeHealth,
    fetchEnrolledBridge,
    fetchTallyLedgerBalanceViaBridge,
    fetchTallyLedgersViaBridge,
    tallyImportXmlViaBridge,
} from '../tallyBridge'
import TallyBridgeSettingsPanel from '../TallyBridgeSettingsPanel'
import ExtractionReview from '../components/ExtractionReview'
import '../styles/bank-review.css'
import '../styles/bank-reference.css'

const initialFilters = {
    search: '',
    status: '',
    ledger: '',
    voucher_type: '',
    date_from: '',
    date_to: '',
    amount_min: '',
    amount_max: '',
}
const amountFormatter = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const isPosted = (row) => Boolean(row.tally_synced || row.tally_pushed_at)
const isLocked = (row) => isPosted(row) || Boolean(row.posting_batch_id)
const revisionsFor = (rows) => Object.fromEntries(rows.map((row) => [row.id, row.revision]))

export default function ReviewRoute() {
    const { id } = useParams()
    return <Review key={id} />
}

function Review() {
    const { id } = useParams()
    const toast = useToast()
    const { activeCompany } = useTally()
    const [stmtInfo, setStmtInfo] = useState(null)
    const [bankAccount, setBankAccount] = useState(null)
    const rowRevision = useRef(null)
    const [result, setResult] = useState({ items: [], total: 0, page: 1, counts: {} })
    const [filters, setFilters] = useState(initialFilters)
    const [query, setQuery] = useState({})
    const [page, setPage] = useState(1)
    const [pageSize, setPageSize] = useState(() => {
        try {
            const saved = Number(localStorage.getItem('bank_review_page_size'))
            if ([25, 50, 100].includes(saved)) return saved
        } catch { /* Storage may be unavailable; keep reviewing with the default. */ }
        return 100
    })
    const filterAnchor = useRef(null)
    const closeFilter = useCallback(() => setActiveFilter(''), [])
    const [activeFilter, setActiveFilter] = useState('')
    const [showBalance, setShowBalance] = useState(false)
    const [loading, setLoading] = useState(true)
    const [rowsError, setRowsError] = useState(false)
    const [statementLoading, setStatementLoading] = useState(true)
    const [statementError, setStatementError] = useState(false)
    const [error, setError] = useState('')
    const [busy, setBusy] = useState(false)
    const [pushing, setPushing] = useState(false)
    const [pendingPosting, setPendingPosting] = useState([])
    const [postingError, setPostingError] = useState('')
    const [postingLoading, setPostingLoading] = useState(true)
    const [selected, setSelected] = useState(new Set())
    const [editor, setEditor] = useState(null)
    const [bulk, setBulk] = useState(null)
    const [bulkLedger, setBulkLedger] = useState('')
    const [tallyBridgeOpen, setTallyBridgeOpen] = useState(false)
    const [metadata, setMetadata] = useState(null)
    const [masters, setMasters] = useState({ ledgers: [], voucherTypes: [] })
    const [mappings, setMappings] = useState([])
    const requestId = useRef(0)
    const mastersRequestId = useRef(0)
    const postingRequestId = useRef(0)
    const statementRequestId = useRef(0)
    const counts = result.counts
    const rows = result.items
    const selectedRows = rows.filter((row) => selected.has(row.id))
    const selectable = rows.filter((row) => !isLocked(row))
    const allSelected = selectable.length > 0 && selectable.every((row) => selected.has(row.id))
    const hasFilters = Object.values(filters).some(Boolean)
    const ledgers = useMemo(
        () =>
            [
                ...new Set([
                    ...masters.ledgers.map((row) => row.name),
                    ...rows.map((row) => row.ledger),
                    ...(masters.ledgers.length ? [] : LEDGER_LIST),
                ]),
            ]
                .filter(Boolean)
                .sort((a, b) => a.localeCompare(b)),
        [masters.ledgers, rows],
    )
    const voucherTypes = useMemo(
        () =>
            [
                ...new Set([
                    ...VCH_TYPES,
                    ...masters.voucherTypes.map((row) => row.name),
                    ...rows.map((row) => row.tx_type),
                ]),
            ].filter(Boolean),
        [masters.voucherTypes, rows],
    )
    const validation = useMemo(() => {
        const raw = stmtInfo?.validation_report_json
        if (typeof raw === 'object') return raw || {}
        try {
            return JSON.parse(raw || '{}')
        } catch {
            return {}
        }
    }, [stmtInfo])

    useEffect(() => {
        const timer = setTimeout(() => {
            setQuery(Object.fromEntries(Object.entries(filters).filter(([, value]) => value !== '')))
            setPage(1)
            setSelected(new Set())
        }, 250)
        return () => clearTimeout(timer)
    }, [filters])

    const loadRows = useCallback(async () => {
        const request = ++requestId.current
        setLoading(true)
        try {
            const { data } = await bankReviewApi.list(id, { ...query, page, page_size: pageSize, data_revision: page > 1 ? rowRevision.current : undefined })
            if (request !== requestId.current) return
            rowRevision.current = data.data_revision
            setResult({ ...data, items: data.items.map(enrich) })
            setRowsError(false)
        } catch (error) {
            if (error.response?.status === 409) { rowRevision.current = null; setPage(1) }
            if (request === requestId.current) setRowsError(true)
        } finally {
            if (request === requestId.current) setLoading(false)
        }
    }, [id, query, page, pageSize])
    useEffect(() => {
        loadRows()
        return () => {
            requestId.current += 1
        }
    }, [loadRows])
    const loadPendingPosting = useCallback(async () => {
        const request = ++postingRequestId.current
        setPostingLoading(true)
        try {
            const { data } = await bankReviewApi.pendingPosting(id)
            if (request !== postingRequestId.current) return
            setPendingPosting(data.items)
            setPostingError('')
        } catch {
            if (request === postingRequestId.current)
                setPostingError('Your entries are available, but we couldn’t confirm their posting status. Retry before posting to Tally.')
        } finally {
            if (request === postingRequestId.current) setPostingLoading(false)
        }
    }, [id])
    useEffect(() => {
        setPendingPosting([])
        loadPendingPosting()
        return () => { postingRequestId.current += 1 }
    }, [loadPendingPosting])

    async function recoverPosting(batch) {
        setPushing(true)
        setError('')
        try {
            const cfg = { ...getTallyBridgeConfig(), tallyCompany: batch.company, tallyUrl: batch.tally_url }
            await postBankBatchViaBridge(batch.token, cfg)
            const { data } = await bankReviewApi.postingStatus(id, batch.token)
            if (data.status === 'posted') toast('Recorded acceptance confirmed. Entries marked as posted.', 'success')
            else if (data.status === 'not_sent') toast('The bridge confirmed that no vouchers were sent. Entries are available for posting.', 'info')
            else toast('No complete acceptance is recorded. Entries remain locked; inspect the company in Tally.', 'error')
        } catch (error) {
            setError(`Could not check posting status. ${error.message}`)
        } finally {
            await Promise.all([loadRows(), loadPendingPosting()])
            setSelected(new Set())
            setPushing(false)
        }
    }
    const loadStatement = useCallback(async () => {
        const request = ++statementRequestId.current
        setStatementLoading(true)
        try {
            const { data } = await statementsApi.get(id)
            if (request !== statementRequestId.current) return
            setStmtInfo(data)
            setStatementError(false)
            entityLedgerApi.list(data.company_id)
                .then(({ data }) => {
                    if (request === statementRequestId.current) setMappings(data)
                })
                .catch(() => {})
        } catch {
            if (request === statementRequestId.current) setStatementError(true)
        } finally {
            if (request === statementRequestId.current) setStatementLoading(false)
        }
    }, [id])
    useEffect(() => {
        loadStatement()
        return () => { statementRequestId.current += 1 }
    }, [loadStatement])

    const reviewLoading = loading || statementLoading || postingLoading
    const loadError = rowsError || statementError || Boolean(postingError)
    const reloadReview = () => Promise.all([loadRows(), loadStatement(), loadPendingPosting()])

    const statementLoaded = stmtInfo !== null
    const linkedTallyCompany = stmtInfo?.tally_company_name
    const reloadTallyMastersCache = useCallback(async () => {
        if (!statementLoaded) return
        const request = ++mastersRequestId.current
        const company = (
            linkedTallyCompany ||
            activeCompany ||
            getTallyBridgeConfig().tallyCompany ||
            ''
        ).trim()
        try {
            const [ledgers, voucherTypes] = await Promise.all([
                tallyMastersApi.listLedgers(company),
                tallyMastersApi.listVoucherTypes(company),
            ])
            if (request === mastersRequestId.current)
                setMasters({ ledgers: ledgers.data.items || [], voucherTypes: voucherTypes.data.items || [] })
        } catch {
            if (request === mastersRequestId.current) setMasters({ ledgers: [], voucherTypes: [] })
        }
    }, [activeCompany, linkedTallyCompany, statementLoaded])
    useEffect(() => {
        reloadTallyMastersCache()
    }, [reloadTallyMastersCache])

    function openEditor(row) {
        setError('')
        const narration = (row.narration || '').toLowerCase()
        const suggestion = mappings.find(
            (mapping) => mapping.entity_name && narration.includes(mapping.entity_name.toLowerCase()),
        )
        setEditor({ ...row, _suggestedLedger: suggestion?.ledger_name })
    }
    async function saveCell(row, field, value) {
        setBusy(true)
        try { await saveRow(row, { [field]: value }, false) }
        finally { setBusy(false) }
    }
    function cell(row, field, display, type = 'text', options) {
        const value = field === 'tx_date' ? parseTxDateToYYYYMMDD(row.tx_date).replace(/^(\d{4})(\d{2})(\d{2})$/, '$1-$2-$3') : row[field]
        return <BankInlineCell value={value} display={display} type={type} options={options} alwaysSelect={field === 'tx_type' || field === 'ledger'}
            label={`${field.replaceAll('_', ' ')} for transaction ${row.id}`}
            disabled={busy || isLocked(row)} onSave={value => saveCell(row, field, value)} />
    }
    function filter(key, value) {
        setFilters((previous) => ({ ...previous, [key]: value }))
    }
    function clearActiveFilter() {
        if (!activeFilter) return
        if (activeFilter === 'search') filter('search', '')
        else if (activeFilter === 'ledger') filter('ledger', '')
        else if (activeFilter === 'voucher_type') filter('voucher_type', '')
        else if (activeFilter === 'status') filter('status', '')
        else if (activeFilter === 'date') {
            filter('date_from', '')
            filter('date_to', '')
        } else if (activeFilter === 'amount') {
            filter('amount_min', '')
            filter('amount_max', '')
        }
    }
    function selectRow(id) {
        setSelected((previous) => {
            const next = new Set(previous)
            next.has(id) ? next.delete(id) : next.add(id)
            return next
        })
    }
    function openFilter(column, event) {
        filterAnchor.current = event.currentTarget
        setActiveFilter((previous) => previous === column ? '' : column)
    }
    async function revalidate() {
        const { data } = await statementsApi.revalidate(id, {})
        setStmtInfo((previous) => ({ ...previous, ...data.statement_patch }))
        return data
    }
    async function saveRow(row, draft, verify) {
        if (row._isNew) {
            await txApi.create(id, { values: draft, request_key: row._requestKey })
            try {
                await revalidate()
            } catch {
                toast('Transaction added. Recheck statement balances before verification.', 'info')
            }
            await loadRows()
            toast('Transaction added. Review and verify it before posting.', 'success')
            return
        }
        const original = {
            ...row,
            amount: String(row.amount).replace(/^-/, ''),
            balance: row.balance == null ? null : String(row.balance),
            tx_date: parseTxDateToYYYYMMDD(row.tx_date),
            direction: row.direction,
        }
        const changes = Object.fromEntries(
            Object.entries(draft).filter(([key, value]) => {
                if (key === 'tx_date') return parseTxDateToYYYYMMDD(value) !== original.tx_date
                return String(value ?? '') !== String(original[key] ?? '')
            }),
        )
        const mathChanged = ['amount', 'balance', 'direction', 'tx_type', 'tx_date'].some((key) => key in changes)
        if (!Object.keys(changes).length && !verify) return
        const { data } = await bankReviewApi.update(
            { [row.id]: row.revision },
            { ...changes, is_saved: verify && !mathChanged ? 1 : 0 },
        )
        const saved = enrich(data.items[0])
        setEditor((previous) => (previous?.id === row.id ? { ...previous, ...saved } : previous))
        try {
            if (mathChanged) {
                const validation = await revalidate()
                const flags = validation.tx_updates.find((item) => item.id === row.id)
                setEditor((previous) => (previous?.id === row.id ? { ...previous, ...flags } : previous))
                if (verify)
                    await bankReviewApi.update(
                        { [row.id]: flags?.revision || saved.revision },
                        { is_saved: 1 },
                    )
            }
            if (changes.ledger && row.clean_entity) {
                await entityLedgerApi
                    .save({
                        company_id: stmtInfo.company_id,
                        entity_name: row.clean_entity,
                        ledger_name: changes.ledger,
                    })
                    .catch(() => toast('Entry saved. The ledger suggestion could not be updated.', 'info'))
            }
            toast(
                verify ? 'Transaction verified' : 'Changes saved. Verification is required before posting.',
                'success',
            )
        } finally {
            await Promise.all([loadRows(), loadStatement()])
            setSelected(new Set())
        }
    }
    async function deleteEntries(entries) {
        await bankReviewApi.delete(revisionsFor(entries))
        if (counts.entries > entries.length)
            await revalidate().catch(() =>
                toast('Entries deleted. Recheck statement balances from More options.', 'info'),
            )
        await Promise.all([loadRows(), loadStatement()])
        setSelected(new Set())
        toast(`${entries.length} ${entries.length === 1 ? 'transaction' : 'transactions'} deleted`, 'info')
    }
    async function handleDeleteEntry(row) {
        if (busy || isLocked(row)) return
        if (!window.confirm(`Delete transaction ${row.id}?`)) return
        setBusy(true)
        setError('')
        try {
            await deleteEntries([row])
        } catch (error) {
            setError(error.message)
        } finally {
            setBusy(false)
        }
    }
    async function applyBulk() {
        const blankCount = selectedRows.filter(row => blankBankDetails(row).length > 0).length
        if (bulk === 'verify' && blankCount && !window.confirm(
            `${blankCount} selected entries have blank narration or running balance. Have you checked the PDF and confirmed these fields can remain blank?`,
        )) return
        setBusy(true)
        setError('')
        try {
            if (bulk === 'delete') await deleteEntries(selectedRows)
            else {
                await bankReviewApi.update(
                    revisionsFor(selectedRows),
                    bulk === 'ledger' ? { ledger: bulkLedger } : { is_saved: bulk === 'verify' ? 1 : 0 },
                )
                await loadRows()
                setSelected(new Set())
                toast(
                    bulk === 'ledger'
                        ? 'Ledger assigned. Entries require verification.'
                        : 'Verification status updated',
                    'success',
                )
            }
            setBulk(null)
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }
    function addEntry() {
        setEditor({ id: 'new', _isNew: true, _requestKey: crypto.randomUUID(), tx_date: '', amount: 0, tx_type: 'Payment', direction: 'Withdrawal' })
    }
    async function downloadOriginal() {
        try { const { data } = await statementsApi.source(id); downloadFile(data, stmtInfo?.file_name || 'statement') }
        catch (e) { setError(e.message) }
    }
    async function viewSource(pdfPage) {
        setError('')
        try {
            const isPdf = String(stmtInfo?.file_name || '').toLowerCase().endsWith('.pdf')
            const { data } = await (isPdf ? statementsApi.pdf(id) : statementsApi.source(id))
            const url = URL.createObjectURL(data)
            const link = document.createElement('a')
            link.href = `${url}#page=${pdfPage || 1}`
            if (!isPdf) link.download = stmtInfo?.file_name || 'statement'
            link.target = '_blank'
            link.rel = 'noopener'
            link.click()
            setTimeout(() => URL.revokeObjectURL(url), 60000)
        } catch (e) {
            setError(e.message)
        }
    }
    function editMetadata() {
        setError('')
        setMetadata({
            bank_name: stmtInfo.bank_name || '',
            account_no: stmtInfo.account_no || '',
            from_date: stmtInfo.from_date || '',
            to_date: stmtInfo.to_date || '',
            transaction_count: printedStatementSummary(validation).transaction_count ?? '',
            count_change_reason: '',
            summary_change_reason: '',
            ...Object.fromEntries(
                ['opening_balance', 'total_debits', 'total_credits', 'closing_balance'].map((key) => [
                    key,
                    printedStatementSummary(validation)[key] ?? '',
                ]),
            ),
        })
    }
    async function saveMetadata(event) {
        event.preventDefault()
        setBusy(true)
        setError('')
        try {
            const payload = { ...metadata, expected_review_revision: stmtInfo.review_revision }
            payload.transaction_count = metadata.transaction_count === '' ? null : Number(metadata.transaction_count)
            for (const key of ['opening_balance', 'total_debits', 'total_credits', 'closing_balance']) {
                if (payload[key] === '') payload[key] = null
                else payload[key] = String(payload[key])
            }
            const { data } = await statementsApi.revalidate(id, payload)
            setStmtInfo((previous) => ({ ...previous, ...data.statement_patch }))
            setMetadata(null)
            await loadRows()
            toast('Statement details updated', 'success')
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }
    async function rowsForPosting() {
        if (selected.size) return eligibleBankRows(selectedRows)
        // Posting explicitly loads all matching verified entries, beyond the displayed page.
        const entries = []
        let currentPage = 1
        let dataRevision
        while (true) {
            const { data } = await bankReviewApi.list(id, {
                ...query,
                status: query.status || 'verified',
                page: currentPage,
                data_revision: dataRevision,
                page_size: 100,
            })
            dataRevision = data.data_revision
            entries.push(...data.items.map(enrich))
            if (entries.length >= data.total || !data.items.length) break
            currentPage += 1
        }
        return eligibleBankRows(entries)
    }
    /** Pre-push sanity check on the rows that would be sent.
     *  Returns warnings and blockers so the caller
     *  can show one toast / confirm() instead of letting Tally reject the import. */
    function validateRowsBeforePush(rowsToPush) {
        const blockers = []
        const warnings = []
        if (!rowsToPush.length) {
            blockers.push('No rows match the current filters — clear filters or verify rows first.')
            return { blockers, warnings }
        }
        const verifiedOnly = rowsToPush.filter((r) => r.verified)
        if (!verifiedOnly.length) {
            blockers.push('Verify at least one entry before posting to Tally.')
        }
        const missingLedger = rowsToPush.filter((r) => !(r.ledger || '').trim())
        const missingVch = rowsToPush.filter((r) => !(r.tx_type || '').trim())
        const zeroAmount = rowsToPush.filter((r) => !positiveAmount(r.amount))
        const alreadyPushed = rowsToPush.filter((r) => r.tally_synced === 1 || r.tally_pushed_at)

        if (missingVch.length) {
            blockers.push(`${missingVch.length} row(s) have no voucher type.`)
        }
        if (zeroAmount.length) {
            blockers.push(`${zeroAmount.length} row(s) have a zero/invalid amount.`)
        }
        if (missingLedger.length) {
            const def = (getTallyLedgerDefaults().partyLedger || 'Miscellaneous Expenses').trim()
            warnings.push(
                `${missingLedger.length} row(s) have no ledger — they will use the default "${def}".`,
            )
        }
        if (alreadyPushed.length) {
            blockers.push(
                `${alreadyPushed.length} rows have already been posted. Exclude posted rows before sending new vouchers.`,
            )
        }
        return { blockers, warnings }
    }

    // Push to Tally via local bridge (browser → bridge on this PC → Tally HTTP :9000)
    async function pushToTally() {
        if (pushing || busy || reviewLoading || loadError || !stmtInfo || pendingPosting.length || error || validationProblem) return
        if (!selected.size && counts.matching_verified > 5000) {
            toast('Post up to 5,000 entries at a time. Narrow the date range or select fewer entries.', 'error')
            return
        }
        const cfg = getTallyBridgeConfig()
        if (!bankAccount) { toast('Confirm the statement bank account and ledger first.', 'error'); return }
        const ledgerDefaults = { ...getTallyLedgerDefaults(), bankLedger: bankAccount.tally_ledger }
        const importOptions = getTallyImportXmlOptions()
        const companyError = bankPostingCompanyError(stmtInfo?.tally_company_name, cfg.tallyCompany)
        if (companyError) {
            toast(companyError, 'error')
            return
        }
        setPushing(true)
        try {
            const postingRows = await rowsForPosting()
            if (postingRows.length > 5000) throw new Error('Post up to 5,000 entries at a time. Narrow the date range or select fewer entries.')
            if (postingRows.some((row) => !row.direction)) throw new Error('Select Debit or Credit for each entry before posting.')
            const hiddenCount = counts.entries - postingRows.length
            if (hiddenCount > 0) {
                const ok = window.confirm(
                    `${hiddenCount} entries are excluded by filters or selection, are pending verification, or have already been posted.\n\nContinue with the ${postingRows.length} verified, unposted rows in the current results?`,
                )
                if (!ok) return
            }
            // Pre-flight: fail fast on user-fixable problems instead of round-tripping to Tally
            // and parsing its terse error back into something readable.
            const check = validateRowsBeforePush(postingRows)
            if (check.blockers.length) {
                toast(`Unable to post: ${check.blockers.join(' ')}`, 'error', 14000)
                return
            }
            if (check.warnings.length) {
                const ok = window.confirm(`${check.warnings.join('\n')}\n\nPost these entries?`)
                if (!ok) return
            }

            const health = await fetchBridgeHealth(cfg)
            if (!health.ok || health.data?.ok !== true) {
                toast(
                    'Tally bridge not reachable. Install and run tally-bridge-app on this PC, then set the bridge URL.',
                    'error',
                    8000,
                )
                return
            }

            // Opening-balance reconciliation: ask Tally for the current bank-ledger balance
            // as of the day before the statement starts; if it disagrees with the statement's
            // opening balance, the CA has a gap (missing earlier vouchers) — warn before pushing.
            try {
                const bankLedger = (ledgerDefaults.bankLedger || '').trim()
                const opening = validation.extracted_summary?.opening_balance ?? validation.computed_summary?.opening_balance
                const stmtOpening = opening == null ? null : moneyCents(opening)
                const fromYmd = parseTxDateToYYYYMMDD(stmtInfo?.from_date)
                if (bankLedger && stmtOpening != null && fromYmd) {
                    // Tally OPENINGBALANCE on the statement's first day == closing balance
                    // of the previous day. Use SVTODATE = day before to fetch that.
                    const dayBefore = (() => {
                        const y = parseInt(fromYmd.slice(0, 4), 10)
                        const m = parseInt(fromYmd.slice(4, 6), 10) - 1
                        const d = parseInt(fromYmd.slice(6, 8), 10)
                        const dt = new Date(Date.UTC(y, m, d - 1))
                        const yy = dt.getUTCFullYear()
                        const pad = (n) => String(n).padStart(2, '0')
                        return `${yy}${pad(dt.getUTCMonth() + 1)}${pad(dt.getUTCDate())}`
                    })()
                    const balRes = await fetchTallyLedgerBalanceViaBridge(bankLedger, {
                        company: (cfg.tallyCompany || '').trim() || undefined,
                        asOf: yyyymmddToDMmmYYYY(dayBefore),
                        cfg,
                    })
                    if (balRes.ok && balRes.found && balRes.balance != null) {
                        const difference = moneyCents(balRes.balance) - stmtOpening
                        const delta = difference < 0n ? -difference : difference
                        const display = (value) => new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2 }).format(value)
                        if (delta > 100n) {
                            const ok = window.confirm(
                                `Opening-balance mismatch on bank ledger "${bankLedger}":\n\n` +
                                    `  Statement opening:  ₹${display(moneyText(stmtOpening))}\n` +
                                    `  Tally balance:       ₹${display(balRes.balance)}\n` +
                                    `  Difference:           ₹${display(moneyText(delta))}\n\n` +
                                    `Earlier vouchers are likely missing in Tally for this bank. ` +
                                    `Pushing now will leave that gap. Proceed anyway?`,
                            )
                            if (!ok) return
                        }
                    } else if (!balRes.ok) {
                        console.warn(
                            '[OpeningBalanceCheck] could not fetch Tally bank-ledger balance:',
                            balRes.message,
                        )
                    }
                }
            } catch (obErr) {
                // Reconciliation is advisory — never block the push if the lookup itself fails.
                console.warn('[OpeningBalanceCheck] skipped:', obErr?.message)
            }

            const badDateRows = collectBadTallyDateRows(postingRows)
            if (badDateRows.length) {
                const sample = badDateRows
                    .slice(0, 5)
                    .map((b) => {
                        const raw = b.raw == null || b.raw === '' ? '∅' : `"${b.raw}"`
                        return `#${b.sl_no ?? b.index} (${raw})`
                    })
                    .join(', ')
                const more = badDateRows.length > 5 ? ` (+${badDateRows.length - 5} more)` : ''
                toast(
                    `${badDateRows.length} row(s) have no/invalid date — fix in Review and retry. Affected: ${sample}${more}`,
                    'error',
                    14000,
                )
                return
            }
            const enrolledBridge = await fetchEnrolledBridge(cfg)
            let existingLedgers = []
            if (ledgerDefaults.autoCreate) {
                const live = await fetchTallyLedgersViaBridge(cfg.tallyCompany, cfg)
                if (!live.ok) throw new Error('Could not establish existing ledgers. Retry master lookup before posting.')
                existingLedgers = live.items.map(item => String(item.name || item).trim()).filter(Boolean)
            }
            const preview = (await bankReviewApi.tallyXml(id, {
                revisions: revisionsFor(postingRows),
                parts: ledgerDefaults.autoCreate ? 'masters_only' : 'vouchers_only',
                party_ledger: ledgerDefaults.partyLedger,
                party_parent: ledgerDefaults.partyParent,
                bank_parent: ledgerDefaults.bankParent,
                auto_create: ledgerDefaults.autoCreate,
                existing_ledgers: existingLedgers,
                include_sv_range: importOptions.includeSvRange,
            })).data
            if (preview.bad_date_rows?.length) {
                toast('One or more rows have no valid date. Fix them in Review and retry.', 'error', 14000)
                return
            }
            if (ledgerDefaults.autoCreate && preview.xml.includes('<LEDGER')) {
                const masters = await tallyImportXmlViaBridge(preview.xml, cfg, { importKind: 'masters' })
                if (!masters.ok) throw new Error(masters.message || 'Ledger creation was not confirmed. No vouchers were submitted.')
            }
            const { result: bridgeResult, outcome } = await submitBankPosting({
                request: { revisions: revisionsFor(postingRows), company: cfg.tallyCompany, tally_url: cfg.tallyUrl, bridge_id: enrolledBridge, account_revision: bankAccount.revision, include_sv_range: importOptions.includeSvRange },
                config: cfg,
                prepare: async body => {
                    try { return (await bankReviewApi.preparePosting(id, body)).data }
                    catch (error) {
                        const admin = JSON.parse(localStorage.getItem('pvs_user') || '{}').role === 'admin'
                        if (error.code !== 'duplicate_posting_review' || !admin) throw error
                        const reason = window.prompt(`Previously posted transactions match ${error.detail.matches.length} selected row(s). To intentionally post them again, enter an audit reason (at least 8 characters). Cancel to stop.`)
                        if (!reason || reason.trim().length < 8) throw error
                        const { data } = await bankAccountsApi.approveDuplicate(id, { revisions: body.revisions, reason })
                        return (await bankReviewApi.preparePosting(id, { ...body, duplicate_approval: data.approval_id })).data
                    }
                },
                send: postBankBatchViaBridge,
                status: async token => (await bankReviewApi.postingStatus(id, token)).data,
            })
            if (outcome.status === 'posted') {
                toast(`${postingRows.length} vouchers posted to Tally`, 'success')
            } else if (outcome.status === 'not_sent') {
                toast(`No vouchers were sent. ${bridgeResult.message}`, 'error')
            } else {
                toast(`Posting is awaiting confirmation. Entries are locked to prevent duplicates. ${bridgeResult.message || ''}`, 'error', 14000)
            }
        } catch (e) {
            toast(e.message || 'Tally bridge error', 'error', 10000)
        } finally {
            await Promise.all([loadRows(), loadPendingPosting()])
            setSelected(new Set())
            setPushing(false)
        }
    }

    const totalsDiffer = ['opening_balance', 'total_debits', 'total_credits', 'closing_balance'].some(
        (key) => {
            const extracted = (validation.normalized_summary || validation.extracted_summary)?.[key]
            const computed = validation.computed_summary?.[key]
            if (extracted == null || computed == null) return false
            try { return moneyCents(extracted) !== moneyCents(computed) }
            catch { return true }
        },
    )
    const pageCount = Math.max(1, Math.ceil(result.total / pageSize))
    const signedReversals = hasSignedReversals(validation)
    const printedSummary = printedStatementSummary(validation)
    const needsRecheck = stmtInfo?.validation_status === 'STALE'
    const validationLabel = statementValidationLabel(validation, stmtInfo?.validation_status)
    const validationProblem = statementValidationProblem(validation, stmtInfo?.validation_status)
    const postingCount = selected.size ? eligibleBankRows(selectedRows).length : counts.matching_verified || 0
    const totals = [
        [
            'Opening balance',
            validation.computed_summary?.opening_balance ?? validation.extracted_summary?.opening_balance,
        ],
        [signedReversals ? 'Entry debits' : 'Total debits', counts.debits],
        [signedReversals ? 'Entry credits' : 'Total credits', counts.credits],
        [
            'Closing balance',
            validation.computed_summary?.closing_balance ?? validation.extracted_summary?.closing_balance,
        ],
    ]
    return (
        <div className="bank-review-page">
            <header className="reference-review-header">
                <div className="reference-review-title">
                    <Link to="/statements" className="icon-button" aria-label="Back to statements"><ArrowLeft size={14} /></Link>
                    <h1>Review &amp; Entry</h1>
                    {validationLabel && <span className={`reference-validation ${statementFinancialPass(validation, stmtInfo?.validation_status) ? 'is-ok' : ''}`}>{validationLabel}</span>}
                    <span className="reference-pending">{counts.pending || 0} pending</span>
                </div>
                <div className="reference-review-actions">
                <button className="icon-button" aria-label="Add transaction" title="Add transaction" onClick={addEntry} disabled={busy || pushing}><Plus size={16} /></button>
                <MoreActions>
                    <button className="btn btn-ghost btn-sm" disabled={busy || !stmtInfo} onClick={async () => {
                        setBusy(true)
                        setError('')
                        try {
                            const response = await bankReviewApi.export(id)
                            downloadFile(response.data, `bank-statement-${id}.csv`)
                        } catch (e) {
                            setError(e.message)
                        } finally {
                            setBusy(false)
                        }
                    }}>
                        Export CSV
                    </button>
                    <label className="bank-view-option">
                        <input type="checkbox" checked={showBalance} onChange={(event) => setShowBalance(event.target.checked)} />
                        Show running balance
                    </label>
                    <button className="btn btn-ghost btn-sm" disabled={!stmtInfo} onClick={editMetadata}>
                        <FileText size={16} />
                        Statement details
                    </button>
                    <button className="btn btn-ghost btn-sm" onClick={() => setTallyBridgeOpen(true)}>
                        <Link2 size={16} />
                        Tally connection
                    </button>
                    <button
                        className="btn btn-ghost btn-sm"
                        disabled={busy || !counts.entries}
                        onClick={async () => {
                            setBusy(true)
                            setError('')
                            try {
                                await revalidate()
                                await loadRows()
                                toast('Statement balances checked', 'success')
                            } catch (e) {
                                setError(e.message)
                            } finally {
                                setBusy(false)
                            }
                        }}
                    >
                        <RefreshCw size={16} />
                        Recheck balances
                    </button>
                    {/\.pdf$/i.test(stmtInfo?.file_name || '') && (
                        <button className="btn btn-ghost btn-sm" onClick={() => viewSource(1)}>
                            <FileText size={16} />
                            View source statement
                        </button>
                    )}
                </MoreActions>
                <button
                    className="btn btn-primary"
                    onClick={pushToTally}
                    disabled={pushing || busy || reviewLoading || loadError || !stmtInfo || Boolean(error) || Boolean(validationProblem) || pendingPosting.length > 0 || !postingCount}
                    title={
                        selected.size
                            ? 'Post selected verified entries'
                            : 'Post verified entries across all pages of the current results'
                    }
                >
                    <Send size={16} />
                    {pushing
                        ? 'Posting…'
                        : selected.size
                          ? `Post selected (${postingCount})`
                          : 'Post to Tally'}
                </button>
                </div>
                <div className="reference-statement-strip">
                <button className="reference-statement-context" onClick={editMetadata} disabled={!stmtInfo} title="Edit statement details">
                    {[stmtInfo?.company_name, stmtInfo?.bank_name, stmtInfo?.account_no ? `A/c ${stmtInfo.account_no}` : '', stmtInfo ? `${fmtDate(stmtInfo.from_date)} – ${fmtDate(stmtInfo.to_date)}` : statementLoading ? 'Loading statement…' : 'Statement details unavailable'].filter(Boolean).join(' | ')}
                </button>
            <div className="bank-overview" aria-label="Statement totals">
                {totals.map(([label, value]) => (
                    <div key={label} title={label}>
                        <span>{({'Opening balance':'Open', 'Total debits':'Dr', 'Total credits':'Cr', 'Closing balance':'Cls'})[label] || label}</span>
                        <strong>{value != null ? `₹${amountFormatter.format(value)}` : '—'}</strong>
                    </div>
                ))}
            </div>
                <span className="reference-row-count">{counts.entries || 0} rows</span>
                </div>
            </header>
            {stmtInfo && <BankAccountBinding statementId={id} companyId={stmtInfo.company_id} revision={stmtInfo.review_revision} onChange={setBankAccount} onReload={reloadReview} />}
            {stmtInfo && <button className="btn btn-ghost btn-sm" type="button" onClick={downloadOriginal}>Download original source</button>}
            {stmtInfo && <ExtractionReview statementId={id} revision={stmtInfo.review_revision} onSource={viewSource} onReload={reloadReview} onEditSummary={editMetadata} onEditEntry={row => openEditor(enrich(row))}
                validationProblem={validationProblem} recheckDisabled={busy || pushing || pendingPosting.length > 0}
                onRecheck={async () => { setBusy(true); setError(''); try { await revalidate(); await loadRows() } catch (e) { setError(e.message) } finally { setBusy(false) } }}
                formatStatus={validation.extraction?.recipe?.recipe_status}
                onConfirmFormat={statementFinancialPass(validation, stmtInfo?.validation_status) ? async (note) => {
                    await bankReviewApi.confirmFormat(id, { note })
                    await reloadReview()
                } : null}
                onRevokeFormat={validation.extraction?.recipe?.recipe_status === 'promoted' ? async (note) => {
                    await bankReviewApi.revokeFormat(id, { note })
                    await reloadReview()
                } : null}>
            {!rowsError && counts.missing_details > 0 && <Notice>
                <strong>{counts.missing_details} of {counts.entries} entries need review for blank details.</strong>{' '}
                <button type="button" className="btn btn-ghost btn-sm" disabled={busy || pushing}
                    onClick={() => { setFilters({ ...initialFilters, status: 'missing_details' }); setSelected(new Set()); setActiveFilter('') }}>
                    Review entries
                </button>
            </Notice>}
            </ExtractionReview>}
            {validation.extraction?.source_activities?.length > 0 && <Notice>
                <strong>{validation.extraction.source_activities_count ?? validation.extraction.source_activities.length} failed activities are preserved separately.</strong>
                <p>These printed activities have no posted debit or credit. They are excluded from vouchers.</p>
                <details><summary>View source activities</summary>
                    <ul>{validation.extraction.source_activities.slice(0, 25).map((activity, index) =>
                        <li key={index}>Page {activity.page_number} · {activity.date} · {activity.description}
                            {Object.entries(activity.raw_amounts || {}).map(([field, value]) =>
                                <span key={field}>{' · '}{field}: {value === '' ? 'blank' : value}</span>)}
                        </li>)}</ul>
                    {(validation.extraction.source_activities_count ?? validation.extraction.source_activities.length) > 25 && <p>Showing the first 25. All activities remain in the saved source evidence.</p>}
                </details>
            </Notice>}
            {signedReversals && <Notice>
                <strong>The statement includes negative debit or credit entries.</strong>
                <p>These reversals are recorded as positive entries in the opposite direction. Entry totals can therefore differ from the printed totals while keeping the same net balance.</p>
                <p>
                    PDF debits: <strong>{printedSummary.total_debits != null ? `₹${amountFormatter.format(printedSummary.total_debits)}` : 'Not provided'}</strong>
                    {' · '}PDF credits: <strong>{printedSummary.total_credits != null ? `₹${amountFormatter.format(printedSummary.total_credits)}` : 'Not provided'}</strong>
                </p>
            </Notice>}
            {validation.checks?.source_reversals?.ok === false && <Notice tone="error">
                The original reversal evidence is missing or no longer matches these entries. Restore the original financial values or reimport the statement before verification.
            </Notice>}
            {error && (
                <Notice tone="error" onDismiss={() => setError('')}>
                    {error}
                </Notice>
            )}
            {loadError && <Notice tone="error">
                <p>{rowsError || statementError ? 'We couldn’t load the full statement. Retry to finish loading.' : postingError}</p>
                <button className="btn btn-secondary btn-sm" disabled={reviewLoading || busy || pushing} onClick={reloadReview}>
                    <RefreshCw size={14} className={reviewLoading ? 'spin' : ''} aria-hidden />
                    {reviewLoading ? 'Retrying…' : 'Retry loading'}
                </button>
            </Notice>}
            {pendingPosting.map((batch) => <Notice key={batch.token}>
                <div className="bank-posting-notice">
                    <div><strong>{batch.transaction_ids.length} transactions awaiting posting confirmation</strong><p>Entries are locked to prevent duplicate vouchers. Check the recorded result for {batch.company}.</p></div>
                    <button className="btn btn-ghost btn-sm" disabled={pushing} onClick={() => recoverPosting(batch)}>Check posting status</button>
                </div>
            </Notice>)}
            <section className="bank-transactions" aria-label="Statement transactions">
                {activeFilter && (
                    <ColumnFilterPopup key={activeFilter} anchor={filterAnchor.current} onClose={closeFilter}>
                        <div className="bank-filter-head">
                            <span id="bank-filter-title">{{ date: 'Date', search: 'Narration', amount: 'Amount', voucher_type: 'Voucher type', ledger: 'Ledger', status: 'Status' }[activeFilter]} filter</span>
                            <div className="bank-filter-head-actions">
                                <button className="btn btn-ghost btn-sm" onClick={clearActiveFilter} disabled={loading || busy}>
                                    Clear
                                </button>
                                <button
                                    className="icon-button"
                                    aria-label="Close filter"
                                    onClick={() => {
                                        closeFilter()
                                        filterAnchor.current?.focus()
                                    }}
                                >
                                    <X size={14} />
                                </button>
                            </div>
                        </div>
                        {activeFilter === 'date' && (
                            <>
                                <label>
                                    From date
                                    <input
                                        className="form-control"
                                        type="date"
                                        value={filters.date_from}
                                        onChange={(e) => filter('date_from', e.target.value)}
                                    />
                                </label>
                                <label>
                                    To date
                                    <input
                                        className="form-control"
                                        type="date"
                                        min={filters.date_from || undefined}
                                        value={filters.date_to}
                                        onChange={(e) => filter('date_to', e.target.value)}
                                    />
                                </label>
                            </>
                        )}
                        {activeFilter === 'search' && (
                            <label>
                                Search narration
                                <input
                                    className="form-control"
                                    aria-label="Search transactions"
                                    placeholder="Type narration text"
                                    value={filters.search}
                                    onChange={(e) => filter('search', e.target.value)}
                                />
                            </label>
                        )}
                        {activeFilter === 'amount' && (
                            <>
                                <label>
                                    Minimum amount
                                    <input
                                        className="form-control"
                                        type="number"
                                        min="0"
                                        step="0.01"
                                        value={filters.amount_min}
                                        onChange={(e) => filter('amount_min', e.target.value)}
                                        placeholder="₹ 0.00"
                                    />
                                </label>
                                <label>
                                    Maximum amount
                                    <input
                                        className="form-control"
                                        type="number"
                                        min="0"
                                        step="0.01"
                                        value={filters.amount_max}
                                        onChange={(e) => filter('amount_max', e.target.value)}
                                        placeholder="No limit"
                                    />
                                </label>
                            </>
                        )}
                        {activeFilter === 'voucher_type' && (
                            <label>
                                Voucher type
                                <select className="form-control" value={filters.voucher_type} onChange={(e) => filter('voucher_type', e.target.value)}>
                                    <option value="">All types</option>
                                    {voucherTypes.map((type) => (
                                        <option key={type}>{type}</option>
                                    ))}
                                </select>
                            </label>
                        )}
                        {activeFilter === 'ledger' && (
                            <label>
                                Ledger
                                <input
                                    className="form-control"
                                    list="bank-filter-ledgers"
                                    value={filters.ledger}
                                    onChange={(e) => filter('ledger', e.target.value)}
                                    placeholder="All ledgers"
                                />
                                <datalist id="bank-filter-ledgers">
                                    {ledgers.map((name) => (
                                        <option key={name} value={name} />
                                    ))}
                                </datalist>
                            </label>
                        )}
                        {activeFilter === 'status' && (
                            <label>
                                Status
                                <select
                                    className="form-control"
                                    value={filters.status}
                                    onChange={(e) => filter('status', e.target.value)}
                                >
                                    <option value="">All status ({counts.entries || 0})</option>
                                    <option value="pending">Pending ({counts.pending || 0})</option>
                                    <option value="verified">Verified ({counts.verified || 0})</option>
                                    <option value="posted">Posted ({counts.posted || 0})</option>
                                    <option value="attention">Needs attention ({counts.attention || 0})</option>
                                    <option value="missing_details">Blank details ({counts.missing_details || 0})</option>
                                </select>
                            </label>
                        )}
                        <button className="btn btn-primary btn-sm bank-filter-done" onClick={() => {
                            closeFilter()
                            filterAnchor.current?.focus()
                        }}>Done</button>
                    </ColumnFilterPopup>
                )}
                {(hasFilters || !needsRecheck && counts.attention > 0 || totalsDiffer) && (
                    <div className="bank-filter-summary">
                        {totalsDiffer && (
                            <button className="bank-attention-link" onClick={editMetadata}>
                                Statement totals differ · Review totals
                            </button>
                        )}
                        {!needsRecheck && counts.attention > 0 && (
                            <button
                                className="bank-attention-link"
                                onClick={() =>
                                    filter('status', filters.status === 'attention' ? '' : 'attention')
                                }
                            >
                                {counts.attention} balance{' '}
                                {counts.attention === 1 ? 'discrepancy' : 'discrepancies'}
                            </button>
                        )}
                        {hasFilters && (
                            <>
                                <span>{result.total} matching transactions</span>
                                <button
                                    className="btn btn-ghost btn-sm"
                                    onClick={() => setFilters(initialFilters)}
                                >
                                    Clear filters
                                </button>
                            </>
                        )}
                    </div>
                )}
                {selected.size > 0 && (
                    <div className="bank-bulk-bar" aria-label="Selected transaction actions">
                        <strong>{selected.size} selected on this page</strong>
                        <button
                            className="btn btn-ghost btn-sm"
                            onClick={() => {
                                setBulkLedger('')
                                setBulk('ledger')
                            }}
                        >
                            Assign ledger
                        </button>
                        <button className="btn btn-ghost btn-sm" onClick={() => setBulk('verify')}>
                            <CheckCircle2 size={15} />
                            Verify
                        </button>
                        <MoreActions>
                            <button className="btn btn-ghost btn-sm" onClick={() => setBulk('pending')}>
                                Mark pending
                            </button>
                            <button className="btn btn-ghost btn-sm" onClick={() => setBulk('delete')}>
                                <Trash2 size={15} />
                                Delete selected
                            </button>
                        </MoreActions>
                        <button
                            className="icon-button"
                            aria-label="Clear selection"
                            onClick={() => setSelected(new Set())}
                        >
                            <X size={17} />
                        </button>
                    </div>
                )}
                <div
                    className="bank-table-scroll"
                    aria-busy={loading}
                    tabIndex={0}
                    role="region"
                    aria-label="Transaction entries"
                >
                        <table className={`bank-entry-table${showBalance ? ' bank-entry-table--balance' : ''}`}>
                        <caption className="sr-only">
                            Statement transactions. Amounts are in Indian rupees. Open
                            transaction details to edit or verify an entry.
                        </caption>
                        <colgroup>
                            <col style={{width:32}} /><col style={{width:36}} /><col style={{width:105}} />
                            <col style={{width:320}} /><col style={{width:105}} /><col style={{width:110}} />
                            <col style={{width:175}} />{showBalance && <col style={{width:110}} />}<col style={{width:145}} /><col style={{width:80}} />
                        </colgroup>
                        <thead>
                            <tr>
                                <th>
                                    <input
                                        type="checkbox"
                                        aria-label="Select all unposted entries on this page"
                                        checked={allSelected}
                                        disabled={loading || !selectable.length}
                                        ref={(node) => {
                                            if (node) node.indeterminate = selected.size > 0 && !allSelected
                                        }}
                                        onChange={() =>
                                            setSelected(
                                                allSelected
                                                    ? new Set()
                                                    : new Set(selectable.map((row) => row.id)),
                                            )
                                        }
                                    />
                                </th>
                                <th scope="col" className="bank-serial">No.</th>
                                <th scope="col">
                                    <span className="review-header-filter">
                                        Date
                                        <button
                                            className={`reference-filter-trigger ${activeFilter === 'date' ? 'is-open' : ''} ${(filters.date_from || filters.date_to) ? 'has-value' : ''}`}
                                            aria-label="Filter date"
                                            aria-expanded={activeFilter === 'date'}
                                            aria-controls={activeFilter ? "bank-filters" : undefined}
                                            aria-haspopup="dialog"
                                            onClick={(event) => openFilter('date', event)}
                                            title={filters.date_from || filters.date_to ? 'Date filter active' : 'Filter by date'}
                                        >
                                            <Filter size={12} />
                                        </button>
                                    </span>
                                </th>
                                <th scope="col">
                                    <span className="review-header-filter">
                                        Narration
                                        <button
                                            className={`reference-filter-trigger ${activeFilter === 'search' ? 'is-open' : ''} ${filters.search ? 'has-value' : ''}`}
                                            aria-label="Filter narration"
                                            aria-expanded={activeFilter === 'search'}
                                            aria-controls={activeFilter ? "bank-filters" : undefined}
                                            aria-haspopup="dialog"
                                            onClick={(event) => openFilter('search', event)}
                                            title={filters.search ? 'Narration filter active' : 'Filter by narration'}
                                        >
                                            <Filter size={12} />
                                        </button>
                                    </span>
                                </th>
                                <th scope="col" className="bank-numeric">
                                    <span className="review-header-filter">
                                        Amount
                                        <button
                                            className={`reference-filter-trigger ${activeFilter === 'amount' ? 'is-open' : ''} ${(filters.amount_min || filters.amount_max) ? 'has-value' : ''}`}
                                            aria-label="Filter amount"
                                            aria-expanded={activeFilter === 'amount'}
                                            aria-controls={activeFilter ? "bank-filters" : undefined}
                                            aria-haspopup="dialog"
                                            onClick={(event) => openFilter('amount', event)}
                                            title={filters.amount_min || filters.amount_max ? 'Amount filter active' : 'Filter by amount'}
                                        >
                                            <Filter size={12} />
                                        </button>
                                    </span>
                                </th>
                                <th scope="col">
                                    <span className="review-header-filter">
                                        Voucher
                                        <button
                                            className={`reference-filter-trigger ${activeFilter === 'voucher_type' ? 'is-open' : ''} ${filters.voucher_type ? 'has-value' : ''}`}
                                            aria-label="Filter voucher"
                                            aria-expanded={activeFilter === 'voucher_type'}
                                            aria-controls={activeFilter ? "bank-filters" : undefined}
                                            aria-haspopup="dialog"
                                            onClick={(event) => openFilter('voucher_type', event)}
                                            title={filters.voucher_type ? `Voucher filter: ${filters.voucher_type}` : 'Filter by voucher'}
                                        >
                                            <Filter size={12} />
                                        </button>
                                    </span>
                                </th>
                                <th scope="col">
                                    <span className="review-header-filter">
                                        Ledger
                                        <button
                                            className={`reference-filter-trigger ${activeFilter === 'ledger' ? 'is-open' : ''} ${filters.ledger ? 'has-value' : ''}`}
                                            aria-label="Filter ledger"
                                            aria-expanded={activeFilter === 'ledger'}
                                            aria-controls={activeFilter ? "bank-filters" : undefined}
                                            aria-haspopup="dialog"
                                            onClick={(event) => openFilter('ledger', event)}
                                            title={filters.ledger ? `Ledger filter: ${filters.ledger}` : 'Filter by ledger'}
                                        >
                                            <Filter size={12} />
                                        </button>
                                    </span>
                                </th>
                                {showBalance && <th scope="col" className="bank-numeric">Balance</th>}
                                <th scope="col">
                                    <span className="review-header-filter">
                                        Status
                                        <button
                                            className={`reference-filter-trigger ${activeFilter === 'status' ? 'is-open' : ''} ${filters.status ? 'has-value' : ''}`}
                                            aria-label="Filter status"
                                            aria-expanded={activeFilter === 'status'}
                                            aria-controls={activeFilter ? "bank-filters" : undefined}
                                            aria-haspopup="dialog"
                                            onClick={(event) => openFilter('status', event)}
                                            title={filters.status ? `Status filter: ${filters.status}` : 'Filter by status'}
                                        >
                                            <Filter size={12} />
                                        </button>
                                    </span>
                                </th>
                                <th scope="col">
                                    Actions
                                </th>
                            </tr>
                        </thead>
                        <tbody>
                            {!loading &&
                                !rowsError &&
                                rows.map((row, index) => (
                                    <tr key={row.id} className={`${!needsRecheck && row.math_mismatch_flag === 1 ? 'is-math-mismatch' : ''} ${selected.has(row.id) ? 'is-selected' : ''} ${row.direction === 'Withdrawal' ? 'is-debit' : row.direction === 'Deposit' ? 'is-credit' : ''}`}>
                                        <td>
                                            <input
                                                type="checkbox"
                                                aria-label={`Select transaction ${row.id}`}
                                                checked={selected.has(row.id)}
                                                disabled={isLocked(row)}
                                                onChange={() => selectRow(row.id)}
                                            />
                                        </td>
                                        <td className="bank-serial">{row.validation_index != null ? row.validation_index + 1 : (result.page - 1) * pageSize + index + 1}</td>
                                        <td className="bank-date">{cell(row,'tx_date',fmtDate(row.tx_date),'date')}</td>
                                        <td className="bank-narration-cell">{cell(row,'narration',row.narration || 'Add narration')}
                                            {!row.verified && !isLocked(row) && blankBankDetails(row).length > 0 &&
                                                <button type="button" className="bank-blank-details" onClick={() => openEditor(row)}>
                                                    Review blank {blankBankDetails(row).join(' and ')}
                                                </button>}
                                        </td>
                                        <td className="bank-numeric">{cell(row,'amount',`₹${amountFormatter.format(String(row.amount).replace(/^-/, ''))}`,'number')}</td>
                                        <td>{cell(row,'tx_type',row.tx_type,'text',voucherTypes.map(value => ({value,label:value})))}</td>
                                        <td>{cell(row,'ledger',row.ledger || 'Assign ledger','text',[{value:'',label:'— Select ledger —'}, ...ledgers.map(value => ({value,label:value}))])}</td>
                                        {showBalance && <td className="bank-numeric">{row.balance == null ? '—' : amountFormatter.format(row.balance)}</td>}
                                        <td>
                                            <button
                                                className="bank-status-button"
                                                aria-label={`Review transaction ${row.id}: ${isPosted(row) ? 'Posted' : row.posting_batch_id ? 'Posting locked' : !needsRecheck && row.math_mismatch_flag === 1 ? 'Needs review' : row.verified ? 'Verified' : 'Pending'}`}
                                                onClick={() => openEditor(row)}
                                            >
                                                <StatusBadge
                                                    status={
                                                        row.posting_batch_id ? 'uncertain' : isPosted(row)
                                                            ? 'posted'
                                                            : !needsRecheck && row.math_mismatch_flag === 1
                                                              ? 'mismatch'
                                                              : row.verified
                                                                ? 'verified'
                                                                : 'pending'
                                                    }
                                                />
                                                <ChevronRight size={14} />
                                            </button>
                                        </td>
                                        <td className="bank-row-actions"><div>
                                            <button className="icon-button" aria-label={`Open transaction ${row.id}`} onClick={() => openEditor(row)}><ChevronRight size={14} /></button>
                                            <button
                                                className="icon-button"
                                                aria-label={`Delete transaction ${row.id}`}
                                                disabled={isLocked(row) || busy}
                                                onClick={() => handleDeleteEntry(row)}
                                            >
                                                <Trash2 size={14} />
                                            </button>
                                        </div></td>
                                    </tr>
                                ))}
                        </tbody>
                    </table>
                    {loading && <EmptyState title="Loading transactions…" loading />}
                    {!loading && !rows.length && !rowsError && (
                        <EmptyState
                            title={hasFilters ? 'No matching transactions' : 'No transactions yet'}
                            description={
                                hasFilters
                                    ? 'Adjust or clear the filters to see more entries.'
                                    : 'Add a transaction if an entry is missing from the statement.'
                            }
                        >
                            {hasFilters && (
                                <button className="btn btn-ghost" onClick={() => setFilters(initialFilters)}>
                                    Clear filters
                                </button>
                            )}
                        </EmptyState>
                    )}
                </div>
                <footer className="bank-pagination">
                    <span>
                        {result.total
                            ? `${(result.page - 1) * pageSize + 1}–${Math.min(result.page * pageSize, result.total)} of ${result.total}`
                            : '0 transactions'}
                    </span>
                    <div>
                        <label>
                            Rows per page
                            <select
                                className="form-control"
                                value={pageSize}
                                onChange={(e) => {
                                    const size = Number(e.target.value)
                                    setPageSize(size)
                                    try { localStorage.setItem('bank_review_page_size', String(size)) }
                                    catch { /* The current selection still works without persistence. */ }
                                    setPage(1)
                                    setSelected(new Set())
                                }}
                            >
                                <option>25</option>
                                <option>50</option>
                                <option>100</option>
                            </select>
                        </label>
                        <button
                            className="icon-button"
                            aria-label="Previous page"
                            disabled={loading || result.page <= 1}
                            onClick={() => {
                                setPage(result.page - 1)
                                setSelected(new Set())
                            }}
                        >
                            <ChevronLeft size={18} />
                        </button>
                        <span>
                            {result.page} / {pageCount}
                        </span>
                        <button
                            className="icon-button"
                            aria-label="Next page"
                            disabled={loading || result.page >= pageCount}
                            onClick={() => {
                                setPage(result.page + 1)
                                setSelected(new Set())
                            }}
                        >
                            <ChevronRight size={18} />
                        </button>
                    </div>
                </footer>
            </section>
            {editor && (
                <BankTransactionEditor
                    key={editor.id}
                    row={editor}
                    statement={stmtInfo}
                    ledgers={ledgers}
                    voucherTypes={voucherTypes}
                    onSave={saveRow}
                    onDelete={(row) => deleteEntries([row])}
                    onClose={() => setEditor(null)}
                    onSource={viewSource}
                />
            )}
            {bulk && (
                <Modal
                    label="Update selected transactions"
                    busy={busy}
                    onClose={() => setBulk(null)}
                    className="bank-bulk-dialog"
                >
                    <header className="dialog-header">
                        <div>
                            <h2>
                                {bulk === 'ledger'
                                    ? 'Assign ledger'
                                    : bulk === 'delete'
                                      ? 'Delete transactions'
                                      : bulk === 'verify'
                                        ? 'Verify transactions'
                                        : 'Mark transactions pending'}
                            </h2>
                            <p>{selected.size} selected entries on this page.</p>
                        </div>
                        <button
                            className="icon-button"
                            aria-label="Close bulk action"
                            disabled={busy}
                            onClick={() => setBulk(null)}
                        >
                            <X size={18} />
                        </button>
                    </header>
                    <div className="bank-editor-body">
                        {error && <Notice tone="error">{error}</Notice>}
                        {bulk === 'ledger' ? (
                            <label className="bank-form-label">
                                Ledger
                                <input
                                    autoFocus
                                    required
                                    className="form-control"
                                    list="bank-bulk-ledgers"
                                    value={bulkLedger}
                                    onChange={(e) => setBulkLedger(e.target.value)}
                                />
                                <datalist id="bank-bulk-ledgers">
                                    {ledgers.map((name) => (
                                        <option key={name} value={name} />
                                    ))}
                                </datalist>
                                <small>
                                    Changing the ledger returns the entries to pending verification.
                                </small>
                            </label>
                        ) : (
                            <p>
                                {bulk === 'delete'
                                    ? 'These entries will be deleted. Source files and the deletion audit history are retained.'
                                    : bulk === 'verify'
                                      ? 'Confirm that the selected entries agree with the source statement and have the correct ledgers.'
                                      : 'These entries will require verification before posting to Tally.'}
                            </p>
                        )}
                    </div>
                    <footer className="dialog-footer">
                        <button className="btn btn-ghost" disabled={busy} onClick={() => setBulk(null)}>
                            Cancel
                        </button>
                        <button
                            className={`btn ${bulk === 'delete' ? 'btn-danger' : 'btn-primary'}`}
                            disabled={busy || (bulk === 'ledger' && !bulkLedger.trim())}
                            onClick={applyBulk}
                        >
                            {busy ? 'Saving…' : bulk === 'delete' ? 'Delete transactions' : 'Confirm'}
                        </button>
                    </footer>
                </Modal>
            )}
            {metadata && (
                <Modal
                    label="Statement details"
                    busy={busy}
                    onClose={() => setMetadata(null)}
                    className="bank-entry-dialog"
                >
                    <form onSubmit={saveMetadata}>
                        <header className="dialog-header">
                            <div>
                                <h2>Statement details</h2>
                                <p>
                                    Enter totals printed on the source statement to check extracted entries. Clearing an existing total requires a source-review reason.
                                </p>
                                <label>Source-review reason (required when clearing a total)<input value={metadata.summary_change_reason || ''} maxLength={1000} onChange={e => setMetadata(previous => ({ ...previous, summary_change_reason: e.target.value }))}/></label>
                            </div>
                            <button
                                type="button"
                                className="icon-button"
                                aria-label="Close statement details"
                                onClick={() => setMetadata(null)}
                            >
                                <X size={18} />
                            </button>
                        </header>
                        <div className="bank-editor-body">
                            {error && <Notice tone="error">{error}</Notice>}
                            <fieldset disabled={busy} className="bank-editor-fields">
                                {[
                                    ['Bank name', 'bank_name'],
                                    ['Account number', 'account_no'],
                                    ['From date', 'from_date'],
                                    ['To date', 'to_date'],
                                    ['Opening balance', 'opening_balance'],
                                    ['Total debits', 'total_debits'],
                                    ['Total credits', 'total_credits'],
                                    ['Closing balance', 'closing_balance'],
                                ].map(([label, key], index) => (
                                    <label key={key}>
                                        {label}
                                        <input
                                            className="form-control"
                                            type={index > 3 ? 'number' : 'text'}
                                            step={index > 3 ? '0.01' : undefined}
                                            placeholder={
                                                index === 2 || index === 3 ? 'DD/MM/YYYY' : undefined
                                            }
                                            value={metadata[key]}
                                            onChange={(e) =>
                                                setMetadata((previous) => ({
                                                    ...previous,
                                                    [key]: e.target.value,
                                                }))
                                            }
                                        />
                                    </label>
                                ))}
                                <label>Printed transaction count
                                    <input className="form-control" type="number" min="0" step="1" max="1000000000" placeholder="Not printed"
                                        value={metadata.transaction_count} onChange={e => setMetadata(previous => ({ ...previous, transaction_count: e.target.value }))} />
                                </label>
                                <label>Reason for changing the printed count
                                    <input className="form-control" maxLength={500} value={metadata.count_change_reason}
                                        onChange={e => setMetadata(previous => ({ ...previous, count_change_reason: e.target.value }))} />
                                </label>
                            </fieldset>
                        </div>
                        <footer className="dialog-footer">
                            <button
                                className="btn btn-ghost"
                                type="button"
                                onClick={() => setMetadata(null)}
                                disabled={busy}
                            >
                                Cancel
                            </button>
                            <button className="btn btn-primary" disabled={busy}>
                                {busy ? 'Saving…' : 'Save & recheck'}
                            </button>
                        </footer>
                    </form>
                </Modal>
            )}
            {tallyBridgeOpen && (
                <Modal label="Tally connection" onClose={() => setTallyBridgeOpen(false)}>
                    <div className="bank-editor-body">
                        <TallyBridgeSettingsPanel
                            mode="modal"
                            onClose={() => setTallyBridgeOpen(false)}
                            onMastersUpdated={reloadTallyMastersCache}
                        />
                    </div>
                </Modal>
            )}
        </div>
    )
}
