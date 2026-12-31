import test from 'node:test'
import assert from 'node:assert/strict'
import api, { pollStatementProcessing } from '../src/api.js'
import { uploadErrorFields } from '../src/utils/planLimitError.js'

test('upload errors give a next step without exposing diagnostic text', () => {
    const fields = uploadErrorFields({ code: 'provider_auth_failed', message: 'Provider credentials rejected (HTTP 401). Job reference: secret-job.', processingFailed: true })
    assert.equal(fields.errorTitle, 'Unable to prepare statement')
    assert.equal(fields.errorAction, 'retry')
    assert.doesNotMatch(fields.error, /provider|credentials|HTTP|secret-job/i)
    assert.match(fields.error, /try again later/)
    assert.match(uploadErrorFields(new Error('socket trace SQL secret')).error, /existing upload/)
    assert.equal(uploadErrorFields(new Error('Limit each PDF to 500 pages')).error, 'Split this PDF into files of up to 500 pages each.')
    const limit = uploadErrorFields({ code: 'processing_limit_exceeded', action: 'split_upload', detail: { reason: 'daily_pages' } })
    assert.match(limit.error, /daily page allowance/)
    assert.equal(limit.errorAction, 'split_upload')
})

test('held results lead to usage management; expired results permit a fresh retry', async () => {
    const originalAdapter = api.defaults.adapter
    globalThis.localStorage = { getItem: () => null, removeItem: () => {} }
    try {
        for (const status of ['held', 'expired']) {
            api.defaults.adapter = async config => ({ data: { status }, status: 200, config, headers: {} })
            await assert.rejects(pollStatementProcessing('synthetic-job'), error => {
                const fields = uploadErrorFields(error)
                assert.equal(fields.errorAction, status === 'held' ? 'review_jobs' : 'retry')
                assert.equal(error.processingFailed === true, status === 'expired')
                assert.match(fields.error, status === 'held' ? /saved for seven days/ : /upload the file again/)
                return true
            })
        }
    } finally {
        api.defaults.adapter = originalAdapter
        delete globalThis.localStorage
    }
})
