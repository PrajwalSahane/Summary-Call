import test from 'node:test'
import assert from 'node:assert/strict'
import { applyAuthPayload, clearSession, getAccessToken, isAuthenticated, restoreSession } from '../src/session.js'

function memoryStorage() {
    const data = new Map()
    return {
        getItem: key => (data.has(key) ? data.get(key) : null),
        setItem: (key, value) => { data.set(key, String(value)) },
        removeItem: key => { data.delete(key) },
        clear: () => { data.clear() },
    }
}

test('access tokens stay in memory and are not written to localStorage', () => {
    globalThis.localStorage = memoryStorage()
    localStorage.setItem('pvs_token', 'legacy-access')
    localStorage.setItem('pvs_refresh_token', 'legacy-refresh')
    try {
        applyAuthPayload({ token: 'memory-access', user: { name: 'QA' } })
        assert.equal(getAccessToken(), 'memory-access')
        assert.equal(isAuthenticated(), true)
        assert.equal(localStorage.getItem('pvs_token'), null)
        assert.equal(localStorage.getItem('pvs_refresh_token'), null)
        assert.equal(JSON.parse(localStorage.getItem('pvs_user')).name, 'QA')
        clearSession()
        assert.equal(getAccessToken(), null)
    } finally {
        clearSession()
        delete globalThis.localStorage
    }
})

test('page reload restores the session from the refresh cookie endpoint', async () => {
    globalThis.localStorage = memoryStorage()
    const originalFetch = globalThis.fetch
    globalThis.fetch = async (url, options) => {
        assert.equal(url, '/api/auth/refresh')
        assert.equal(options.credentials, 'include')
        return { ok: true, json: async () => ({ token: 'restored-access' }) }
    }
    try {
        clearSession()
        assert.equal(await restoreSession(), true)
        assert.equal(getAccessToken(), 'restored-access')
    } finally {
        globalThis.fetch = originalFetch
        clearSession()
        delete globalThis.localStorage
    }
})
