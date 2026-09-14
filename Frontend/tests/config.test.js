import test from 'node:test'
import assert from 'node:assert/strict'
import { createClientConfig } from '../src/config.js'
import { fmtINR } from '../src/utils.js'

test('browser config accepts public keys and validates the polling fallback', () => {
    const config = createClientConfig({ VITE_GOOGLE_CLIENT_ID: ' public-id ', VITE_STATEMENT_POLL_MAX_MS: '120000', APP_SECRET_KEY: 'never-expose' })
    assert.deepEqual(config, { googleClientId: 'public-id', statementPollMaxMs: 120000 })
    assert.ok(Object.isFrozen(config))
    for (const value of ['', 'NaN', '-1', '0', 'Infinity']) {
        assert.equal(createClientConfig({ VITE_STATEMENT_POLL_MAX_MS: value }).statementPollMaxMs, 3600000)
    }
})

test('cached native currency formatting preserves the display contract', () => {
    for (const value of [null, undefined, 0, -100, 1234567.89, 0.005, '123.45', NaN, Infinity]) {
        const expected = value == null ? '–' : '₹' + Math.abs(value).toLocaleString('en-IN', { maximumFractionDigits: 2 })
        assert.equal(fmtINR(value), expected)
    }
})
