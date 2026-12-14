import PropTypes from 'prop-types'
/**
 * TallyContext — global state for:
 *   • bridgeHealth     : bridge /health + Tally ping; 5s polling **only while disconnected**
 *   • tallyPing        : last bridge → Tally ping result (companies seen, ms elapsed)
 *   • activeCompany    : the chosen Tally company name that drives every page
 *   • autoSyncMinutes  : 0 | 5 | 15 | 60 — cadence for the background master-refresh ticker
 *
 * Persistence:
 *   • activeCompany + autoSyncMinutes: localStorage + PATCH /api/user/tally-prefs
 *   • bridgeHealth / tallyPing: in-memory only (always reflects "now")
 *
 * Design:
 *   Browser → bridge → Tally. The server cannot reach Tally, so all live probes
 *   and master pulls happen here. We record telemetry via /api/tally/connect/report
 *   so /api/tally/status stays truthful.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { tallyApi, tallyMastersApi, userPrefsApi } from './api'
import {
    fetchBridgeHealth,
    tallyPingViaBridge,
    getTallyBridgeConfig,
    fetchTallyCompaniesViaBridge,
    fetchTallyLedgersViaBridge,
    fetchTallyGroupsViaBridge,
    fetchTallyVoucherTypesViaBridge,
} from './tallyBridge'

const LS_ACTIVE_COMPANY = 'pvs_active_tally_company'
const LS_AUTO_SYNC = 'pvs_tally_auto_sync_minutes'
/** How often to re-probe bridge + Tally while something is wrong (stops when both are OK). */
const OFFLINE_POLL_MS = 5_000

import { TallyContext } from './contexts'

function scopedKey(key) {
    try { const user = JSON.parse(localStorage.getItem('pvs_user') || '{}'); return `${key}:${user.firm_id}:${user.id}` } catch { return `${key}:anonymous` }
}

function safeLSGet(key, fallback = null) {
    try { return localStorage.getItem(scopedKey(key)) ?? fallback } catch { return fallback }
}
function safeLSSet(key, value) {
    try { localStorage.setItem(scopedKey(key), value == null ? '' : String(value)) } catch { /* ignore */ }
}

