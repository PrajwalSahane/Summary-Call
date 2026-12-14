import test from 'node:test'
import assert from 'node:assert/strict'
import api from '../src/api.js'

test('API requests are bounded and preserve quota information for callers', async () => {
    globalThis.localStorage = { getItem: () => null }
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
    globalThis.localStorage = { getItem: () => null }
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
    globalThis.localStorage = { getItem: () => null }
    api.defaults.adapter = async config => ({ data: {
        job_id: 'synthetic-job', status: 'failed', error_code: 'provider_rate_limited',
        error: 'AI provider rate limit reached (HTTP 429)',
    }, status: 200, config, headers: {} })
    try {
        await assert.rejects(pollStatementProcessing('synthetic-job'), error =>
            error.processingFailed === true && error.code === 'provider_rate_limited'
            && error.message.includes('HTTP 429'))
        api.defaults.adapter = async () => { throw new Error('Network unavailable') }
        await assert.rejects(pollStatementProcessing('synthetic-job', { maxWaitMs: 5 }), error => !error.processingFailed)
    } finally {
        api.defaults.adapter = originalAdapter
        delete globalThis.localStorage
    }
})

test('poll retries transient failures with bounded backoff and preserves an uncertain job', async () => {
    const { pollStatementProcessing } = await import('../src/api.js')
    const original = { adapter: api.defaults.adapter, timer: globalThis.setTimeout, now: Date.now }
    globalThis.localStorage = { getItem: () => null }
    const delays = [], connections = []
    let now = 100000, calls = 0
    Date.now = () => now
    globalThis.setTimeout = (callback, delay) => {
        delays.push(delay)
        queueMicrotask(() => { now += delay; callback() })
        return 0
    }
    api.defaults.adapter = async config => {
        assert.equal(config.method, 'get')
        if (++calls <= 5) throw Object.assign(new Error('Unavailable'), { config, response: { status: 503, data: {} } })
        return { data: { status: 'complete', result: [{ id: 10, total: 2 }] }, status: 200, config, headers: {} }
    }
    try {
        const result = await pollStatementProcessing('same-job', { onConnectionChange: connected => connections.push(connected) })
        assert.equal(result.id, 10)
        assert.deepEqual(delays, [2000, 4000, 8000, 16000, 30000])
        assert.deepEqual(connections, [false, false, false, false, false, true])
    } finally {
        api.defaults.adapter = original.adapter
        globalThis.setTimeout = original.timer
        Date.now = original.now
        delete globalThis.localStorage
    }
})

test('HTTP status and bounded Retry-After survive plain-text API errors', async () => {
    globalThis.localStorage = { getItem: () => null }
    try {
        await assert.rejects(api.get('/test', { adapter: async config => {
            throw Object.assign(new Error('Unavailable'), { config, response: { status: 503, headers: { 'retry-after': '999' }, data: { detail: 'Try later' } } })
        } }), error => error.status === 503 && error.retryAfterMs === 30000 && error.message === 'Try later')
    } finally { delete globalThis.localStorage }
})

test('hidden tabs wait 30 seconds, visibility resumes promptly, abort only stops monitoring', async () => {
    const { waitForProcessingPoll, pollStatementProcessing } = await import('../src/api.js')
    const originalTimer = globalThis.setTimeout
    const originalAdapter = api.defaults.adapter
    const page = new EventTarget()
    page.hidden = true
    globalThis.document = page
    globalThis.localStorage = { getItem: () => null }
    const delays = []
    globalThis.setTimeout = (_, delay) => { delays.push(delay); return 0 }
    try {
        const waiting = waitForProcessingPoll(2000)
        assert.deepEqual(delays, [30000])
        page.hidden = false
        page.dispatchEvent(new Event('visibilitychange'))
        await waiting
        const controller = new AbortController()
        const aborted = waitForProcessingPoll(2000, { signal: controller.signal })
        controller.abort()
        await assert.rejects(aborted, { name: 'AbortError' })
        let requests = 0
        api.defaults.adapter = async config => { requests++; assert.equal(config.method, 'get'); return { data: { status: 'processing' }, status: 200, config, headers: {} } }
        await assert.rejects(pollStatementProcessing('same-job', { signal: controller.signal }), { name: 'AbortError' })
        assert.equal(requests, 0)
    } finally {
        globalThis.setTimeout = originalTimer
        api.defaults.adapter = originalAdapter
        delete globalThis.document
        delete globalThis.localStorage
    }
})

test('an already aborted monitor never reads status or cancels server extraction', async () => {
    const { pollStatementProcessing } = await import('../src/api.js')
    const adapter = api.defaults.adapter
    globalThis.localStorage = { getItem: () => null }
    const controller = new AbortController()
    controller.abort()
    let requests = 0
    api.defaults.adapter = async config => { requests++; return { data: { status: 'complete', result: [{ id: 1 }] }, config, status: 200, headers: {} } }
    try {
        await assert.rejects(pollStatementProcessing('same-job', { signal: controller.signal }), { name: 'AbortError' })
        assert.equal(requests, 0)
    } finally { api.defaults.adapter = adapter; delete globalThis.localStorage }
})

test('actual processing polling slows to 30 seconds in a hidden tab', async () => {
    const { pollStatementProcessing } = await import('../src/api.js')
    const original = { adapter: api.defaults.adapter, timer: globalThis.setTimeout, now: Date.now }
    const page = new EventTarget()
    page.hidden = true
    globalThis.document = page
    globalThis.localStorage = { getItem: () => null }
    let now = 100000, calls = 0
    const delays = []
    Date.now = () => now
    globalThis.setTimeout = (callback, delay) => { delays.push(delay); queueMicrotask(() => { now += delay; callback() }); return 0 }
    api.defaults.adapter = async config => ({ data: ++calls === 1 ? { status: 'processing' } : { status: 'complete', result: [{ id: 1 }] }, config, status: 200, headers: {} })
    try {
        assert.equal((await pollStatementProcessing('same-job', { maxWaitMs: 40000 })).id, 1)
        assert.deepEqual(delays, [30000])
    } finally {
        api.defaults.adapter = original.adapter; globalThis.setTimeout = original.timer; Date.now = original.now
        delete globalThis.document; delete globalThis.localStorage
    }
})
