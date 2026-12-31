/** In-memory access JWT. The refresh credential stays in the HttpOnly cookie. */
const USER_KEY = 'pvs_user'
const LEGACY_TOKEN_KEYS = ['pvs_token', 'pvs_refresh_token']

let accessToken = null
let restoreInFlight = null

function dropLegacyTokens() {
    try {
        for (const key of LEGACY_TOKEN_KEYS) localStorage.removeItem(key)
    } catch { /* ignore */ }
}

export function getAccessToken() {
    return accessToken
}

export function isAuthenticated() {
    return Boolean(accessToken)
}

export function setAccessToken(token) {
    accessToken = token || null
    dropLegacyTokens()
}

export function persistUser(user) {
    try {
        if (user) localStorage.setItem(USER_KEY, JSON.stringify(user))
    } catch { /* ignore */ }
}

export function readStoredUser() {
    try {
        return JSON.parse(localStorage.getItem(USER_KEY) || 'null')
    } catch {
        return null
    }
}

export function clearSession() {
    accessToken = null
    try {
        localStorage.removeItem(USER_KEY)
        dropLegacyTokens()
    } catch { /* ignore */ }
}

export function applyAuthPayload(data) {
    if (data?.token) setAccessToken(data.token)
    if (data?.user) persistUser(data.user)
    dropLegacyTokens()
    return data
}

export async function restoreSession() {
    dropLegacyTokens()
    if (accessToken) return true
    if (!restoreInFlight) {
        restoreInFlight = fetch('/api/auth/refresh', {
            method: 'POST',
            credentials: 'include',
            headers: { 'Content-Type': 'application/json' },
            body: '{}',
        })
            .then(async response => {
                if (!response.ok) return false
                const data = await response.json()
                if (!data?.token) return false
                applyAuthPayload(data)
                return true
            })
            .catch(() => false)
            .finally(() => { restoreInFlight = null })
    }
    return restoreInFlight
}

export async function logoutSession() {
    try {
        await fetch('/api/auth/logout', { method: 'POST', credentials: 'include' })
    } catch { /* Local logout still proceeds if the cookie clear request fails. */ }
    clearSession()
}
