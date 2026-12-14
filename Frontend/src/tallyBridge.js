/**
 * Local Tally bridge: browser → http://127.0.0.1:17412 (bridge app) → Tally :9000
 * URLs/tokens are stored in localStorage (per browser profile).
 */
const LS_BRIDGE = 'pvs_tally_bridge_url'
const LS_TOKEN = 'pvs_tally_bridge_token'
const LS_TALLY = 'pvs_tally_server_url'
/** Exact name as shown under Gateway → Company (optional). TallyPrime 7+ may reject empty &lt;STATICVARIABLES&gt;. */
const LS_TALLY_COMPANY = 'pvs_tally_company_name'

const DEFAULT_BRIDGE = 'http://127.0.0.1:17412'
const DEFAULT_TALLY = 'http://127.0.0.1:9000'
/** Shipped default for SVCURRENTCOMPANY when the user has never saved bridge settings (change in Review → Bridge). */
export const DEFAULT_TALLY_COMPANY = 'Test'

/** TallyPrime default COA often uses plural; must exist in the open company. */
const LS_PARTY_LEDGER = 'pvs_tally_party_ledger_default'
const LS_BANK_LEDGER = 'pvs_tally_bank_ledger_default'
const LS_BANK_PARENT = 'pvs_tally_bank_parent_group'
const LS_PARTY_PARENT = 'pvs_tally_party_parent_group'
const LS_AUTO_CREATE = 'pvs_tally_auto_create_ledgers'
export const DEFAULT_TALLY_PARTY_LEDGER = 'Miscellaneous Expenses'
export const DEFAULT_TALLY_BANK_LEDGER = 'Bank Account'
export const DEFAULT_TALLY_BANK_PARENT = 'Bank Accounts'
export const DEFAULT_TALLY_PARTY_PARENT = 'Sundry Creditors'

function userKey(key) {
    let user = {}
    try { user = JSON.parse(localStorage.getItem('pvs_user') || '{}') } catch { /* signed-out state */ }
    return `${key}:${user.firm_id || ''}:${user.id || ''}`
}
function companyKey(key) { return `${userKey(key)}:${localStorage.getItem(userKey(LS_TALLY_COMPANY)) || ''}` }
function bankLedgerKey() { return companyKey(LS_BANK_LEDGER) }

export function getTallyLedgerDefaults() {
    try {
        const party = (localStorage.getItem(companyKey(LS_PARTY_LEDGER)) || DEFAULT_TALLY_PARTY_LEDGER).trim()
        const bank = (localStorage.getItem(bankLedgerKey()) || DEFAULT_TALLY_BANK_LEDGER).trim()
        const bankParent = (localStorage.getItem(companyKey(LS_BANK_PARENT)) || DEFAULT_TALLY_BANK_PARENT).trim()
        const partyParent = (localStorage.getItem(companyKey(LS_PARTY_PARENT)) || DEFAULT_TALLY_PARTY_PARENT).trim()
        const autoCreate = localStorage.getItem(companyKey(LS_AUTO_CREATE)) !== 'false' // default ON
        return {
            partyLedger: party || DEFAULT_TALLY_PARTY_LEDGER,
            bankLedger: bank || DEFAULT_TALLY_BANK_LEDGER,
            bankParent: bankParent || DEFAULT_TALLY_BANK_PARENT,
            partyParent: partyParent || DEFAULT_TALLY_PARTY_PARENT,
            autoCreate,
        }
    } catch {
        return {
            partyLedger: DEFAULT_TALLY_PARTY_LEDGER,
            bankLedger: DEFAULT_TALLY_BANK_LEDGER,
            bankParent: DEFAULT_TALLY_BANK_PARENT,
            partyParent: DEFAULT_TALLY_PARTY_PARENT,
            autoCreate: true,
        }
    }
}

export function setTallyLedgerDefaults({ partyLedger, bankLedger, bankParent, partyParent, autoCreate }) {
    try {
        if (partyLedger != null) {
            const p = String(partyLedger).trim()
            localStorage.setItem(companyKey(LS_PARTY_LEDGER), p || DEFAULT_TALLY_PARTY_LEDGER)
        }
        if (bankLedger != null) {
            const b = String(bankLedger).trim()
            localStorage.setItem(bankLedgerKey(), b || DEFAULT_TALLY_BANK_LEDGER)
        }
        if (bankParent != null) {
            const bp = String(bankParent).trim()
            localStorage.setItem(companyKey(LS_BANK_PARENT), bp || DEFAULT_TALLY_BANK_PARENT)
        }
        if (partyParent != null) {
            const pp = String(partyParent).trim()
            localStorage.setItem(companyKey(LS_PARTY_PARENT), pp || DEFAULT_TALLY_PARTY_PARENT)
        }
        if (autoCreate != null) localStorage.setItem(companyKey(LS_AUTO_CREATE), autoCreate ? 'true' : 'false')
    } catch { /* ignore */ }
}

