"""Posting protocol tests use synthetic data and an explicitly disposable database."""
import asyncio
from decimal import Decimal
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from accounting import bank_posting, bank_review
from accounting.bank_api import create_router
from test_bank_review import bank_db as bank_db


def voucher_xml(ids=(1,), *, company='QA Company'):
    root = ET.Element('ENVELOPE')
    ET.SubElement(ET.SubElement(root, 'STATICVARIABLES'), 'SVCURRENTCOMPANY').text = company
    for tx_id in ids:
        remote_id = f'pvs-stmt1-tx{tx_id}'
        voucher = ET.SubElement(root, 'VOUCHER', ACTION='Create', VCHTYPE='Payment', REMOTEID=remote_id)
        for key, value in {'GUID': remote_id, 'REMOTEID': remote_id,
            'DATE': '20260402' if tx_id % 2 == 0 else '20260401',
            'NARRATION': f'Entry {tx_id}', 'VOUCHERTYPENAME': 'Payment', 'PARTYLEDGERNAME': 'Supplier'}.items():
            ET.SubElement(voucher, key).text = value
        for ledger, amount in [('Supplier', -tx_id), ('QA Bank', tx_id)]:
            entry = ET.SubElement(voucher, 'ALLLEDGERENTRIES.LIST')
            ET.SubElement(entry, 'LEDGERNAME').text = ledger
            ET.SubElement(entry, 'ISDEEMEDPOSITIVE').text = 'Yes' if amount < 0 else 'No'
            ET.SubElement(entry, 'AMOUNT').text = f'{Decimal(amount):.2f}'
    return ET.tostring(root, encoding='unicode')


async def verified(pool, ids=(1,)):
    async with pool.acquire() as conn:
        await conn.execute("UPDATE companies SET tally_company_name='QA Company' WHERE id=1")
    changed = await bank_review.mutate(pool, 1, 1, {key: 1 for key in ids}, {'is_saved': 1})
    return {row['id']: row['revision'] for row in changed['items']}


async def prepare(pool, revisions, **kwargs):
    return await bank_posting.prepare(pool, 1, 1, 1, revisions,
        kwargs.get('company', 'QA Company'), 'http://127.0.0.1:9000')


def accepted(count=1):
    return {'ok': True, 'data': {'diagnostics': {'created': count, 'errors': 0}}}


@pytest.mark.asyncio
async def test_bank_claim_freezes_evidence_and_protects_edits(bank_db):
    pool, _ = bank_db
    revisions = await verified(pool)
    batch = await prepare(pool, revisions)
    from accounting.tally_xml import build_tally_xml
    async with pool.acquire() as conn:
        rows = [dict(row) for row in await conn.fetch('SELECT * FROM transactions WHERE id=1')]
    expected = build_tally_xml(rows, parts='vouchers_only', tally_company='QA Company', bank_ledger='QA Bank')
    assert batch['xml'] == expected['xml']
    bank_posting.validate_xml(batch['xml'], 'QA Company', 1, rows)
    assert batch['company'] == 'QA Company'
    assert batch['tally_url'] == 'http://127.0.0.1:9000'
    assert batch['transaction_ids'] == [1]
    listed = await bank_review.listing(pool, 1, 1)
    claimed = listed['items'][0]
    assert claimed['posting_batch_id'] == batch['token']
    assert listed['counts']['posting'] == 1
    assert listed['counts']['matching_verified'] == 0
    for action in ({'patch': {'ledger': 'Changed'}}, {'delete': True}):
        with pytest.raises(bank_review.ReviewConflict, match='pending posting'):
            await bank_review.mutate(pool, 1, 1, {1: claimed['revision']}, **action)
    assert (await bank_posting.pending(pool, 1, 1))[0] == batch
    assert await bank_posting.pending(pool, 2, 1) == []
    with pytest.raises(bank_posting.PostingConflict):
        await bank_posting.finish(pool, 2, 1, 1, batch['token'], accepted(), bridge_id='00000000-0000-0000-0000-000000000001')


@pytest.mark.asyncio
async def test_bank_claim_requires_owned_unchanged_verified_rows(bank_db):
    pool, _ = bank_db
    revisions = await verified(pool)
    with pytest.raises(bank_posting.PostingConflict, match='linked'):
        await prepare(pool, revisions, company='Another Company')
    for invalid in ({1: 1}, {2: 1}, {1: 2, 121: 1}):
        with pytest.raises(bank_posting.PostingConflict):
            await prepare(pool, invalid)
    assert await bank_posting.pending(pool, 1, 1) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('url', ['http://', 'http://localhost:0', 'http://localhost:bad', 'file:///tmp/tally'])
