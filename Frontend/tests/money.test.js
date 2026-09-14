import test from 'node:test'
import assert from 'node:assert/strict'
import { moneyCents, moneyText, positiveAmount } from '../src/utils/money.js'
import { bankPostingAmounts } from '../src/utils/bankPosting.js'
import { fmtINR } from '../src/utils.js'

test('API decimal strings retain paise through comparisons and Tally amounts', () => {
    const value = '900719925474099.11'
    assert.equal(moneyText(moneyCents(value)), value)
    assert.equal(moneyCents('900719925474099.12') - moneyCents(value), 1n)
    assert.equal(bankPostingAmounts(value, true).party, '-' + value)
    assert.ok(fmtINR(value).endsWith('.11'))
    assert.equal(moneyText(moneyCents('-0.01')), '-0.01')
    for (const invalid of ['NaN', 'Infinity', '1.001', 'abc', '']) {
        assert.equal(positiveAmount(invalid), false)
        assert.throws(() => bankPostingAmounts(invalid, true))
    }
})