/** TallyPrime default Primary groups — used to detect when a "ledger" name is actually a group. */
export const TALLY_PRIMARY_GROUPS = new Set([
    'Capital Account', 'Loans (Liability)', 'Current Liabilities', 'Suspense A/c',
    'Sundry Creditors', 'Duties & Taxes', 'Provisions',
    'Fixed Assets', 'Investments', 'Current Assets', 'Misc. Expenses (ASSET)',
    'Sundry Debtors', 'Bank Accounts', 'Cash-in-Hand', 'Stock-in-Hand', 'Loans & Advances (Asset)',
    'Sales Accounts', 'Direct Incomes', 'Indirect Incomes',
    'Purchase Accounts', 'Direct Expenses', 'Indirect Expenses',
    'Branch / Divisions', 'Reserves & Surplus', 'Secured Loans', 'Unsecured Loans',
    'Bank OD A/c', 'Deposits (Asset)',
])

export function getTallyBridgeConfig() {
    try {
        const rawCompany = localStorage.getItem(userKey(LS_TALLY_COMPANY))
        // null = never configured → use default name. '' = user saved blank → import into open book only (no SVCURRENTCOMPANY).
        const tallyCompany = rawCompany === null ? DEFAULT_TALLY_COMPANY : rawCompany.trim()
        return {
            bridgeBase: (localStorage.getItem(userKey(LS_BRIDGE)) || DEFAULT_BRIDGE).replace(/\/$/, ''),
            token: localStorage.getItem(userKey(LS_TOKEN)) || '',
            tallyUrl: (localStorage.getItem(userKey(LS_TALLY)) || DEFAULT_TALLY).replace(/\/$/, ''),
            tallyCompany,
        }
    } catch {
        return { bridgeBase: DEFAULT_BRIDGE, token: '', tallyUrl: DEFAULT_TALLY, tallyCompany: DEFAULT_TALLY_COMPANY }
    }
}

/** If true, import XML includes SVFROMDATE/SVTODATE so the HTTP import session covers
 *  every voucher date even when Tally's screen period (Alt+F2) does not.
 *  Default: ON — this is the standard mitigation for TallyPrime's misleading
 *  "Voucher date is missing for: 'Payment' voucher 1" error. Users can still opt
 *  out from the Bridge dialog if a specific Tally build misbehaves with these tags. */
const LS_INCLUDE_SV_RANGE = 'pvs_tally_include_sv_range'

export function getTallyImportXmlOptions() {
    try {
        // null (never set) → default ON; 'false' → user explicitly disabled.
        return { includeSvRange: localStorage.getItem(companyKey(LS_INCLUDE_SV_RANGE)) !== 'false' }
    } catch {
        return { includeSvRange: true }
    }
}

export function setTallyImportXmlOptions({ includeSvRange }) {
    try {
        if (includeSvRange != null) {
            localStorage.setItem(companyKey(LS_INCLUDE_SV_RANGE), includeSvRange ? 'true' : 'false')
        }
    } catch { /* ignore */ }
}

export function setTallyBridgeConfig({ bridgeBase, token, tallyUrl, tallyCompany }) {
    try {
        if (bridgeBase != null) localStorage.setItem(userKey(LS_BRIDGE), String(bridgeBase).trim().replace(/\/$/, '') || DEFAULT_BRIDGE)
        if (token != null) localStorage.setItem(userKey(LS_TOKEN), String(token))
        if (tallyUrl != null) localStorage.setItem(userKey(LS_TALLY), String(tallyUrl).trim().replace(/\/$/, '') || DEFAULT_TALLY)
        if (tallyCompany != null) {
            // Store '' so getTallyBridgeConfig does not fall back to DEFAULT (open company + empty DESC only).
            localStorage.setItem(userKey(LS_TALLY_COMPANY), String(tallyCompany).trim())
        }
    } catch { /* ignore */ }
}

function headers(cfg, json = true) {
    const h = {}
    if (json) h['Content-Type'] = 'application/json'
    if (cfg.token) h.Authorization = `Bearer ${cfg.token}`
    return h
}

