import test from 'node:test'
import assert from 'node:assert/strict'
import { bankRowDirection, normalizeBankReviewRow, buildTallyXML, isDebitRow, parseTxDateToYYYYMMDD } from '../src/utils/bankStatement.js'

const base = {
    id: 7,
    statement_id: 3,
    tx_date: '01/04/2026',
    tx_type: 'Payment',
    direction: 'Withdrawal',
    amount: 1250.75,
    ledger: 'Supplier & Co',
    narration: 'Invoice <A>',
}

test('bank columns follow the statement direction, including both Contra variants', () => {
    assert.equal(isDebitRow({ ...base, tx_type: 'Contra' }), true)
    assert.equal(isDebitRow({ ...base, tx_type: 'Contra', direction: 'Deposit' }), false)
    assert.equal(isDebitRow({ tx_type: 'Receipt' }), false)
})
test('review normalization preserves legacy Contra signs and requires an explicit unknown direction', () => {
    for (const [legacy, direction] of [['Contra Withdrawal', 'Withdrawal'], ['Contra Deposit', 'Deposit']]) {
        const row = normalizeBankReviewRow({ ...base, tx_type: legacy, direction: null, is_saved: 1 })
        assert.equal(row.tx_type, 'Contra')
        assert.equal(row.direction, direction)
        assert.equal(row.verified, true)
        assert.equal(isDebitRow(row), direction === 'Withdrawal')
        const { xml } = buildTallyXML([row], { parts: 'vouchers_only' })
        assert.ok(xml.includes(`<ISDEEMEDPOSITIVE>${direction === 'Withdrawal' ? 'Yes' : 'No'}</ISDEEMEDPOSITIVE>`))
    }
    assert.equal(bankRowDirection({ tx_type: 'Journal', direction: null }), '')
    assert.equal(normalizeBankReviewRow({ tx_type: 'Custom' }).direction, '')
    assert.equal(bankRowDirection({ tx_type: 'Journal', direction: 'Deposit' }), 'Deposit')
    assert.throws(() => buildTallyXML([{ ...base, tx_type: 'Journal', direction: null }], { parts: 'vouchers_only' }), /Select Debit or Credit/)
})
test('bank dates preserve day-first parsing and reject impossible dates', () => {
    assert.equal(parseTxDateToYYYYMMDD('04/05/2026'), '20260504')
    assert.equal(parseTxDateToYYYYMMDD('2026-05-04'), '20260504')
    assert.equal(parseTxDateToYYYYMMDD('29/02/2025'), '')
    assert.equal(parseTxDateToYYYYMMDD('29/02/2024'), '20240229')
})
test('bank XML preserves stable IDs, escaping and balanced payment entries after the UI split', () => {
    const { xml, badDateRows } = buildTallyXML([base], { parts: 'vouchers_only' })
    assert.deepEqual(badDateRows, [])
    assert.ok(xml.includes('<GUID>pvs-stmt3-tx7</GUID>'))
    assert.ok(xml.includes('Supplier &amp; Co'))
    assert.ok(xml.includes('Invoice &lt;A&gt;'))
    assert.ok(xml.includes('<AMOUNT>-1250.75</AMOUNT>'))
    assert.ok(xml.includes('<AMOUNT>1250.75</AMOUNT>'))
    assert.equal((xml.match(/<VOUCHER /g) || []).length, 1)
    assert.ok(!xml.includes('<LEDGER NAME='))
})
test('Contra credits reverse the ledger amounts without changing their voucher type', () => {
    const { xml } = buildTallyXML([{ ...base, tx_type: 'Contra', direction: 'Deposit' }], {
        parts: 'vouchers_only',
    })
    assert.ok(xml.includes('VCHTYPE="Contra"'))
    assert.match(
        xml,
        /Supplier &amp; Co<\/LEDGERNAME>\s*<ISDEEMEDPOSITIVE>No<\/ISDEEMEDPOSITIVE>\s*<AMOUNT>1250.75<\/AMOUNT>/,
    )
})

