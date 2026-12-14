import test from 'node:test'
import assert from 'node:assert/strict'
import { appPath, createClientConfig, normalizeBasePath } from '../src/config.js'
import { fmtINR } from '../src/utils.js'

test('browser config accepts public keys and validates the polling fallback', () => {
    const config = createClientConfig({ VITE_GOOGLE_CLIENT_ID: ' public-id ', VITE_STATEMENT_POLL_MAX_MS: '120000', APP_SECRET_KEY: 'never-expose' })
    assert.deepEqual(config, { googleClientId: 'public-id', statementPollMaxMs: 120000, basePath: '' })
    assert.ok(Object.isFrozen(config))
    for (const value of ['', 'NaN', '-1', '0', 'Infinity']) {
        assert.equal(createClientConfig({ VITE_STATEMENT_POLL_MAX_MS: value }).statementPollMaxMs, 3600000)
    }
})

test('base path prefixes routes and stays empty at the site root', () => {
    assert.equal(normalizeBasePath(undefined), '')
    assert.equal(normalizeBasePath('/'), '')
    assert.equal(normalizeBasePath('v1/'), '/v1')
    assert.equal(appPath('/api/auth/refresh', ''), '/api/auth/refresh')
    const prefixed = createClientConfig({ BASE_URL: '/v1/', VITE_GOOGLE_CLIENT_ID: 'id' })
    assert.equal(prefixed.basePath, '/v1')
    assert.equal(appPath('/login', prefixed.basePath), '/v1/login')
    assert.equal(appPath('/api', prefixed.basePath), '/v1/api')
})

test('cached native currency formatting preserves the display contract', () => {
    for (const value of [null, undefined, 0, -100, 1234567.89, 0.005, '123.45', NaN, Infinity]) {
        const expected = value == null ? '–' : '₹' + Math.abs(value).toLocaleString('en-IN', { maximumFractionDigits: 2 })
        assert.equal(fmtINR(value), expected)
    }
})
