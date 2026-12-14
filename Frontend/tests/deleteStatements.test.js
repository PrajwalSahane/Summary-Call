import test from 'node:test'
import assert from 'node:assert/strict'
import { deleteStatements } from '../src/utils/deleteStatements.js'

test('bulk deletion keeps failed statements for retry without repeating successful deletions', async () => {
    const statements = [{ id: 1 }, { id: 2 }, { id: 3 }]
    const calls = []
    const result = await deleteStatements(statements, async id => {
        calls.push(id)
        if (id === 2) throw new Error('Statement is locked')
    })
    assert.deepEqual(calls, [1, 2, 3])
    assert.deepEqual(result, { deleted: [1, 3], failed: [{ id: 2 }] })
    const retry = await deleteStatements(result.failed, async id => calls.push(id))
    assert.deepEqual(calls, [1, 2, 3, 2])
    assert.deepEqual(retry, { deleted: [2], failed: [] })
})
