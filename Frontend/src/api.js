import axios from 'axios'

import { clientConfig } from './config.js'

const api = axios.create({
    baseURL: '/api',
    timeout: 30000,
})

// Attach token to every request
api.interceptors.request.use(async cfg => {
    const token = localStorage.getItem('pvs_token')
    if (token) cfg.headers.Authorization = `Bearer ${token}`
    if (cfg.method === 'post' && !cfg.headers['Idempotency-Key']) {
        const parts = [cfg.url, cfg.params || {}, localStorage.getItem('pvs_user') || '']
        if (cfg.data instanceof FormData) {
            for (const [name, value] of cfg.data.entries()) {
                if (value instanceof Blob) {
                    const bytes = await crypto.subtle.digest('SHA-256', await value.arrayBuffer())
                    parts.push([name, value.name || '', Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('')])
                } else parts.push([name, value])
            }
        } else parts.push(cfg.data || null)
        const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(parts)))
        cfg.headers['Idempotency-Key'] = Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('')
    }
    return cfg
})

function forceLogout() {
    try {
        localStorage.removeItem('pvs_token')
        localStorage.removeItem('pvs_refresh_token')
        localStorage.removeItem('pvs_user')
    } catch { /* ignore */ }
    if (typeof window !== 'undefined' && window.location?.pathname !== '/login') {
        window.location.assign('/login')
    }
}

// Silent access-token refresh: a single in-flight refresh is shared across
// concurrent 401s so we never fire multiple refresh calls at once.
let refreshInFlight = null
async function refreshAccessToken() {
    const refresh_token = localStorage.getItem('pvs_refresh_token')
    if (!refresh_token) throw new Error('No refresh token')
    if (!refreshInFlight) {
        refreshInFlight = axios
            .post('/api/auth/refresh', { refresh_token }, { timeout: 30000 })
            .then(({ data }) => {
                if (data?.token) localStorage.setItem('pvs_token', data.token)
                if (data?.refresh_token) localStorage.setItem('pvs_refresh_token', data.refresh_token)
                return data.token
            })
            .finally(() => { refreshInFlight = null })
    }
    return refreshInFlight
}

/** Build a rejected Error from an API error payload; preserves structured FastAPI `detail` fields. */
function rejectApiError(data, fallbackMsg = 'Request failed', status) {
    const detail = data?.detail
    if (Array.isArray(detail)) {
        return Promise.reject(new Error(detail.map(item => `${item.loc?.slice(1).join('.') || 'Input'}: ${item.msg || 'Invalid value'}`).join('; ')))
    }
    if (typeof detail === 'object' && detail && detail.message) {
        const e = new Error(String(detail.message))
        e.detail = detail
        e.status = status
        if (detail.code) e.code = detail.code
        if (detail.action) e.action = detail.action
        return Promise.reject(e)
    }
    const msg =
        (typeof detail === 'string' && detail) ||
        (typeof data === 'object' && data && (data.error || data.message)) ||
        fallbackMsg
    return Promise.reject(new Error(String(msg)))
}

// Global error handler (JSON errors are often returned as Blob when responseType is 'blob')
api.interceptors.response.use(
    r => r,
    async err => {
        const status = err.response?.status
        const original = err.config || {}
        const isAuthCall = typeof original.url === 'string' && original.url.includes('/auth/')
        // On 401, try one silent refresh + retry; otherwise log the user out.
        if (status === 401 && !original._retried && !isAuthCall) {
            original._retried = true
            try {
                const newToken = await refreshAccessToken()
                if (newToken) {
                    original.headers = { ...(original.headers || {}), Authorization: `Bearer ${newToken}` }
                    return api(original)
                }
            } catch (refreshError) {
                if (localStorage.getItem('pvs_refresh_token') && ![401, 403].includes(refreshError.response?.status)) {
                    return Promise.reject(new Error('Unable to refresh your session right now. Please try again.'))
                }
            }
            forceLogout()
            return Promise.reject(new Error('Your session has expired. Please sign in again.'))
        }
        const data = err.response?.data
        if (data instanceof Blob) {
            return data.text().then(text => {
                const trimmed = (text || '').trim()
                if (trimmed.startsWith('{')) {
                    try {
                        return rejectApiError(JSON.parse(trimmed), err.message || 'Request failed', status)
                    } catch {
                        if (trimmed) return Promise.reject(new Error(trimmed.slice(0, 240)))
                    }
                } else if (trimmed) {
                    return Promise.reject(new Error(trimmed.slice(0, 240)))
                }
                return Promise.reject(new Error(err.message || 'Request failed'))
            })
        }
        return rejectApiError(data, err.message || 'Request failed', status)
    }
)