async def test_invalid_tally_url_never_reserves_a_batch(bank_db, url):
    pool, _ = bank_db
    revisions = await verified(pool)
    with pytest.raises(ValueError, match='HTTP server URL'):
        await bank_posting.prepare(pool, 1, 1, 1, revisions, 'QA Company', url)
    assert await bank_posting.pending(pool, 1, 1) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('old,new', [
    ('<DATE>20260401</DATE>', '<DATE>20260402</DATE>'),
    ('<AMOUNT>-1.00</AMOUNT>', '<AMOUNT>-1.001</AMOUNT>'),
    ('<AMOUNT>1.00</AMOUNT>', '<AMOUNT>-1.00</AMOUNT>'),
    ('<LEDGERNAME>Supplier</LEDGERNAME>', '<LEDGERNAME>Changed</LEDGERNAME>'),
    ('ACTION="Create"', 'ACTION="Alter"'),
    ('<NARRATION>Entry 1</NARRATION>', '<NARRATION>Changed</NARRATION>'),
    ('<GUID>pvs-stmt1-tx1</GUID>', '<GUID>other-id</GUID>'),
    ('<VOUCHERTYPENAME>Payment</VOUCHERTYPENAME>', '<VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>'),
])
async def test_bank_xml_must_match_the_verified_record(bank_db, old, new):
    pool, _ = bank_db
    from accounting.tally_xml import build_tally_xml
    async with pool.acquire() as conn:
        rows = [dict(row) for row in await conn.fetch('SELECT * FROM transactions WHERE id=1')]
    xml = build_tally_xml(rows, parts='vouchers_only', tally_company='QA Company', bank_ledger='QA Bank')['xml']
    with pytest.raises(ValueError):
        bank_posting.validate_xml(xml.replace(old, new), 'QA Company', 1, rows)
    assert await bank_posting.pending(pool, 1, 1) == []


@pytest.mark.asyncio
async def test_only_one_simultaneous_bank_claim_wins(bank_db):
    pool, _ = bank_db
    revisions = await verified(pool, (1, 2))
    results = await asyncio.wait_for(asyncio.gather(prepare(pool, revisions), prepare(pool, revisions),
        return_exceptions=True), timeout=5)
    assert sum(isinstance(result, bank_posting.PostingConflict) for result in results) == 1
    assert len(await bank_posting.pending(pool, 1, 1)) == 1


@pytest.mark.asyncio
async def test_claim_and_review_edit_cannot_both_succeed(bank_db):
    pool, _ = bank_db
    revisions = await verified(pool)
    results = await asyncio.wait_for(asyncio.gather(prepare(pool, revisions),
        bank_review.mutate(pool, 1, 1, revisions, {'ledger': 'Changed'}), return_exceptions=True), timeout=5)
    assert sum(isinstance(result, (bank_posting.PostingConflict, bank_review.ReviewConflict)) for result in results) == 1


@pytest.mark.asyncio
async def test_partial_unknown_and_malformed_results_stay_locked_until_acceptance(bank_db):
    pool, _ = bank_db
    batch = await prepare(pool, await verified(pool, (1, 2)))
    for result in (accepted(1), {'ok': True, 'data': []}, {'ok': False},
        {'ok': False, 'data': {'not_sent': True, 'diagnostics': {'created': 0}}}):
        outcome = await bank_posting.finish(pool, 1, 1, 1, batch['token'], result, bridge_id='00000000-0000-0000-0000-000000000001')
        assert outcome['status'] == 'uncertain'
        assert (await bank_review.listing(pool, 1, 1))['counts']['posting'] == 2
    recovered = await bank_posting.finish(pool, 1, 1, 1, batch['token'], accepted(2), bridge_id='00000000-0000-0000-0000-000000000001')
    assert recovered['status'] == 'posted'
    assert 'xml' not in recovered
    assert await bank_posting.pending(pool, 1, 1) == []
    listing = await bank_review.listing(pool, 1, 1)
    assert listing['counts']['posted'] == 2 and listing['counts']['posting'] == 0
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT tally_remote_id FROM transactions WHERE id=1') == 'pvs-stmt1-tx1'
        count = await conn.fetchval('SELECT COUNT(*) FROM bank_review_events')
    assert (await bank_posting.finish(pool, 1, 1, 1, batch['token'], {'ok': False}, bridge_id='00000000-0000-0000-0000-000000000001'))['status'] == 'posted'
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM bank_review_events') == count
    with pytest.raises(bank_review.ReviewConflict, match='Posted'):
        row = listing['items'][0]
        await bank_review.mutate(pool, 1, 1, {1: row['revision']}, {'ledger': 'Changed'})