async function readJsonSafe(r) {
    const text = await r.text()
    try {
        return JSON.parse(text)
    } catch {
        return { _raw: text }
    }
}

/** Bridge process health (does not require Tally). */
export async function fetchBridgeHealth(cfg = getTallyBridgeConfig()) {
    const r = await fetch(`${cfg.bridgeBase}/health`, { method: 'GET', signal: AbortSignal.timeout(10000) })
    const data = await readJsonSafe(r)
    return { ok: r.ok, status: r.status, data }
}

/** Ask bridge to hit Tally with a tiny export probe. */
export async function tallyPingViaBridge(cfg = getTallyBridgeConfig()) {
    const r = await fetch(`${cfg.bridgeBase}/tally/ping`, {
        signal: AbortSignal.timeout(30000),
        method: 'POST',
        headers: headers(cfg, true),
        body: JSON.stringify({ tally_url: cfg.tallyUrl }),
    })
    const data = await readJsonSafe(r)
    return { ok: r.ok && data.ok !== false, status: r.status, data }
}

function formatDetail(detail) {
    if (detail == null) return ''
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
        return detail.map(x => (typeof x === 'object' && x?.msg) ? x.msg : JSON.stringify(x)).join('; ')
    }
    return String(detail)
}

/** Common helper: POST {tally_url, company?} to a bridge route that returns {items, count}. */
async function fetchMastersViaBridge(path, cfg, company) {
    const body = { tally_url: cfg.tallyUrl }
    if (company) body.company = company
    let r
    try {
        r = await fetch(`${cfg.bridgeBase}${path}`, {
            signal: AbortSignal.timeout(120000),
            method: 'POST',
            headers: headers(cfg, true),
            body: JSON.stringify(body),
        })
    } catch (e) {
        return {
            ok: false,
            status: 0,
            items: [],
            message: e?.message || 'Network error calling Tally bridge (is it running?).',
        }
    }
    const data = await readJsonSafe(r)
    const ok = r.ok && data?.ok !== false
    const items = Array.isArray(data?.items) ? data.items : []
    const message = ok
        ? `Fetched ${items.length} item(s) from Tally.`
        : (data?.error || formatDetail(data?.detail) || data?._raw?.slice?.(0, 280) || `HTTP ${r.status}`)
    return { ok, status: r.status, items, message, raw: data }
}

/** List companies loaded in the user's Tally instance (no SVCURRENTCOMPANY needed). */
export async function fetchTallyCompaniesViaBridge(cfg = getTallyBridgeConfig()) {
    return fetchMastersViaBridge('/tally/companies', cfg)
}

/** List ledgers in a Tally company. Pass empty company to use whatever is currently open in Tally. */
export async function fetchTallyLedgersViaBridge(company, cfg = getTallyBridgeConfig()) {
    return fetchMastersViaBridge('/tally/ledgers', cfg, company)
}

export async function fetchTallyGroupsViaBridge(company, cfg = getTallyBridgeConfig()) {
    return fetchMastersViaBridge('/tally/groups', cfg, company)
}

export async function fetchTallyVoucherTypesViaBridge(company, cfg = getTallyBridgeConfig()) {
    return fetchMastersViaBridge('/tally/voucher-types', cfg, company)
}







/** Next voucher number suggestion for a given voucher type. */
export async function fetchTallyLastVoucherNumberViaBridge(
    voucherType,
    { company, fromDate, toDate, cfg } = {}
) {
    const c = cfg || getTallyBridgeConfig()
    const body = { tally_url: c.tallyUrl, voucher_type: voucherType }
    if (company) body.company = company
    if (fromDate) body.from_date = fromDate
    if (toDate) body.to_date = toDate
    let r
    try {
        r = await fetch(`${c.bridgeBase}/tally/last-voucher-number`, {
            signal: AbortSignal.timeout(90000),
            method: 'POST',
            headers: headers(c, true),
            body: JSON.stringify(body),
        })
    } catch (e) {
        return { ok: false, status: 0, message: e?.message || 'Network error', data: null }
    }
    const data = await readJsonSafe(r)
    return {
        ok: r.ok && data?.ok !== false,
        status: r.status,
        data,
        suggestedNext: data?.suggested_next,
        lastVoucherNumber: data?.last_voucher_number,
        message: data?.error || (data?.ok === false ? (formatDetail(data?.detail) || `HTTP ${r.status}`) : ''),
    }
}