export const authApi = {
    register: d => api.post('/auth/register', d),
    login: d => api.post('/auth/login', d),
    googleLogin: d => api.post('/auth/google', d),
    refresh: refresh_token => api.post('/auth/refresh', { refresh_token }),
    updateTheme: theme => api.put('/auth/theme', { theme }),
}

export const companiesApi = {
    list: () => api.get('/companies'),
    add: d => api.post('/companies', d),
    /** Idempotent — find PVS company already bound to this Tally name (or matching by display
     *  name), or create one. Used by the "Pick from Tally" picker on Upload. */
    fromTally: tallyCompanyName => api.post('/companies/from-tally', { tally_company_name: tallyCompanyName }),
    delete: id => api.delete(`/companies/${id}`),
}

export const statementsApi = {
    /**
     * Paginated statement list. Resolves to `{ items, total, page, page_size }`.
     * @param {number|string|undefined|null} companyId - optional filter
     * @param {{ page?: number, page_size?: number, search?: string, company?: string, bank?: string, account?: string, status?: string, period_from?: string, period_to?: string, completed_from?: string, completed_to?: string, tx_min?: number, tx_max?: number }} [opts] — default page_size 10
     */
    list: (companyId, opts = {}) => {
        const q = new URLSearchParams()
        if (companyId != null && companyId !== '') q.set('company_id', String(companyId))
        q.set('page', String(opts.page ?? 1))
        q.set('page_size', String(opts.page_size ?? 10))
        if (opts.search != null && String(opts.search).trim() !== '') {
            q.set('search', String(opts.search).trim())
        }
        if (opts.company != null && String(opts.company).trim() !== '') {
            q.set('company', String(opts.company).trim())
        }
        if (opts.bank != null && String(opts.bank).trim() !== '') {
            q.set('bank', String(opts.bank).trim())
        }
        if (opts.account != null && String(opts.account).trim() !== '') {
            q.set('account', String(opts.account).trim())
        }
        if (opts.status != null && String(opts.status).trim() !== '') {
            q.set('status', String(opts.status).trim())
        }
        if (opts.period_from != null && String(opts.period_from).trim() !== '') {
            q.set('period_from', String(opts.period_from).trim())
        }
        if (opts.period_to != null && String(opts.period_to).trim() !== '') {
            q.set('period_to', String(opts.period_to).trim())
        }
        if (opts.completed_from != null && String(opts.completed_from).trim() !== '') {
            q.set('completed_from', String(opts.completed_from).trim())
        }
        if (opts.completed_to != null && String(opts.completed_to).trim() !== '') {
            q.set('completed_to', String(opts.completed_to).trim())
        }
        if (opts.tx_min != null && Number.isInteger(opts.tx_min) && opts.tx_min >= 0) {
            q.set('tx_min', String(opts.tx_min))
        }
        if (opts.tx_max != null && Number.isInteger(opts.tx_max) && opts.tx_max >= 0) {
            q.set('tx_max', String(opts.tx_max))
        }
        const s = q.toString()
        return api.get(`/statements?${s}`)
    },
    /** One statement (firm-scoped); avoids list()+find on Review. */
    get: id => api.get(`/statements/${id}`),
    delete: id => api.delete(`/statements/${id}`),
    summary: id => api.get(`/statements/${id}/summary`),
    pdf: id => api.get(`/statements/${id}/pdf`, { responseType: 'blob' }),
    revalidate: (id, payload) => api.post(`/statements/${id}/revalidate`, payload),
    /** Long-held request — full pipeline in one HTTP call */
    upload: (formData, params) =>
        api.post(`/statements/upload?${params}`, formData, {
            headers: { 'Content-Type': 'multipart/form-data' },
            timeout: 31 * 60 * 1000,
        }),
    /** Returns 202 + [{ id, status: 'processing', file }]; poll processingStatus. Bank comes from AI extraction (no bank query param). */
    uploadAsync: async (formData, params, requestKey) => {
        const response = await api.post(`/statements/upload-async?${params}`, formData, {
            timeout: 120000,
            headers: { 'Idempotency-Key': requestKey || crypto.randomUUID() },
        })
        return { ...response, data: [{ id: response.data.job_id, status: response.data.status }] }
    },
    processingStatus: id => api.get(`/statements/${id}/processing-status`),
    /** OpenDataLoader layout JSON (library path only); not included on list() for payload size */
    odlLayout: id => api.get(`/statements/${id}/odl-layout`),
}

