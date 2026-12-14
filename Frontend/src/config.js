/** All VITE_* values are public browser bundle contents. Never put secrets here. */

/** '' at the site root, or a prefix such as '/v1' with no trailing slash. */
export function normalizeBasePath(value) {
    const text = String(value ?? '').trim()
    if (!text || text === '/') return ''
    const prefixed = text.startsWith('/') ? text : `/${text}`
    return prefixed.replace(/\/+$/, '')
}

export function createClientConfig(env) {
    const source = env && typeof env === 'object' ? env : {}
    const pollMs = Number(source.VITE_STATEMENT_POLL_MAX_MS)
    return Object.freeze({
        googleClientId: (source.VITE_GOOGLE_CLIENT_ID || '').trim(),
        statementPollMaxMs: Number.isFinite(pollMs) && pollMs > 0 ? pollMs : 60 * 60 * 1000,
        basePath: normalizeBasePath(source.BASE_URL ?? source.VITE_BASE_PATH),
    })
}

export const clientConfig = createClientConfig(import.meta.env)

export function appPath(path, basePath = clientConfig.basePath) {
    const suffix = path.startsWith('/') ? path : `/${path}`
    return `${basePath}${suffix}`
}
