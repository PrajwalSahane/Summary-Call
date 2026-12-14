import test from 'node:test'
import assert from 'node:assert/strict'
import { masterXml } from '../src/utils/masterXml.js'
const base = { company:'QA Company', type:'LEDGER', action:'Create', name:'Supplier', parent:'Sundry Creditors', openingBalance:'' }
test('master names cannot inject XML elements', () => {
    const xml=masterXml({ ...base, name:'A & <LEDGER>"', state:'A & <State>' })
    assert.ok(xml.includes('A &amp; &lt;LEDGER&gt;&quot;'))
    assert.equal((xml.match(/<LEDGER /g)||[]).length,1)
    assert.ok(xml.includes('<LEDSTATENAME>A &amp; &lt;State&gt;</LEDSTATENAME>'))
})
test('editing uses the original master name and preserves unspecified opening balance', () => {
    const xml=masterXml({...base,action:'Alter',originalName:'Old Supplier',name:'New Supplier'})
    assert.ok(xml.includes('NAME="Old Supplier" ACTION="Alter"'))
    assert.ok(xml.includes('<NAME>New Supplier</NAME>'))
    assert.ok(!xml.includes('OPENINGBALANCE'))
})
test('bank ledger setup rejects inventory and requires an explicit company', () => {
    assert.throws(()=>masterXml({...base,type:'STOCKITEM'}), /Unsupported/)
    assert.throws(()=>masterXml({...base,company:''}), /Company/)
    assert.throws(()=>masterXml({...base,type:'UNIT'}), /Unsupported/)
})

import { bankPostingAmounts } from '../src/utils/bankPosting.js'
test('a rent payment debits expense and credits bank, following Tally payment XML', () => {
    assert.deepEqual(bankPostingAmounts(12000, true), {party:'-12000.00', bank:'12000.00', partyDebit:'Yes', bankDebit:'No'})
})
test('a customer receipt debits bank and credits customer', () => {
    assert.deepEqual(bankPostingAmounts(5000, false), {party:'5000.00', bank:'-5000.00', partyDebit:'No', bankDebit:'Yes'})
})

import { eligibleBankRows } from '../src/utils/bankPosting.js'
test('bank posting selects only verified rows that have not been posted', () => {
    const rows=[{id:1,verified:true},{id:2,verified:false},{id:3,verified:true,tally_synced:1},{id:4,verified:true,tally_pushed_at:'2026-04-01'}]
    assert.deepEqual(eligibleBankRows(rows).map(x=>x.id),[1])
    assert.equal(rows[1].verified,false)
})

test('master opening balance preserves paise above the JavaScript safe integer range', () => {
    assert.ok(masterXml({ ...base, openingBalance: '90071992547409.93' }).includes('<OPENINGBALANCE>90071992547409.93</OPENINGBALANCE>'))
    assert.throws(() => masterXml({ ...base, openingBalance: '1.005' }), /decimal|precision|amount|money/i)
})
