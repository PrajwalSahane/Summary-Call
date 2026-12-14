import BridgeEnrollment from './components/BridgeEnrollment'
import { useToast, useTally } from './contexts'
import PropTypes from 'prop-types'
import { useState, useEffect, useCallback, useMemo, useId } from 'react'
import { RefreshCw, X, ChevronDown, ChevronRight } from 'lucide-react'
import { tallyMastersApi } from './api'
import {
    getTallyBridgeConfig,
    setTallyBridgeConfig,
    getTallyLedgerDefaults,
    setTallyLedgerDefaults,
    getTallyImportXmlOptions,
    setTallyImportXmlOptions,
    fetchBridgeHealth,
    tallyPingViaBridge,
    fetchTallyCompaniesViaBridge,
    fetchTallyLedgersViaBridge,
    fetchTallyGroupsViaBridge,
    fetchTallyVoucherTypesViaBridge,
    DEFAULT_TALLY_COMPANY,
} from './tallyBridge'

function formatRelativeTime(ms) {
    if (!ms || !Number.isFinite(ms)) return ''
    const diff = Math.max(0, Date.now() - ms)
    const sec = Math.round(diff / 1000)
    if (sec < 45) return 'just now'
    const min = Math.round(sec / 60)
    if (min < 60) return `${min} min ago`
    const hr = Math.round(min / 60)
    if (hr < 24) return `${hr} h ago`
    const day = Math.round(hr / 24)
    return `${day} d ago`
}