export function TallyProvider({ children }) {
    // hydrate from localStorage synchronously so first render already has the right company
    const [activeCompany, setActiveCompanyState] = useState(() => safeLSGet(LS_ACTIVE_COMPANY, '') || '')
    const [autoSyncMinutes, setAutoSyncMinutesState] = useState(() => {
        const n = parseInt(safeLSGet(LS_AUTO_SYNC, '0') || '0', 10)
        return Number.isFinite(n) ? n : 0
    })
    const [bridgeHealth, setBridgeHealth] = useState({ ok: false, loading: true, data: null, lastCheckedAt: null })
    const [tallyPing, setTallyPing] = useState({ ok: false, companies: [], elapsedMs: null, lastCheckedAt: null })
    const [companiesCache, setCompaniesCache] = useState([])
    const [lastAutoSyncAt, setLastAutoSyncAt] = useState(null)
    const [lastAutoSyncError, setLastAutoSyncError] = useState(null)

    // One-shot hydration from backend so activeCompany/autoSync survives new browsers
    useEffect(() => {
        if (!localStorage.getItem('pvs_token')) return
        let cancelled = false
        userPrefsApi.get()
            .then(({ data }) => {
                if (cancelled || !data) return
                if (data.active_tally_company && !activeCompany) {
                    setActiveCompanyState(data.active_tally_company)
                    safeLSSet(LS_ACTIVE_COMPANY, data.active_tally_company)
                }
                const mins = parseInt(data.tally_auto_sync_minutes ?? 0, 10)
                if (Number.isFinite(mins) && mins !== autoSyncMinutes) {
                    setAutoSyncMinutesState(mins)
                    safeLSSet(LS_AUTO_SYNC, mins)
                }
            })
            .catch(() => { /* unauth / offline → keep local */ })
        return () => { cancelled = true }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [])

    // Cache of companies currently visible in the header dropdown (from the firm-wide cache table).
    const refreshCompaniesCache = useCallback(async () => {
        if (!localStorage.getItem('pvs_token')) return
        try {
            const { data } = await tallyMastersApi.listCompanies()
            const items = Array.isArray(data?.items) ? data.items : []
            setCompaniesCache(items)
        } catch { /* ignore */ }
    }, [])

    useEffect(() => { refreshCompaniesCache() }, [refreshCompaniesCache])

    /** One round-trip: bridge /health, then (if bridge is up) /tally/ping. Keeps header pill truthful
     *  without waiting on React state between the two calls (avoids “Bridge on · no Tally” after
     *  startup until a manual click). */
    const runConnectivityCheck = useCallback(async () => {
        setBridgeHealth(prev => ({ ...prev, loading: !prev.lastCheckedAt }))
        const res = await fetchBridgeHealth().catch(() => ({ ok: false, status: 0, data: null }))
        const checkedAt = new Date().toISOString()
        setBridgeHealth({
            ok: !!res.ok,
            loading: false,
            data: res.data,
            lastCheckedAt: checkedAt,
        })

        if (!res.ok) {
            setTallyPing({ ok: false, companies: [], elapsedMs: null, lastCheckedAt: checkedAt })
            return { bridgeOk: false, ping: { ok: false } }
        }

        const pingRes = await tallyPingViaBridge().catch(() => null)
        if (!pingRes) {
            setTallyPing({ ok: false, companies: [], elapsedMs: null, lastCheckedAt: new Date().toISOString() })
            return { bridgeOk: true, ping: { ok: false } }
        }
        const d = pingRes.data || {}
        const companies = Array.isArray(d.companies) ? d.companies : []
        const ping = {
            ok: !!pingRes.ok,
            companies,
            elapsedMs: d.elapsed_ms ?? null,
            lastCheckedAt: new Date().toISOString(),
        }
        setTallyPing(ping)
        const cfg = getTallyBridgeConfig()
        tallyApi.connectReport({
            bridge_url: cfg.bridgeBase,
            tally_url: cfg.tallyUrl,
            last_ping_ms: d.elapsed_ms ?? null,
            companies_seen: companies.length,
            connected: !!pingRes.ok,
        }).catch(() => { /* tolerate offline backend */ })
        return { bridgeOk: true, ping }
    }, [])

    const refreshHealth = useCallback(async () => {
        await runConnectivityCheck()
    }, [runConnectivityCheck])

    const fullyConnected = bridgeHealth.ok && tallyPing.ok

    // Initial probe + while disconnected: retry on OFFLINE_POLL_MS. When bridge + Tally are OK,
    // stop interval (no background polling). Tab focus / visibility runs one check to catch drops.
    useEffect(() => {
        runConnectivityCheck()
        if (fullyConnected) return undefined
        const t = setInterval(runConnectivityCheck, OFFLINE_POLL_MS)
        return () => clearInterval(t)
    }, [fullyConnected, runConnectivityCheck])

    useEffect(() => {
        function recheckWhenVisible() {
            if (document.visibilityState !== 'visible') return
            runConnectivityCheck()
        }
        document.addEventListener('visibilitychange', recheckWhenVisible)
        window.addEventListener('focus', recheckWhenVisible)
        return () => {
            document.removeEventListener('visibilitychange', recheckWhenVisible)
            window.removeEventListener('focus', recheckWhenVisible)
        }
    }, [runConnectivityCheck])

    /** Same as a full connectivity round-trip (bridge + Tally). Kept for callers that only care about ping. */
    const refreshTallyPing = useCallback(async () => runConnectivityCheck(), [runConnectivityCheck])

    // Active company / auto-sync setters — persist to LS + backend.
    const setActiveCompany = useCallback(async (name) => {
        const val = (name || '').trim()
        setActiveCompanyState(val)
        safeLSSet(LS_ACTIVE_COMPANY, val)
        if (!localStorage.getItem('pvs_token')) return
        userPrefsApi.update({ active_tally_company: val }).catch(() => { /* ignore */ })
    }, [])

    const setAutoSyncMinutes = useCallback(async (mins) => {
        const n = Math.max(0, Math.min(1440, parseInt(mins, 10) || 0))
        setAutoSyncMinutesState(n)
        safeLSSet(LS_AUTO_SYNC, n)
        if (!localStorage.getItem('pvs_token')) return
        userPrefsApi.update({ tally_auto_sync_minutes: n }).catch(() => { /* ignore */ })
    }, [])

    // One-shot manual sync of every master type for the current active company.
    const runningSyncRef = useRef(false)
    const syncAllMasters = useCallback(async ({ silent = false } = {}) => {
        if (runningSyncRef.current) return { ok: false, reason: 'busy' }
        runningSyncRef.current = true
        try {
            if (!silent) setLastAutoSyncError(null)
            // Firm-wide company list (no company arg).
            const companies = await fetchTallyCompaniesViaBridge()
            if (!companies.ok) {
                setLastAutoSyncError(companies.message || 'Could not fetch companies from Tally.')
                return { ok: false, reason: 'companies', message: companies.message }
            }
            await tallyMastersApi.pushSync('company', '', companies.items, true).catch(() => { /* non-fatal */ })
            refreshCompaniesCache()

            if (!activeCompany) {
                // Can't sync per-company masters without a choice yet.
                setLastAutoSyncAt(new Date().toISOString())
                return { ok: true, partial: true }
            }

            const fetchers = [
                ['ledger',         () => fetchTallyLedgersViaBridge(activeCompany)],
                ['group',          () => fetchTallyGroupsViaBridge(activeCompany)],
                ['voucher_type',   () => fetchTallyVoucherTypesViaBridge(activeCompany)],
            ]
            const errors = []
            for (const [type, fn] of fetchers) {
                try {
                    const res = await fn()
                    if (!res.ok) {
                        errors.push(`${type}: ${res.message || 'failed'}`)
                        continue
                    }
                    await tallyMastersApi.pushSync(type, activeCompany, res.items, true).catch((e) => {
                        errors.push(`${type} cache: ${e?.message || 'backend error'}`)
                    })
                } catch (e) {
                    errors.push(`${type}: ${e?.message || 'error'}`)
                }
            }
            setLastAutoSyncAt(new Date().toISOString())
            if (errors.length) setLastAutoSyncError(errors.join(' · '))
            return { ok: errors.length === 0, errors }
        } finally {
            runningSyncRef.current = false
        }
    }, [activeCompany, refreshCompaniesCache])

    // Auto-sync ticker. Runs only when bridge is healthy AND the user opted in.
    const autoSyncTimerRef = useRef(null)
    useEffect(() => {
        if (autoSyncTimerRef.current) {
            clearInterval(autoSyncTimerRef.current)
            autoSyncTimerRef.current = null
        }
        if (!autoSyncMinutes || autoSyncMinutes < 1) return undefined
        const ms = autoSyncMinutes * 60_000
        autoSyncTimerRef.current = setInterval(() => {
            if (bridgeHealth.ok) syncAllMasters({ silent: true }).catch(() => {})
        }, ms)
        return () => {
            if (autoSyncTimerRef.current) {
                clearInterval(autoSyncTimerRef.current)
                autoSyncTimerRef.current = null
            }
        }
    }, [autoSyncMinutes, bridgeHealth.ok, syncAllMasters])

    const value = useMemo(() => ({
        activeCompany,
        setActiveCompany,
        autoSyncMinutes,
        setAutoSyncMinutes,
        bridgeHealth,
        refreshHealth,
        tallyPing,
        refreshTallyPing,
        companiesCache,
        refreshCompaniesCache,
        syncAllMasters,
        lastAutoSyncAt,
        lastAutoSyncError,
    }), [
        activeCompany, setActiveCompany,
        autoSyncMinutes, setAutoSyncMinutes,
        bridgeHealth, refreshHealth,
        tallyPing, refreshTallyPing,
        companiesCache, refreshCompaniesCache,
        syncAllMasters, lastAutoSyncAt, lastAutoSyncError,
    ])

    return <TallyContext.Provider value={value}>{children}</TallyContext.Provider>
}

TallyProvider.propTypes = { children: PropTypes.node }