/** Poll until status is complete or failed. Default max wait 60m (see clientConfig.statementPollMaxMs). `onTick` runs after each GET. */
export async function pollStatementProcessing(stmtId, opts = {}) {
    const { onTick, intervalMs = 2000, maxWaitMs = clientConfig.statementPollMaxMs } = opts
    const start = Date.now()
    while (Date.now() - start < maxWaitMs) {
        const isJob = typeof stmtId === 'string' && stmtId.includes('-')
        const response = await (isJob ? billingApi.job(stmtId) : statementsApi.processingStatus(stmtId))
        let data = response.data
        if (isJob && data.status === 'complete') data = { ...data.result[0], status: 'complete' }
        if (data.status === 'failed') {
            const message = data.error || 'This earlier processing attempt failed. Retry to start a new attempt.'
            const error = new Error(`${message}${isJob ? ` Job reference: ${data.job_id || stmtId}.` : ''}`)
            error.code = data.error_code || 'processing_failed'
            error.jobId = data.job_id || stmtId
            error.processingFailed = true
            throw error
        }
        if (['held', 'expired'].includes(data.status)) {
            const error = new Error(data.status === 'held' ? 'Batch held for seven days. Add capacity and release it on Billing & usage.' : 'Held batch expired. Upload it again.')
            error.code = 'plan_limit_exceeded'
            error.action = data.status === 'held' ? 'review_jobs' : 'retry'
            if (data.status === 'expired') error.processingFailed = true
            throw error
        }
        onTick?.(data)
        if (data.status === 'complete' || data.status === 'failed') return data
        await new Promise(r => setTimeout(r, intervalMs))
    }
    const mins = Math.round(maxWaitMs / 60000)
    throw new Error(
        `Processing is taking longer than expected (over ${mins} minute(s)). It may still be running — open Statements and refresh in a little while.`,
    )
}

export const bankReviewApi = {
    export: id => api.get(`/bank-review/${id}/export`, { responseType: 'blob' }),
    list: (id, params) => api.get(`/bank-review/${id}`, { params }),
    update: (revisions, changes) => api.patch('/bank-review/entries', { revisions, changes }),
    delete: revisions => api.post('/bank-review/delete', { revisions }),
    preparePosting: (id, body) => api.post(`/bank-review/${id}/posting/prepare`, body),
    pendingPosting: id => api.get(`/bank-review/${id}/posting/pending`),
    recordPosting: (id, token, result) => api.post(`/bank-review/${id}/posting/${token}/result`, { result }),
}

