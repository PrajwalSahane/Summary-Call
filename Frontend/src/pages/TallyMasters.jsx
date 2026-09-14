import { useToast, useTally } from '../contexts'
import PropTypes from 'prop-types'
import { EmptyState, Notice, PageHeader } from '../components/WorkspaceUI'
import { Link } from 'react-router-dom'
/** Company and account setup required for bank statement posting. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
    RefreshCw,
    Trash2,
    Plus,
    Search,
    Building2,
    BookOpen,
    FileSpreadsheet,
} from 'lucide-react'
import { tallyMastersApi } from '../api'
import { fmtDate } from '../utils'
import '../styles/tally-masters.css'
import {
    fetchTallyCompaniesViaBridge,
    fetchTallyLedgersViaBridge,
    fetchTallyVoucherTypesViaBridge,
} from '../tallyBridge'

const TABS = [
    { id: 'company', label: 'Company', icon: Building2 },
    { id: 'ledgers', label: 'Ledgers', icon: BookOpen },
    { id: 'voucher-types', label: 'Voucher Types', icon: FileSpreadsheet },
]

function fmt(v) {
    if (v == null || v === '') return '—'
    if (typeof v === 'object') return JSON.stringify(v).slice(0, 80)
    return String(v)
}

function normalizeMetadata(meta) {
    if (!meta) return {}
    if (typeof meta === 'string') {
        try {
            const parsed = JSON.parse(meta)
            return parsed && typeof parsed === 'object' ? parsed : {}
        } catch {
            return {}
        }
    }
    return typeof meta === 'object' ? meta : {}
}

function normalizeMasterRows(items) {
    const rows = Array.isArray(items) ? items : []
    return rows.map((r) => ({ ...r, metadata: normalizeMetadata(r?.metadata) }))
}

function TabBar({ active, onPick }) {
    return (
        <div className="tab-bar">
            {TABS.map((t) => {
                const Icon = t.icon
                const isActive = active === t.id
                return (
                    <button
                        key={t.id}
                        onClick={() => onPick(t.id)}
                        aria-pressed={isActive}
                        className={`tab-bar-btn ${isActive ? 'active' : ''}`}
                    >
                        <Icon size={14} />
                        {t.label}
                    </button>
                )
            })}

        </div>
    )
}

function Toolbar({ activeCompany, onPull, onReset, pulling, extras, showCompanyBadge = true }) {
    const { bridgeHealth } = useTally()
    return (
        <div className="tally-record-toolbar">
            {showCompanyBadge && (
                <div
                    style={{
                        padding: '6px 10px',
                        borderRadius: 'var(--r-md)',
                        background: 'var(--glass)',
                        border: '1px solid var(--border)',
                        fontSize: 'var(--text-md)',
                        color: 'var(--text-2)',
                    }}
                >
                    Company: <b style={{ color: 'var(--text-1)' }}>{activeCompany || '— not selected —'}</b>
                </div>
            )}
            <button
                onClick={onPull}
                disabled={pulling || !bridgeHealth.ok || (showCompanyBadge && !activeCompany)}
                className="btn btn-primary"
            >
                <RefreshCw size={13} className={pulling ? 'spin' : ''} />
                {pulling ? 'Pulling…' : 'Pull from Tally'}
            </button>
            {onReset && (
                <button onClick={onReset} disabled={pulling || !activeCompany} className="btn btn-ghost">
                    <Trash2 size={13} />
                    Clear cache
                </button>
            )}
            <div style={{ flex: 1 }} />
            {extras}
        </div>
    )
}

function SearchBox({ value, onChange, placeholder = 'Search…' }) {
    return (
        <div className="tally-record-search">
            <Search size={13} style={{ color: 'var(--text-3)' }} />
            <input
                value={value}
                onChange={(e) => onChange(e.target.value)}
                placeholder={placeholder}
                aria-label={placeholder}
                style={{
                    background: 'transparent',
                    border: 'none',
                    outline: 'none',
                    color: 'var(--text-1)',
                    fontSize: 'var(--text-md)',
                    width: 180,
                }}
            />
        </div>
    )
}

function DataTable({
    columns,
    rows,
    empty = 'No saved records match this view. Check your search or refresh from Tally.',
}) {
    if (!rows.length)
        return (
            <div className="card">
                <EmptyState title="No records to display" description={empty} />
            </div>
        )
    return (
        <div
            className="tally-data-table"
            style={{ overflow: 'auto', border: '1px solid var(--border)', borderRadius: 'var(--r-md)' }}
        >
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 'var(--text-md)' }}>
                <thead>
                    <tr style={{ background: 'var(--glass)' }}>
                        {columns.map((c) => (
                            <th
                                scope="col"
                                key={c.key}
                                style={{
                                    padding: '8px 10px',
                                    textAlign: c.numeric ? 'right' : 'left',
                                    color: 'var(--text-3)',
                                    fontWeight: 700,
                                    borderBottom: '1px solid var(--border)',
                                    whiteSpace: 'nowrap',
                                }}
                            >
                                {c.label}
                            </th>
                        ))}
                    </tr>
                </thead>
                <tbody>
                    {rows.map((r, i) => (
                        <tr key={i} style={{ borderBottom: '1px solid var(--border)' }}>
                            {columns.map((c) => (
                                <td
                                    key={c.key}
                                    className={c.numeric ? 'tally-numeric-cell' : undefined}
                                    style={{
                                        padding: '7px 10px',
                                        color: 'var(--text-1)',
                                        whiteSpace: 'nowrap',
                                    }}
                                >
                                    {c.render ? c.render(r) : fmt(r[c.key])}
                                </td>
                            ))}
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    )
}

// ────────────────────────────────────────────────────────────────────────────
// Page
// ────────────────────────────────────────────────────────────────────────────

export default function TallyMasters() {
    const { tab } = useParams()
    const navigate = useNavigate()
    const tally = useTally()
    const { activeCompany, setActiveCompany, bridgeHealth, companiesCache, refreshCompaniesCache } = tally

    const activeTab = TABS.some((t) => t.id === tab) ? tab : 'company'
    const setTab = (id) => navigate(`/tally/${id}`)

    // Ensure a sensible default tab on first load.
    useEffect(() => {
        if (!tab) navigate('/tally/company', { replace: true })
    }, [tab, navigate])

    return (
        <div className="tally-workspace">
            <PageHeader
                eyebrow="CONNECTED WORKSPACE"
                title="Companies & masters"
                description="Manage your Tally companies, ledgers and bank voucher types."
            >
                <Link className="btn btn-primary" to="/tally/manage">
                    Create or edit a master
                </Link>
            </PageHeader>
            <div className="tally-context-panel">
                <label htmlFor="master-company">
                    Tally company
                    <select
                        id="master-company"
                        className="form-control"
                        value={activeCompany}
                        onChange={(e) => setActiveCompany(e.target.value)}
                    >
                        <option value="">Choose a company</option>
                        {companiesCache.map((c) => (
                            <option key={c.name} value={c.name}>
                                {c.name}
                            </option>
                        ))}
                        {activeCompany && !companiesCache.some((c) => c.name === activeCompany) && (
                            <option value={activeCompany}>{activeCompany}</option>
                        )}
                    </select>
                </label>
                <div>
                    <span className={`connection-state${bridgeHealth.ok ? ' is-connected' : ''}`}>
                        <span />
                        {bridgeHealth.ok ? 'Bridge connected' : 'Bridge offline'}
                    </span>
                    <p className="workspace-help">
                        {bridgeHealth.ok
                            ? 'Choose a company before refreshing or editing its records.'
                            : 'Saved records are available. Connect the bridge to refresh data from Tally.'}
                    </p>
                </div>
                <Link className="btn btn-ghost" to="/settings?tab=bridge">
                    Connection settings
                </Link>
            </div>

            <TabBar active={activeTab} onPick={setTab} />

            {activeTab === 'company' && <CompanyTab />}
            {activeTab === 'ledgers' && (
                <LedgersTab key={activeCompany} onCacheChanged={refreshCompaniesCache} />
            )}
            {activeTab === 'voucher-types' && (
                <SimpleMasterTab
                    key={`${activeCompany}:voucher_type`}
                    masterType="voucher_type"
                    fetchApi={fetchTallyVoucherTypesViaBridge}
                    listApi={tallyMastersApi.listVoucherTypes}
                    columns={voucherTypeColumns}
                />
            )}
        </div>
    )
}

// ────────────────────────────────────────────────────────────────────────────
// Company tab — single-row summary card
// ────────────────────────────────────────────────────────────────────────────

function CompanyTab() {
    const { activeCompany, bridgeHealth, refreshCompaniesCache } = useTally()
    const toast = useToast()
    const [companies, setCompanies] = useState([])
    const [pulling, setPulling] = useState(false)
    const [loading, setLoading] = useState(true)
    const [error, setError] = useState('')
    const requestId = useRef(0)

    const load = useCallback(async () => {
        const request = ++requestId.current
        setError('')
        setLoading(true)
        try {
            const { data } = await tallyMastersApi.listCompanies()
            if (request === requestId.current) setCompanies(normalizeMasterRows(data?.items))
        } catch (e) {
            if (request === requestId.current)
                setError(e.message || 'Could not load saved records. Try again.')
        } finally {
            if (request === requestId.current) setLoading(false)
        }
    }, [])

    useEffect(() => {
        load()
        return () => {
            requestId.current += 1
        }
    }, [load])

    async function pull() {
        if (!bridgeHealth.ok) {
            toast?.('Bridge is offline. Start the GodValley Tally Bridge app first.', 'error')
            return
        }
        if (pulling) return
        setPulling(true)
        setError('')
        try {
            const res = await fetchTallyCompaniesViaBridge()
            if (!res.ok) {
                toast?.(res.message || 'Could not fetch companies.', 'error')
                return
            }
            await tallyMastersApi.pushSync('company', '', res.items, true)
            toast?.(`${res.items.length} Tally ${res.items.length === 1 ? 'company' : 'companies'} saved.`, 'success')
            await refreshCompaniesCache()
            await load()
        } catch (e) {
            setError(e.message || 'Could not refresh records from Tally. Try again.')
        } finally {
            setPulling(false)
        }
    }

    const active = companies.find((c) => (c.name || '').toLowerCase() === (activeCompany || '').toLowerCase())
    const md = active?.metadata || {}

    return (
        <>
            <Toolbar activeCompany={activeCompany} onPull={pull} pulling={pulling} showCompanyBadge={false} />
            {error && (
                <Notice tone="error">
                    {error}
                    <button className="text-link" onClick={load} disabled={loading || pulling}>
                        Retry saved records
                    </button>
                </Notice>
            )}
            {loading ? (
                <div className="card">
                    <EmptyState loading title="Loading company details" />
                </div>
            ) : !active ? (
                <div className="card">
                    <EmptyState
                        title={
                            activeCompany
                                ? 'Company details are not available yet'
                                : companies.length
                                  ? 'Choose a company to get started'
                                  : 'Bring your Tally companies together'
                        }
                        description={
                            activeCompany
                                ? 'Connect the bridge and pull the selected company’s details from Tally.'
                                : companies.length
                                  ? 'Select a company above to view its profile, ledgers and bank voucher types.'
                                  : 'Connect the bridge, then pull your companies from Tally to build your workspace.'
                        }
                    />
                </div>
            ) : (
                <div
                    style={{
                        padding: 20,
                        borderRadius: 'var(--r-md)',
                        border: '1px solid var(--border)',
                        background: 'var(--glass)',
                        display: 'grid',
                        gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
                        gap: 16,
                    }}
                >
                    <Detail label="Company" value={active.name} big />
                    <Detail label="Formal name" value={md.formal_name} />
                    <Detail label="GSTIN" value={md.gstin} />
                    <Detail label="State" value={md.state || md.state_name} />
                    <Detail label="Books from" value={fmtDate(md.books_from || md.starting_from)} />
                    <Detail label="Address" value={md.address} />
                    <Detail label="Pincode" value={md.pincode} />
                    <Detail label="Email" value={md.email} />
                    <Detail label="Phone" value={md.phone} />
                    <Detail label="Website" value={md.website} />
                    <Detail label="Fax" value={md.fax} />
                    <Detail
                        label="Base Currency"
                        value={
                            md.base_currency_symbol
                                ? `${md.base_currency || ''} (${md.base_currency_symbol})`
                                : md.base_currency
                        }
                    />
                    <Detail label="Income Tax No" value={md.income_tax_number} />
                    <Detail label="PAN" value={md.pan} />
                    <Detail label="Country" value={md.country} />
                </div>
            )}
            <div style={{ marginTop: 10, fontSize: 'var(--text-sm)', color: 'var(--text-3)' }}>
                {companies.length} {companies.length === 1 ? 'company' : 'companies'} saved in your workspace.
            </div>
        </>
    )
}

function Detail({ label, value, big }) {
    return (
        <div>
            <div
                style={{
                    fontSize: 'var(--text-xs)',
                    color: 'var(--text-3)',
                    fontWeight: 700,
                    letterSpacing: 0.5,
                    marginBottom: 4,
                    textTransform: 'uppercase',
                }}
            >
                {label}
            </div>
            <div
                style={{
                    fontSize: big ? 'var(--text-base)' : 'var(--text-md)',
                    fontWeight: big ? 800 : 500,
                    color: 'var(--text-1)',
                }}
            >
                {fmt(value)}
            </div>
        </div>
    )
}

// ────────────────────────────────────────────────────────────────────────────
// Ledgers tab — rich table + Create-in-Tally form
// ────────────────────────────────────────────────────────────────────────────

function LedgersTab({ onCacheChanged }) {
    const { activeCompany, bridgeHealth } = useTally()
    const toast = useToast()
    const [rows, setRows] = useState([])
    const [q, setQ] = useState('')
    const [pulling, setPulling] = useState(false)
    const [loading, setLoading] = useState(true)
    const [error, setError] = useState('')
    const requestId = useRef(0)

    const load = useCallback(async () => {
        const request = ++requestId.current
        setError('')
        if (!activeCompany) {
            setRows([])
            setLoading(false)
            return
        }
        setLoading(true)
        try {
            const { data } = await tallyMastersApi.listLedgers(activeCompany)
            if (request === requestId.current) setRows(normalizeMasterRows(data?.items))
        } catch (e) {
            if (request === requestId.current)
                setError(e.message || 'Could not load saved records. Try again.')
        } finally {
            if (request === requestId.current) setLoading(false)
        }
    }, [activeCompany])

    useEffect(() => {
        load()
        return () => {
            requestId.current += 1
        }
    }, [load])

    async function pull() {
        if (!bridgeHealth.ok) {
            toast?.('Bridge is offline.', 'error')
            return
        }
        if (!activeCompany) {
            toast?.('Pick an active Tally company first.', 'warning')
            return
        }
        if (pulling) return
        setPulling(true)
        setError('')
        try {
            const res = await fetchTallyLedgersViaBridge(activeCompany)
            if (!res.ok) {
                toast?.(res.message || 'Fetch failed.', 'error')
                return
            }
            await tallyMastersApi.pushSync('ledger', activeCompany, res.items, true)
            toast?.(`${res.items.length} ledger${res.items.length === 1 ? '' : 's'} saved.`, 'success')
            await onCacheChanged?.()
            await load()
        } catch (e) {
            setError(e.message || 'Could not refresh records from Tally. Try again.')
        } finally {
            setPulling(false)
        }
    }

    async function reset() {
        if (pulling || !activeCompany) return
        if (!confirm('Clear cached ledgers for this company? A fresh pull will rebuild them.')) return
        setPulling(true)
        setError('')
        try {
            await tallyMastersApi.reset({ masterType: 'ledger', tallyCompany: activeCompany })
            toast?.('Cleared ledger cache.', 'info')
            await load()
        } catch (e) {
            setError(e.message || 'Could not clear the ledger cache.')
        } finally {
            setPulling(false)
        }
    }

    const filtered = useMemo(() => {
        const needle = q.trim().toLowerCase()
        if (!needle) return rows
        return rows.filter((r) => {
            const md = r.metadata || {}
            return (
                (r.name || '').toLowerCase().includes(needle) ||
                (r.parent || '').toLowerCase().includes(needle) ||
                (md.gstin || '').toLowerCase().includes(needle) ||
                (md.state || '').toLowerCase().includes(needle)
            )
        })
    }, [rows, q])

    return (
        <>
            <Toolbar
                activeCompany={activeCompany}
                onPull={pull}
                onReset={reset}
                pulling={pulling}
                extras={
                    <>
                        <SearchBox value={q} onChange={setQ} placeholder="Filter by name / GSTIN / state" />
                        <Link to="/tally/manage" className="btn btn-ghost">
                            <Plus size={13} /> Create ledger
                        </Link>
                    </>
                }
            />

            {error && (
                <Notice tone="error">
                    {error}
                    <button className="text-link" onClick={load} disabled={loading || pulling}>
                        Retry saved records
                    </button>
                </Notice>
            )}
            {loading ? (
                <div style={{ color: 'var(--text-3)' }}>Loading…</div>
            ) : (
                <DataTable columns={ledgerColumns} rows={filtered} />
            )}
            <div style={{ marginTop: 10, fontSize: 'var(--text-sm)', color: 'var(--text-3)' }}>
                {filtered.length} of {rows.length} ledger{rows.length === 1 ? '' : 's'}
                {activeCompany ? '' : ' · (no company selected)'}
            </div>
        </>
    )
}

const ledgerColumns = [
    { key: 'name', label: 'Name' },
    { key: 'parent', label: 'Group' },
    { key: 'gstin', label: 'GSTIN', render: (r) => fmt(r.metadata?.gstin) },
    { key: 'state', label: 'State', render: (r) => fmt(r.metadata?.state) },
    { key: 'email', label: 'Email', render: (r) => fmt(r.metadata?.email) },
    { key: 'phone', label: 'Phone', render: (r) => fmt(r.metadata?.phone) },
    {
        key: 'ob',
        label: 'Opening balance',
        numeric: true,
        render: (r) => fmt(r.metadata?.opening_balance_raw || r.metadata?.opening_balance),
    },
    {
        key: 'cb',
        label: 'Closing balance',
        numeric: true,
        render: (r) => fmt(r.metadata?.closing_balance_raw || r.metadata?.closing_balance),
    },
]

// ────────────────────────────────────────────────────────────────────────────
// Simple master tab (stock items / groups / units / godowns / voucher types / costs)
// ────────────────────────────────────────────────────────────────────────────

function SimpleMasterTab({ masterType, fetchApi, listApi, columns }) {
    const { activeCompany, bridgeHealth } = useTally()
    const toast = useToast()
    const [rows, setRows] = useState([])
    const [q, setQ] = useState('')
    const [pulling, setPulling] = useState(false)
    const [loading, setLoading] = useState(true)
    const [error, setError] = useState('')
    const requestId = useRef(0)

    const load = useCallback(async () => {
        const request = ++requestId.current
        setError('')
        if (!activeCompany) {
            setRows([])
            setLoading(false)
            return
        }
        setLoading(true)
        try {
            const { data } = await listApi(activeCompany)
            if (request === requestId.current) setRows(normalizeMasterRows(data?.items))
        } catch (e) {
            if (request === requestId.current)
                setError(e.message || 'Could not load saved records. Try again.')
        } finally {
            if (request === requestId.current) setLoading(false)
        }
    }, [activeCompany, listApi])

    useEffect(() => {
        load()
        return () => {
            requestId.current += 1
        }
    }, [load])

    async function pull() {
        if (!bridgeHealth.ok) {
            toast?.('Bridge is offline.', 'error')
            return
        }
        if (!activeCompany) {
            toast?.('Pick an active Tally company first.', 'warning')
            return
        }
        if (pulling) return
        setPulling(true)
        setError('')
        try {
            const res = await fetchApi(activeCompany)
            if (!res.ok) {
                toast?.(res.message || 'Fetch failed.', 'error')
                return
            }
            await tallyMastersApi.pushSync(masterType, activeCompany, res.items, true)
            toast?.(`${res.items.length} record${res.items.length === 1 ? '' : 's'} saved.`, 'success')
            await load()
        } catch (e) {
            setError(e.message || 'Could not refresh records from Tally. Try again.')
        } finally {
            setPulling(false)
        }
    }

    async function reset() {
        if (pulling || !activeCompany) return
        if (!confirm('Clear cached entries for this company?')) return
        setPulling(true)
        setError('')
        try {
            await tallyMastersApi.reset({ masterType, tallyCompany: activeCompany })
            toast?.('Cleared cache.', 'info')
            await load()
        } catch (e) {
            setError(e.message || 'Could not clear the saved records.')
        } finally {
            setPulling(false)
        }
    }

    const filtered = useMemo(() => {
        const needle = q.trim().toLowerCase()
        if (!needle) return rows
        return rows.filter(
            (r) =>
                (r.name || '').toLowerCase().includes(needle) ||
                (r.parent || '').toLowerCase().includes(needle),
        )
    }, [rows, q])

    return (
        <>
            <Toolbar
                activeCompany={activeCompany}
                onPull={pull}
                onReset={reset}
                pulling={pulling}
                extras={<SearchBox value={q} onChange={setQ} />}
            />
            {error && (
                <Notice tone="error">
                    {error}
                    <button className="text-link" onClick={load} disabled={loading || pulling}>
                        Retry saved records
                    </button>
                </Notice>
            )}
            {loading ? (
                <div style={{ color: 'var(--text-3)' }}>Loading…</div>
            ) : (
                <DataTable columns={columns} rows={filtered} />
            )}
            <div style={{ marginTop: 10, fontSize: 'var(--text-sm)', color: 'var(--text-3)' }}>
                {filtered.length} of {rows.length} cached
            </div>
        </>
    )
}





const voucherTypeColumns = [
    { key: 'name', label: 'Name' },
    { key: 'parent', label: 'Parent' },
    { key: 'pos', label: 'Deemed Positive', render: (r) => fmt(r.metadata?.is_deemed_positive) },
    { key: 'stock', label: 'Affects Stock', render: (r) => fmt(r.metadata?.affects_stock) },
    { key: 'num', label: 'Numbering', render: (r) => fmt(r.metadata?.numbering_method) },
    { key: 'active', label: 'Active', render: (r) => fmt(r.metadata?.is_active) },
]

// ────────────────────────────────────────────────────────────────────────────
// Vouchers (day-book pull-in) tab
// ────────────────────────────────────────────────────────────────────────────

TabBar.propTypes = { active: PropTypes.string, onPick: PropTypes.func.isRequired }
Toolbar.propTypes = {
    activeCompany: PropTypes.string,
    onPull: PropTypes.func.isRequired,
    onReset: PropTypes.func,
    pulling: PropTypes.bool,
    extras: PropTypes.node,
    showCompanyBadge: PropTypes.bool,
}
SearchBox.propTypes = {
    value: PropTypes.string,
    onChange: PropTypes.func.isRequired,
    placeholder: PropTypes.string,
}
DataTable.propTypes = {
    columns: PropTypes.arrayOf(
        PropTypes.shape({ key: PropTypes.string, label: PropTypes.string, render: PropTypes.func }),
    ).isRequired,
    rows: PropTypes.arrayOf(PropTypes.object).isRequired,
    empty: PropTypes.string,
}
Detail.propTypes = {
    label: PropTypes.string,
    value: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
    big: PropTypes.bool,
}
LedgersTab.propTypes = { onCacheChanged: PropTypes.func }
SimpleMasterTab.propTypes = {
    masterType: PropTypes.string.isRequired,
    fetchApi: PropTypes.func.isRequired,
    listApi: PropTypes.func.isRequired,
    columns: PropTypes.arrayOf(PropTypes.object).isRequired,
}
