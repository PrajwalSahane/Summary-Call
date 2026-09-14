import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { buildTallyXML } from '../src/utils/bankStatement.js'

test('the actual bank XML builder matches the shared backend posting contract', () => {
    const fixture = JSON.parse(readFileSync(
        new URL('../../tests/fixtures/bank_posting_contract.json', import.meta.url), 'utf8',
    ))
    const result = buildTallyXML(fixture.rows, fixture.options)
    assert.deepEqual(result.badDateRows, [])
    assert.equal(result.xml, fixture.xml)
    assert.equal((result.xml.match(/<VOUCHER /g) || []).length, fixture.rows.length)
    assert.ok(!result.xml.includes('<LEDGER NAME='))
})
