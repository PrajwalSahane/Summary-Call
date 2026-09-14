/** All VITE_* values are public browser bundle contents. Never put secrets here. */
export function createClientConfig(env = {}) {
    const pollMs = Number(env.VITE_STATEMENT_POLL_MAX_MS)
    return Object.freeze({
        googleClientId: (env.VITE_GOOGLE_CLIENT_ID || '').trim(),
        statementPollMaxMs: Number.isFinite(pollMs) && pollMs > 0 ? pollMs : 60 * 60 * 1000,
    })
}

export const clientConfig = createClientConfig(import.meta.env)