@pytest.mark.asyncio
async def test_definitely_unsent_bank_batch_can_be_retried_with_current_revisions(bank_db):
    pool, _ = bank_db
    batch = await prepare(pool, await verified(pool))
    result = {'ok': False, 'data': {'not_sent': True, 'diagnostics': {'created': 0}}}
    outcome = await bank_posting.finish(pool, 1, 1, 1, batch['token'], result, bridge_id='00000000-0000-0000-0000-000000000001')
    assert outcome['status'] == 'not_sent'
    row = (await bank_review.listing(pool, 1, 1))['items'][0]
    assert row['posting_batch_id'] is None and row['is_saved'] == 1
    retry = await prepare(pool, {1: row['revision']})
    assert retry['token'] != batch['token']


@pytest.mark.asyncio
async def test_completed_bank_batch_updates_statement_counts_and_only_its_firm_telemetry(bank_db):
    pool, _ = bank_db
    async with pool.acquire() as conn:
        await conn.execute("UPDATE transactions SET tally_synced=1 WHERE id=3")
        await conn.execute("INSERT INTO firm_tally_config(firm_id,host,last_sync) VALUES(2,'other-host','2000-01-01Z')")
    batch = await prepare(pool, await verified(pool, (1, 2)))
    await bank_posting.finish(pool, 1, 1, 1, batch['token'], accepted(2), bridge_id='00000000-0000-0000-0000-000000000001')
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT synced FROM statements WHERE id=1') == 3
        own = await conn.fetchrow('SELECT * FROM firm_tally_config WHERE firm_id=1')
        assert own['last_sync'] is not None and own['host'] == '127.0.0.1' and own['port'] == 9000
        other = await conn.fetchrow('SELECT * FROM firm_tally_config WHERE firm_id=2')
        assert other['host'] == 'other-host' and other['last_sync'].year == 2000
    await bank_posting.finish(pool, 1, 1, 1, batch['token'], accepted(2), bridge_id='00000000-0000-0000-0000-000000000001')
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT last_sync FROM firm_tally_config WHERE firm_id=1') == own['last_sync']


@pytest.mark.asyncio
@pytest.mark.parametrize('result', [
    {'ok': False, 'data': {'not_sent': True, 'diagnostics': {'created': 0, 'altered': 1}}},
    {'ok': False, 'data': {'not_sent': True, 'diagnostics': {'created': False}}},
    {'ok': True, 'data': {'ok': False, 'diagnostics': {'created': 1}}},
    {'ok': True, 'data': {'not_sent': True, 'diagnostics': {'created': 1}}},
    {'ok': True, 'data': {'error': 'Tally error', 'diagnostics': {'created': 1}}},
    {'ok': True, 'data': {'diagnostics': {'created': True}}},
    {'ok': True, 'data': {'diagnostics': {'created': 1, 'error_tag': 'Unbalanced voucher'}}},
])
async def test_contradictory_bridge_evidence_cannot_unlock_bank_records(bank_db, result):
    pool, _ = bank_db
    batch = await prepare(pool, await verified(pool))
    outcome = await bank_posting.finish(pool, 1, 1, 1, batch['token'], result, bridge_id='00000000-0000-0000-0000-000000000001')
    assert outcome['status'] == 'uncertain'
    assert (await bank_review.listing(pool, 1, 1))['counts']['posting'] == 1


@pytest.mark.asyncio
async def test_bank_posting_http_contracts_reject_unauthorized_access(bank_db):
    pool, _ = bank_db
    revisions = await verified(pool)
    async def caller(token):
        if token != 'Bearer test': raise HTTPException(401, 'Authentication required')
        return {'firm_id': 1, 'user_id': 1}
    async def owned(info, statement):
        if statement != 1: raise HTTPException(403, 'Statement belongs to another firm')
    async def get_pool(): return pool
    app = FastAPI()
    app.include_router(create_router(caller, lambda info: info['firm_id'], owned, get_pool))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        headers = {'Authorization': 'Bearer test'}
        body = {'revisions': revisions, 'company': 'QA Company', 'tally_url': 'http://127.0.0.1:9000'}
        assert (await client.post('/api/bank-review/1/posting/prepare', json=body)).status_code == 401
        assert (await client.post('/api/bank-review/2/posting/prepare', headers=headers, json=body)).status_code == 403
        response = await client.post('/api/bank-review/1/posting/prepare', headers=headers, json=body)
        assert response.status_code == 200
        token = response.json()['token']
        pending = await client.get('/api/bank-review/1/posting/pending', headers=headers)
        assert pending.json()['items'][0]['token'] == token
        response = await client.post(f'/api/bank-review/1/posting/{token}/result', headers=headers, json={'result': accepted()})
        assert response.status_code == 410
        assert (await bank_posting.pending(pool,1,1))[0]['status'] == 'posting'