export const txApi = {
    list: stmtId => api.get(`/statements/${stmtId}/transactions`),
    /** Submitted manual values and a stable request_key make save retries safe. */
    create: (stmtId, body) => api.post(`/statements/${stmtId}/transactions`, body ?? {}),
}

export const dashboardApi = {
    stats: () => api.get('/dashboard/stats'),
}

export const tallyApi = {
    status: () => api.get('/tally/status'),
    disconnect: () => api.post('/tally/disconnect'),
    /** Record real bridge→Tally ping telemetry after the browser successfully pinged. */
    connectReport: d => api.post('/tally/connect/report', d),
    /** Push history for a statement: rows with tally_pushed_at set, newest first. */
    pushHistory: stmtId => api.get(`/statements/${stmtId}/tally-history`),
}

/**
 * Per-firm cache of masters pulled from the user's local Tally (via the bridge).
 * The bridge fetches from Tally → the browser forwards via `pushSync` → these
 * `list*` endpoints return the cached copy so dropdowns work even before a fresh sync.
 *
 *   masterType: 'company' | 'ledger' | 'group' | 'voucher_type'
 *   tallyCompany: '' for the company list itself; exact Tally company name otherwise.
 */
export const tallyMastersApi = {
    pushSync: (masterType, tallyCompany, items, replace = true) =>
        api.post('/tally/masters/sync', {
            master_type: masterType,
            tally_company: tallyCompany || '',
            items: items || [],
            replace,
        }),
    listCompanies:       ()        => api.get('/tally/masters/companies'),
    listLedgers:         (company) => api.get(`/tally/masters/ledgers?company=${encodeURIComponent(company || '')}`),
    listGroups:          (company) => api.get(`/tally/masters/groups?company=${encodeURIComponent(company || '')}`),
    listVoucherTypes:    (company) => api.get(`/tally/masters/voucher-types?company=${encodeURIComponent(company || '')}`),
    status:              ()        => api.get('/tally/masters/status'),
    reset: (opts = {}) => {
        const q = new URLSearchParams()
        if (opts.masterType)    q.set('master_type', opts.masterType)
        if (opts.tallyCompany)  q.set('tally_company', opts.tallyCompany)
        const s = q.toString()
        return api.delete(`/tally/masters${s ? `?${s}` : ''}`)
    },
}

/** Per-user Tally preferences: active company + auto-sync cadence (minutes). */
export const userPrefsApi = {
    get: ()       => api.get('/user/tally-prefs'),
    update: (d)   => api.patch('/user/tally-prefs', d),
}

// entity → ledger name mappings (CA's explicit choices, beat fuzzy matching)
export const entityLedgerApi = {
    list: (cid) => api.get(`/entity-ledger?company_id=${cid}`),
    save: (d)   => api.post('/entity-ledger/save', d),  // upsert — overwrites old mapping
    update: (d) => api.patch('/entity-ledger', d),
    delete: (companyId, entityName) =>
        api.delete(`/entity-ledger?company_id=${companyId}&entity_name=${encodeURIComponent(entityName)}`),
}

export const profileApi = {
    update: (d) => api.patch('/user/profile', d),
}


export const billingApi = {
    plans: () => api.get('/billing/plans'),
    addons: () => api.get('/billing/addons'),
    status: () => api.get('/billing/status'),
    checkoutRazorpay: body => api.post('/billing/checkout/razorpay', body, { headers: { 'Idempotency-Key': crypto.randomUUID() } }),
    change: body => api.post('/billing/change', body),
    payments: () => api.get('/billing/payments'),
    receipt: id => api.get(`/billing/payments/${id}/receipt`, { responseType: 'blob' }),
    job: id => api.get(`/billing/jobs/${id}`),
    release: id => api.post(`/billing/jobs/${id}/release`),
}

// Admin — user management (admin role only)
export const usersApi = {
    list:   ()          => api.get('/users'),
    update: (id, patch) => api.patch(`/users/${id}`, patch),
    remove: (id)        => api.delete(`/users/${id}`),
}

export default api