import { bankPostingCompanyError, eligibleBankRows, submitBankPosting } from '../src/utils/bankPosting.js'
test('posting rejects a different linked company or an unspecified Tally company', () => {
    assert.match(bankPostingCompanyError('Acme Trading', 'Other Company'), /Acme Trading/)
    assert.match(bankPostingCompanyError('Acme Trading', ''), /Select a Tally company/)
    assert.equal(bankPostingCompanyError('Acme Trading', ' Acme Trading '), '')
})
test('a posting batch uses its frozen company and ledger configuration', () => {
    const { xml } = buildTallyXML([base], {
        config: { tallyCompany: 'Frozen Company' },
        ledgerDefaults: { bankLedger: 'Frozen Bank', partyLedger: 'Supplier', autoCreate: false },
        importOptions: { includeSvRange: false },
    })
    assert.ok(xml.includes('<SVCURRENTCOMPANY>Frozen Company</SVCURRENTCOMPANY>'))
    assert.ok(xml.includes('<LEDGERNAME>Frozen Bank</LEDGERNAME>'))
    assert.ok(!xml.includes('SVFROMDATE'))
})

test('claimed transactions cannot be selected for another posting', () => {
    const rows = [
        { id: 1, verified: true },
        { id: 2, verified: true, posting_batch_id: 'awaiting-confirmation' },
        { id: 3, verified: true, tally_synced: 1 },
        { id: 4, verified: false },
    ]
    assert.deepEqual(eligibleBankRows(rows).map(row => row.id), [1])
})

test('bank posting reserves first and sends only the batch token and polls authoritative status', async () => {
    const calls = []
    const batch = { token: 'reserved', xml: '<frozen />', company: 'Frozen Company', tally_url: 'http://test-tally:9000' }
    const result = { ok: true, data: { diagnostics: { created: 2 } } }
    const outcome = await submitBankPosting({
        request: { revisions: { 1: 2 } }, config: { bridgeBase: 'http://test-bridge', tallyCompany: 'Changed', tallyUrl: 'wrong' },
        prepare: async request => { calls.push('prepare'); assert.deepEqual(request.revisions, { 1: 2 }); return batch },
        send: async (token, cfg) => {
            calls.push('send')
            assert.equal(token, batch.token)
            assert.equal(cfg.bridgeBase, 'http://test-bridge')
            return result
        },
        status: async token => { calls.push('status'); assert.equal(token, batch.token); return { status: 'posted' } },
    })
    assert.deepEqual(calls, ['prepare', 'send', 'status'])
    assert.equal(outcome.outcome.status, 'posted')
})

test('an interrupted bridge response polls the cloud without inventing an outcome', async () => {
    const outcome = await submitBankPosting({
        request: {}, config: {},
        prepare: async () => ({ token: 'reserved', xml: '<frozen />' }),
        send: async () => { throw new Error('Connection interrupted') },
        status: async token => {
            assert.equal(token, 'reserved')
            return { status: 'uncertain' }
        },
    })
    assert.equal(outcome.outcome.status, 'uncertain')
})

test('failed reservation never sends vouchers and a lost acknowledgment requires recovery', async () => {
    let sent = 0
    const send = async () => { sent++; return { ok: true } }
    await assert.rejects(submitBankPosting({
        request: {}, config: {}, prepare: async () => { throw new Error('Stale revision') }, send,
    }), /Stale revision/)
    assert.equal(sent, 0)
    await assert.rejects(submitBankPosting({
        request: {}, config: {}, prepare: async () => ({ token: 'reserved', xml: '<frozen />' }), send,
        status: async () => { throw new Error('API offline') },
    }), /API offline/)
    assert.equal(sent, 1)
})


test('blank-detail review includes narration and balance, but not optional references or zero balances', async () => {
    const { blankBankDetails } = await import('../src/utils/bankStatement.js')
    assert.deepEqual(blankBankDetails({ narration: 'Payment', balance: '0.00', cheque_no: '' }), [])
    assert.deepEqual(blankBankDetails({ narration: ' \n ', balance: '100.00' }), ['narration'])
    assert.deepEqual(blankBankDetails({ narration: 'Payment', balance: null }), ['running balance'])
    assert.deepEqual(blankBankDetails({ narration: '', balance: '' }), ['narration', 'running balance'])
    assert.deepEqual(blankBankDetails({ narration: 'Added', balance: 0 }), [])
})
