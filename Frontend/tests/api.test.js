import test from 'node:test'
import assert from 'node:assert/strict'
import api from '../src/api.js'

test('API requests are bounded and preserve quota information for callers', async () => {
    globalThis.localStorage = { getItem: () => null, removeItem: () => {} }
    try {
        assert.equal(api.defaults.timeout, 30000)
        const detail = { code: 'plan_limit_exceeded', message: 'Capacity exhausted', required: 12, remaining: 3 }
        await assert.rejects(api.get('/test', { adapter: async config => {
            throw Object.assign(new Error('HTTP 429'), { config, response: { status: 429, data: { detail } } })
        } }), error => error.code === detail.code && error.status === 429 && error.detail.required === 12)
    } finally {
        delete globalThis.localStorage
    }
})

test('new upload attempts get fresh keys; network retries preserve the supplied key', async () => {
    const { statementsApi } = await import('../src/api.js')
    const originalAdapter = api.defaults.adapter
    globalThis.localStorage = { getItem: () => null, removeItem: () => {} }
    const keys = []
    api.defaults.adapter = async config => {
        keys.push(config.headers['Idempotency-Key'])
        return { data: { job_id: 'synthetic-job', status: 'processing' }, status: 202, config, headers: {} }
    }
    try {
        const form = new FormData()
        form.append('files', new Blob(['synthetic']), 'synthetic.csv')
        await statementsApi.uploadAsync(form, 'company_id=10')
        await statementsApi.uploadAsync(form, 'company_id=10')
        assert.notEqual(keys[0], keys[1])
        await statementsApi.uploadAsync(form, 'company_id=10', 'same-attempt-key')
        await statementsApi.uploadAsync(form, 'company_id=10', 'same-attempt-key')
        assert.deepEqual(keys.slice(2), ['same-attempt-key', 'same-attempt-key'])
    } finally {
        api.defaults.adapter = originalAdapter
        delete globalThis.localStorage
    }
})

test('job failures expose a useful cause and mark only confirmed failures for a fresh retry', async () => {
    const { pollStatementProcessing } = await import('../src/api.js')
    const originalAdapter = api.defaults.adapter
    globalThis.localStorage = { getItem: () => null, removeItem: () => {} }
    api.defaults.adapter = async config => ({ data: {
        job_id: 'synthetic-job', status: 'failed', error_code: 'provider_rate_limited',
        error: 'AI provider rate limit reached (HTTP 429)',
    }, status: 200, config, headers: {} })
    try {
        await assert.rejects(pollStatementProcessing('synthetic-job'), error =>
            error.processingFailed === true && error.code === 'provider_rate_limited'
            && error.message.includes('HTTP 429') && error.message.includes('synthetic-job'))
        api.defaults.adapter = async () => { throw new Error('Network unavailable') }
        await assert.rejects(pollStatementProcessing('synthetic-job'), error => !error.processingFailed)
    } finally {
        api.defaults.adapter = originalAdapter
        delete globalThis.localStorage
    }
})