function FieldLabel({ children, htmlFor }) {
    return (
        <label htmlFor={htmlFor} style={{ display: 'block', fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--text-3)', textTransform: 'uppercase', letterSpacing: '0.05em', marginBottom: 4 }}>
            {children}
        </label>
    )
}

/**
 * Local Tally bridge configuration + master sync (browser → bridge → Tally).
 * @param {{ mode?: 'page'|'modal', onClose?: () => void, onMastersUpdated?: () => void }} props
 */
export default function TallyBridgeSettingsPanel({
    mode = 'page',
    onClose,
    onMastersUpdated,
}) {
    const fieldId = useId()
    const toast = useToast()
    const { activeCompany: activeTallyCompany } = useTally()
    const [bridgeForm, setBridgeForm] = useState(() => ({
        ...getTallyBridgeConfig(),
        ...getTallyLedgerDefaults(),
        ...getTallyImportXmlOptions(),
    }))
    const [bridgeTesting, setBridgeTesting] = useState(false)
    const [advancedOpen, setAdvancedOpen] = useState(false)
    const [tallyMasters, setTallyMasters] = useState({
        companies: [],
        ledgers: [],
        groups: [],
        voucherTypes: [],
        status: { by_type: {}, by_company: [] },
    })
    const [tallySyncing, setTallySyncing] = useState(false)

    const reloadTallyMastersCache = useCallback(async () => {
        try {
            const company = (activeTallyCompany || getTallyBridgeConfig().tallyCompany || '').trim()
            const [comp, ledg, grp, vch, st] = await Promise.all([
                tallyMastersApi.listCompanies(),
                tallyMastersApi.listLedgers(company),
                tallyMastersApi.listGroups(company),
                tallyMastersApi.listVoucherTypes(company),
                tallyMastersApi.status(),
            ])
            setTallyMasters({
                companies: comp.data?.items || [],
                ledgers: ledg.data?.items || [],
                groups: grp.data?.items || [],
                voucherTypes: vch.data?.items || [],
                status: st.data || { by_type: {}, by_company: [] },
            })
        } catch (e) {
            console.warn('[Tally masters cache] failed to load:', e?.message)
        }
    }, [activeTallyCompany])

    const syncTallyMasters = useCallback(async () => {
        if (tallySyncing) return
        setTallySyncing(true)
        try {
            const cfg = getTallyBridgeConfig()
            const compRes = await fetchTallyCompaniesViaBridge(cfg)
            if (!compRes.ok) {
                toast(`Sync failed at Companies: ${compRes.message}`, 'error')
                return
            }
            await tallyMastersApi.pushSync('company', '', compRes.items, true)

            const company = (activeTallyCompany || cfg.tallyCompany || '').trim()
            const targetCompany = company || compRes.items[0]?.name || ''
            if (!targetCompany) {
                toast(
                    `Companies synced (${compRes.items.length}). No company selected — open one in Tally or set "Tally company name" to sync ledgers.`,
                    'success',
                )
                return
            }

            const [ledRes, grpRes, vchRes] = await Promise.all([
                fetchTallyLedgersViaBridge(targetCompany, cfg),
                fetchTallyGroupsViaBridge(targetCompany, cfg),
                fetchTallyVoucherTypesViaBridge(targetCompany, cfg),
            ])
            const failures = []
            if (ledRes.ok) {
                await tallyMastersApi.pushSync('ledger', targetCompany, ledRes.items, true)
            } else failures.push(`Ledgers: ${ledRes.message}`)
            if (grpRes.ok) {
                await tallyMastersApi.pushSync('group', targetCompany, grpRes.items, true)
            } else failures.push(`Groups: ${grpRes.message}`)
            if (vchRes.ok) {
                await tallyMastersApi.pushSync('voucher_type', targetCompany, vchRes.items, true)
            } else failures.push(`Voucher Types: ${vchRes.message}`)

            await reloadTallyMastersCache()
            onMastersUpdated?.()
            const summary = `Synced from Tally (${targetCompany}) — ${compRes.items.length} companies, ${ledRes.items?.length || 0} ledgers, ${grpRes.items?.length || 0} groups, ${vchRes.items?.length || 0} voucher types.`
            if (failures.length) {
                toast(`${summary} Some fetches failed: ${failures.join(' | ')}`, 'warning')
            } else {
                toast(summary, 'success')
            }
        } catch (e) {
            toast(`Sync failed: ${e?.message || 'unknown error'}`, 'error')
        } finally {
            setTallySyncing(false)
        }
    }, [activeTallyCompany, onMastersUpdated, reloadTallyMastersCache, tallySyncing, toast])

    useEffect(() => {
        reloadTallyMastersCache()
    }, [reloadTallyMastersCache])

    const tallyPicklists = useMemo(() => {
        const lastTimes = Object.values(tallyMasters.status?.by_type || {})
            .map(x => x?.last_synced).filter(Boolean)
            .map(s => new Date(s).getTime()).filter(n => Number.isFinite(n))
        const lastSyncMs = lastTimes.length ? Math.max(...lastTimes) : 0
        return {
            companyNames: (tallyMasters.companies || []).map(c => c.name).filter(Boolean),
            lastSyncMs,
        }
    }, [tallyMasters])

    function persistAll() {
        setTallyBridgeConfig(bridgeForm)
        setTallyImportXmlOptions({ includeSvRange: !!bridgeForm.includeSvRange })
        setTallyLedgerDefaults({
            partyLedger: bridgeForm.partyLedger,
            bankLedger: bridgeForm.bankLedger,
            partyParent: bridgeForm.partyParent,
            bankParent: bridgeForm.bankParent,
            autoCreate: bridgeForm.autoCreate,
        })
    }

    async function testTallyBridge() {
        setBridgeTesting(true)
        try {
            persistAll()
            const cfg = getTallyBridgeConfig()
            const h = await fetchBridgeHealth(cfg)
            if (!h.ok) {
                toast(`Bridge health failed (${h.status})`, 'error')
                return
            }
            const p = await tallyPingViaBridge(cfg)
            if (!p.ok) {
                toast(p.data?.detail || 'Tally ping failed — is Tally running with HTTP on?', 'error', 8000)
                return
            }
            toast('Bridge OK · Tally responded to ping', 'success')
        } catch (e) {
            toast(e.message || 'Bridge test failed', 'error')
        } finally {
            setBridgeTesting(false)
        }
    }

    const syncStatus = tallyPicklists.lastSyncMs > 0
        ? `${tallyMasters.ledgers.length} ledgers · ${tallyPicklists.companyNames.length} companies · synced ${formatRelativeTime(tallyPicklists.lastSyncMs)}`
        : 'No saved company or account lists yet'

    const inner = (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>

            <BridgeEnrollment />
            {/* Header */}
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <div style={{ fontWeight: 700, fontSize: 'var(--text-base)', color: 'var(--text-1)' }}>
                    Connection settings
                </div>
                {mode === 'modal' && (
                    <button type="button" className="btn-icon-only" onClick={() => onClose?.()} aria-label="Close">
                        <X size={16} />
                    </button>
                )}
            </div>

            {/* Connection — 2-column grid for URLs */}
            <div className="bridge-settings-fields">
                <div>
                    <FieldLabel htmlFor={`${fieldId}-bridgeBase`}>Bridge address</FieldLabel>
                    <input
                        className="form-control"
                        style={{ fontSize: 'var(--text-base)' }}
                        id={`${fieldId}-bridgeBase`}
                        value={bridgeForm.bridgeBase}
                        onChange={e => setBridgeForm(f => ({ ...f, bridgeBase: e.target.value }))}
                    />
                </div>
                <div>
                    <FieldLabel htmlFor={`${fieldId}-tallyUrl`}>Tally address</FieldLabel>
                    <input
                        className="form-control"
                        style={{ fontSize: 'var(--text-base)' }}
                        id={`${fieldId}-tallyUrl`}
                        value={bridgeForm.tallyUrl}
                        onChange={e => setBridgeForm(f => ({ ...f, tallyUrl: e.target.value }))}
                    />
                </div>
            </div>

            {/* Company */}
            <div>
                <FieldLabel htmlFor={`${fieldId}-tallyCompany`}>Company in Tally</FieldLabel>
                {tallyPicklists.companyNames.length > 0 ? (
                    <select
                        className="form-control"
                        style={{ fontSize: 'var(--text-base)' }}
                        id={`${fieldId}-tallyCompany`}
                        value={bridgeForm.tallyCompany ?? ''}
                        onChange={e => setBridgeForm(f => ({ ...f, tallyCompany: e.target.value }))}
                    >
                        <option value="">(use whichever company is open in Tally)</option>
                        {tallyPicklists.companyNames.map(n => (
                            <option key={n} value={n}>{n}</option>
                        ))}
                    </select>
                ) : (
                    <input
                        className="form-control"
                        style={{ fontSize: 'var(--text-base)' }}
                        id={`${fieldId}-tallyCompany`}
                        value={bridgeForm.tallyCompany ?? ''}
                        onChange={e => setBridgeForm(f => ({ ...f, tallyCompany: e.target.value }))}
                        placeholder={`Gateway name (default ${DEFAULT_TALLY_COMPANY})`}
                    />
                )}
            </div>

            {/* Sync strip */}
            <div style={{
                display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8,
                background: 'var(--bg-1)', border: '1px solid var(--border)',
                borderRadius: 8, padding: '8px 10px',
            }}>
                <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={tallySyncing}
                    onClick={() => {
                        setTallyBridgeConfig(bridgeForm)
                        syncTallyMasters()
                    }}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 'var(--text-sm)', maxWidth: '100%', height: 'auto', minHeight: 40, whiteSpace: 'normal' }}
                    title="Pulls Companies, Ledgers, Groups and Voucher Types from your local Tally"
                >
                    {tallySyncing
                        ? <span className="spinner" style={{ borderTopColor: 'currentColor', width: 11, height: 11 }} />
                        : <RefreshCw size={12} />}
                    {tallySyncing ? 'Syncing…' : 'Get companies and accounts'}
                </button>
                <span style={{ fontSize: 'var(--text-xs)', color: 'var(--text-3)', lineHeight: 1.4 }}>{syncStatus}</span>
            </div>

            {/* Advanced toggle */}
            <button
                type="button"
                aria-expanded={advancedOpen}
                onClick={() => setAdvancedOpen(v => !v)}
                style={{
                    all: 'unset',
                    display: 'inline-flex', alignItems: 'center', gap: 5,
                    fontSize: 'var(--text-sm)', color: 'var(--text-3)', cursor: 'pointer',
                    userSelect: 'none',
                }}
            >
                {advancedOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                Advanced
            </button>

            {advancedOpen && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8, paddingLeft: 4, borderLeft: '2px solid var(--border)' }}>
                    {/* Default ledgers — 2-column */}
                    <div className="bridge-settings-fields">
                        <div>
                            <FieldLabel htmlFor={`${fieldId}-partyLedger`}>Default supplier / customer account</FieldLabel>
                            <input
                                className="form-control"
                                style={{ fontSize: 'var(--text-base)' }}
                                id={`${fieldId}-partyLedger`}
                        value={bridgeForm.partyLedger}
                                onChange={e => setBridgeForm(f => ({ ...f, partyLedger: e.target.value }))}
                                placeholder="When row has no ledger"
                            />
                        </div>
                        <div>
                            <FieldLabel htmlFor={`${fieldId}-bankLedger`}>Default bank account</FieldLabel>
                            <input
                                className="form-control"
                                style={{ fontSize: 'var(--text-base)' }}
                                id={`${fieldId}-bankLedger`}
                        value={bridgeForm.bankLedger}
                                onChange={e => setBridgeForm(f => ({ ...f, bankLedger: e.target.value }))}
                                placeholder="Second line of voucher"
                            />
                        </div>
                    </div>

                    {/* Auto-create + parent groups */}
                    <label style={{ fontSize: 'var(--text-md)', color: 'var(--text-2)', fontWeight: 600, display: 'flex', alignItems: 'center', gap: 8 }}>
                        <input
                            type="checkbox"
                            checked={!!bridgeForm.autoCreate}
                            onChange={e => setBridgeForm(f => ({ ...f, autoCreate: e.target.checked }))}
                        />
                        Create missing accounts in Tally automatically
                    </label>
                    {bridgeForm.autoCreate && (
                        <div className="bridge-settings-fields">
                            <div>
                                <FieldLabel htmlFor={`${fieldId}-partyParent`}>Supplier / customer account group</FieldLabel>
                                <input
                                    className="form-control"
                                    style={{ fontSize: 'var(--text-base)' }}
                                    id={`${fieldId}-partyParent`}
                        value={bridgeForm.partyParent || ''}
                                    onChange={e => setBridgeForm(f => ({ ...f, partyParent: e.target.value }))}
                                    placeholder="Sundry Creditors"
                                />
                            </div>
                            <div>
                                <FieldLabel htmlFor={`${fieldId}-bankParent`}>Bank account group</FieldLabel>
                                <input
                                    className="form-control"
                                    style={{ fontSize: 'var(--text-base)' }}
                                    id={`${fieldId}-bankParent`}
                        value={bridgeForm.bankParent || ''}
                                    onChange={e => setBridgeForm(f => ({ ...f, bankParent: e.target.value }))}
                                    placeholder="Bank Accounts"
                                />
                            </div>
                        </div>
                    )}

                    {/* XML option */}
                    <label style={{ fontSize: 'var(--text-md)', color: 'var(--text-2)', fontWeight: 600, display: 'flex', alignItems: 'center', gap: 8 }}>
                        <input
                            type="checkbox"
                            checked={!!bridgeForm.includeSvRange}
                            onChange={e => setBridgeForm(f => ({ ...f, includeSvRange: e.target.checked }))}
                        />
                        Include the date range when sending entries
                    </label>

                    {/* Token */}
                    <div>
                        <FieldLabel htmlFor={`${fieldId}-token`}>Connection access key (optional)</FieldLabel>
                        <input
                            className="form-control"
                            type="password"
                            style={{ fontSize: 'var(--text-base)' }}
                            id={`${fieldId}-token`}
                        value={bridgeForm.token}
                            onChange={e => setBridgeForm(f => ({ ...f, token: e.target.value }))}
                            placeholder="Matches TALLY_BRIDGE_TOKEN if set on the bridge"
                        />
                    </div>
                </div>
            )}

            {/* Actions */}
            <div className="bridge-settings-actions">
                <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    disabled={bridgeTesting}
                    onClick={testTallyBridge}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}
                >
                    {bridgeTesting && <span className="spinner" style={{ borderTopColor: '#fff', width: 12, height: 12 }} />}
                    Test connection
                </button>
                <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    onClick={() => {
                        persistAll()
                        toast('Bridge settings saved', 'success')
                        if (mode === 'modal') onClose?.()
                    }}
                >
                    {mode === 'modal' ? 'Save & close' : 'Save settings'}
                </button>
            </div>
        </div>
    )

    if (mode === 'page') {
        return (
            <div className="card card-pad" style={{ marginBottom: 24 }}>
                {inner}
            </div>
        )
    }

    return <div>{inner}</div>
}


FieldLabel.propTypes = { children: PropTypes.node, htmlFor: PropTypes.string.isRequired }
TallyBridgeSettingsPanel.propTypes = { mode: PropTypes.oneOf(['page', 'modal']), onClose: PropTypes.func, onMastersUpdated: PropTypes.func }
