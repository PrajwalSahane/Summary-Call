import test from 'node:test'
import assert from 'node:assert/strict'
import { rememberUpload, savedUploadRequests } from '../src/utils/uploadAssociations.js'
import { uploadErrorFields } from '../src/utils/planLimitError.js'

test('reload associations contain no files or passwords and are isolated by identity', () => {
    const values = new Map()
    globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) }
    localStorage.setItem('pvs_user', JSON.stringify({ id: 1, firm_id: 3 }))
    rememberUpload('request', { name: 'synthetic.csv', jobId: 'job', password: 'secret', file: 'raw financial data' })
    assert.deepEqual(savedUploadRequests(), [{ requestKey: 'request', name: 'synthetic.csv', jobId: 'job' }])
    localStorage.setItem('pvs_user', JSON.stringify({ id: 2, firm_id: 3 }))
    assert.deepEqual(savedUploadRequests(), [])
    delete globalThis.localStorage
})

test('uncertain provider work directs users to an explicit saved-job retry', () => {
    const copy = uploadErrorFields({ action: 'review_jobs', code: 'processing_interrupted', processingFailed: true })
    assert.equal(copy.errorAction, 'review_jobs')
    assert.match(copy.error, /confirmation.*charge/)
})