/** Day-book voucher pull for a date range. Returns flattened rows with raw ledger entries. */

/** Closing balance of a single Tally ledger (used for opening-balance reconciliation
 *  before pushing a bank statement). `asOf` is optional D-MMM-YYYY (e.g. '1-Apr-2026'). */
export async function fetchTallyLedgerBalanceViaBridge(ledger, { company, asOf, cfg } = {}) {
    const c = cfg || getTallyBridgeConfig()
    const body = { tally_url: c.tallyUrl, ledger }
    if (company) body.company = company
    if (asOf) body.as_of = asOf
    let r
    try {
        r = await fetch(`${c.bridgeBase}/tally/ledger-balance`, {
            signal: AbortSignal.timeout(90000),
            method: 'POST',
            headers: headers(c, true),
            body: JSON.stringify(body),
        })
    } catch (e) {
        return { ok: false, status: 0, message: e?.message || 'Network error', data: null }
    }
    const data = await readJsonSafe(r)
    return {
        ok: r.ok && data?.ok === true,
        found: !!data?.found,
        status: r.status,
        balance: data?.closing_balance,
        balanceRaw: data?.closing_balance_raw,
        ledger: data?.ledger,
        message: data?.ok
            ? `Tally balance for "${data.ledger}" = ${data.closing_balance_raw || data.closing_balance}`
            : (data?.error || formatDetail(data?.detail) || data?._raw?.slice?.(0, 280) || `HTTP ${r.status}`),
        data,
    }
}

/** Send full import XML to Tally via bridge.
 *  @param {{ importKind?: 'masters' | 'vouchers' }} opts — masters: Tally often returns ALTERED>0, CREATED=0 with no error. */
export async function tallyImportXmlViaBridge(xml, cfg = getTallyBridgeConfig(), opts = {}) {
    let r
    try {
        const body = { xml, tally_url: cfg.tallyUrl }
        if (opts.importKind) body.import_kind = opts.importKind
        r = await fetch(`${cfg.bridgeBase}/${opts.statusOnly ? 'tally/import-status' : 'tally/import'}`, {
            signal: AbortSignal.timeout(120000),
            method: 'POST',
            headers: headers(cfg, true),
            body: JSON.stringify(body),
        })
    } catch (e) {
        return {
            ok: false,
            status: 0,
            data: null,
            message: e?.message || 'Network error calling Tally bridge (blocked, offline, or wrong URL).',
        }
    }
    const data = await readJsonSafe(r)
    const ok = r.ok && data?.ok === true
    const hint = data?.hints?.error_tag
    let message = ok
        ? 'Tally accepted the import request.'
        : (data?.error || hint || formatDetail(data?.detail) || data?._raw?.slice?.(0, 280) || `HTTP ${r.status}`)
    if (!r.ok) message = formatDetail(data?.detail) || message
    if (!ok && data?.tally_response_preview) {
        const tail = String(data.tally_response_preview).slice(0, 420).replace(/\s+/g, ' ')
        message = `${message} — ${tail}`
    }
    return { ok, status: r.status, data, message }
}

export async function enrollBridge(token, cfg = getTallyBridgeConfig()) {
    const r = await fetch(`${cfg.bridgeBase}/bridge/enroll`, { method: 'POST', headers: headers(cfg), body: JSON.stringify({ origin: window.location.origin, token, name: 'Windows bridge' }), signal: AbortSignal.timeout(30000) })
    const data = await readJsonSafe(r)
    if (!r.ok) throw new Error(formatDetail(data.detail) || 'Bridge enrollment failed')
    return data
}

export async function postBankBatchViaBridge(token, cfg = getTallyBridgeConfig()) {
    const r = await fetch(`${cfg.bridgeBase}/tally/posting/${encodeURIComponent(token)}`, { method: 'POST', headers: headers(cfg), signal: AbortSignal.timeout(160000) })
    const data = await readJsonSafe(r)
    if (!r.ok) throw new Error(formatDetail(data.detail) || 'Posting status is unavailable; entries remain locked')
    return data
}

export async function fetchEnrolledBridge(cfg = getTallyBridgeConfig()) {
    const response = await fetch(`${cfg.bridgeBase}/bridge/identity`, { headers: headers(cfg), signal: AbortSignal.timeout(10000) })
    const data = await response.json()
    if (!response.ok || data.protocol !== 2 || data.origin !== window.location.origin) throw new Error('Enroll the upgraded bridge with this application before posting.')
    return data.bridge_id
}
