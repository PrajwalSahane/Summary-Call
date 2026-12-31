import test from 'node:test'
import assert from 'node:assert/strict'
import { webcrypto } from 'node:crypto'
import api, { billingApi, statementsApi, pollStatementProcessing } from '../src/api.js'
import { isPlanLimitError, planLimitRowCopy, uploadErrorFields } from '../src/utils/planLimitError.js'

if (!globalThis.crypto) globalThis.crypto = webcrypto
globalThis.localStorage = { getItem: key => key === 'pvs_user' ? '{"firm_id":7}' : null, removeItem: () => {} }

function respond(data, status = 200) {
    return config => Promise.resolve({ data, status, statusText: 'OK', headers: {}, config })
}

test('processing admission limits retain their reason and do not suggest a plan upgrade', async () => {
    const detail = {
        code: 'processing_limit_exceeded', reason: 'concurrency', used: 2, limit: 2,
        requested: 1, retry_after_seconds: 91, retry_at: '2026-09-13T01:02:03+00:00',
        action: 'wait', message: 'Processing slots full: 2/2 occupied. Check again in 91 seconds.',
    }
    api.defaults.adapter = config => Promise.reject({ response: { status: 429, data: { detail } }, config })
    await assert.rejects(statementsApi.uploadAsync(new FormData(), 'company_id=10', 'same-attempt-key'), error => {
        assert.equal(error.status, 429)
        assert.deepEqual(error.detail, detail)
        assert.equal(error.processingFailed, undefined)
        assert.equal(isPlanLimitError(error), false)
        const fields = uploadErrorFields(error)
        assert.equal(fields.errorAction, 'wait')
        assert.deepEqual(planLimitRowCopy(error), {
            title: 'Import allowance reached', detail: 'Another import is still in progress. Please wait a few minutes before trying again.',
        })
        assert.equal(fields.error, planLimitRowCopy(error).detail)
        return true
    })
})

test('manual bank retries retain their key while changed input has a different key', async () => {
    const keys = []
    api.defaults.adapter = config => {
        keys.push(config.headers.get('Idempotency-Key'))
        return respond({ id: 1 })(config)
    }
    await api.post('/statements/10/transactions', { narration: 'A', amount: 100 })
    await api.post('/statements/10/transactions', { narration: 'A', amount: 100 })
    await api.post('/statements/10/transactions', { narration: 'A', amount: 200 })
    assert.equal(keys[0], keys[1])
    assert.notEqual(keys[0], keys[2])
    assert.match(keys[0], /^[a-f0-9]{64}$/)
})


test('durable bank polling maps completed batches back to statement results', async () => {
    api.defaults.adapter = config => {
        if (config.url.includes('upload-async')) return respond({ job_id: 'job-bank', status: 'processing' }, 202)(config)
        assert.equal(config.url, '/billing/jobs/job-bank')
        return respond({ job_id: 'job-bank', status: 'complete', result: [{ id: 42, total: 12, file: 'bank.csv' }] })(config)
    }
    const uploaded = await statementsApi.uploadAsync(new FormData(), 'company_id=10')
    const result = await pollStatementProcessing(uploaded.data[0].id)
    assert.equal(result.id, 42)
    assert.equal(result.total, 12)
    assert.equal(result.status, 'complete')
})

test('separate add-on purchases get separate checkout keys and Stripe is unavailable', async () => {
    const keys = []
    api.defaults.adapter = config => {
        keys.push(config.headers.get('Idempotency-Key'))
        return respond({ order_id: 'order-test' })(config)
    }
    await billingApi.checkoutRazorpay({ addon: 'tx_10k' })
    await billingApi.checkoutRazorpay({ addon: 'tx_10k' })
    assert.notEqual(keys[0], keys[1])
    assert.equal(billingApi.checkoutStripe, undefined)
})
