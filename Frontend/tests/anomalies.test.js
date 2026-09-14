import test from 'node:test'
import assert from 'node:assert/strict'
import { createAnomalyDetector } from '../src/utils.js'

test('anomaly flags distinguish dates, types, ids and amount types', () => {
    const rows = [
        { id: 1, tx_date: '2026-04-01', amount: 100, tx_type: 'Payment' },
        { id: 2, tx_date: '2026-04-01', amount: 100, tx_type: 'Payment' },
        { id: 3, tx_date: '2026-04-02', amount: 100, tx_type: 'Payment' },
        { id: 4, tx_date: '2026-04-01', amount: 100, tx_type: 'Receipt' },
        { id: 5, tx_date: '2026-04-01', amount: '100', tx_type: 'Payment' },
        { id: 6, tx_date: '2026-04-01', amount: 20000, tx_type: 'Payment' },
    ]
    assert.deepEqual(rows.map(createAnomalyDetector(rows)), [
        ['Possible duplicate'], ['Possible duplicate'], [], [], [],
        ['Unusually large', 'Round amount'],
    ])
})

test('repeated references to the same transaction are not duplicates', () => {
    const tx = { id: 1, amount: 100, tx_date: null, tx_type: 'Payment' }
    assert.deepEqual(createAnomalyDetector([tx, tx])(tx), [])
    assert.deepEqual(createAnomalyDetector([])(tx), [])
    assert.deepEqual(createAnomalyDetector([tx, { ...tx, id: 2, tx_date: undefined }])(tx), [])
})

test('anomaly index preserves the existing five-times upper-median threshold', () => {
    const rows = [100, 200, 300, 20000].map((amount, id) => ({ id, amount }))
    const detect = createAnomalyDetector(rows)
    assert.deepEqual(detect({ id: 9, amount: 10000 }), ['Round amount'])
    assert.deepEqual(detect({ id: 9, amount: 10001 }), ['Unusually large'])
    assert.deepEqual(detect({ id: 9, amount: 0 }), [])
})
