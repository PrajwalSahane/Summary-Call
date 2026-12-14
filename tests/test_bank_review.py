"""Bank review read/write contracts; database tests require a disposable URL."""
import asyncio
import importlib.util
import json
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException

from accounting import bank_review
from accounting.bank_api import BankFields, create_router
from pydantic import ValidationError


def test_bank_fields_reject_invalid_amounts_and_unknown_changes():
    for amount in ['NaN', 'Infinity', '-1', '0.001']:
        with pytest.raises(ValidationError): BankFields(amount=amount)
    with pytest.raises(ValidationError): BankFields(is_saved=2)
    with pytest.raises(ValidationError): BankFields(tally_synced=1)
    with pytest.raises(ValidationError): BankFields(tx_date='2026-02-30')
    assert str(BankFields(amount='123.45').amount) == '123.45'


def test_bank_verification_requires_an_unambiguous_debit_or_credit():
    row = {'tx_date': '2026-04-01', 'ledger': 'Supplier', 'tx_type': 'Journal', 'amount': 100}
    with pytest.raises(ValueError, match='Debit or Credit'):
        bank_review.verified_row(row)
    bank_review.verified_row({**row, 'tx_type': 'Payment'})
    bank_review.verified_row({**row, 'direction': 'Deposit'})


@pytest_asyncio.fixture
async def bank_db(monkeypatch, tmp_path):
    (tmp_path/'qa.csv').write_text('Synthetic source verified by test fixture')
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    import hashlib
    source_hash = hashlib.sha256((tmp_path/'qa.csv').read_bytes()).hexdigest()
    uri = os.environ.get('ACCOUNTING_TEST_DATABASE_URL')
    if not uri: pytest.skip('Disposable PostgreSQL URL not supplied')
    monkeypatch.setitem(sys.modules, 'dotenv', SimpleNamespace(load_dotenv=lambda *args, **kwargs: None))
    schema = 'bank_' + uuid.uuid4().hex
    admin = await asyncpg.connect(uri)
    await admin.execute(f'CREATE SCHEMA {schema}')
    pool = await asyncpg.create_pool(uri, min_size=1, max_size=8, server_settings={'search_path': schema})
    spec = importlib.util.spec_from_file_location('isolated_bank_db', Path(__file__).parents[1]/'Database/supabasedb.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._pool = pool
    try:
        await module.init_db()
        await bank_review.initialize(pool)
        await bank_review.initialize(pool)
        async with pool.acquire() as conn:
            await conn.execute("""INSERT INTO firms(id,name,invite_code) VALUES(1,'QA 1','QA1'),(2,'QA 2','QA2');
                INSERT INTO users(id,first_name,last_name,email,password,firm_id) VALUES(1,'QA','User','qa@example.invalid','unused',1);
                INSERT INTO companies(id,name,code,firm_id) VALUES(1,'QA 1','QA1',1),(2,'QA 2','QA2',2);
                INSERT INTO statements(id,company_id,file_name) VALUES(1,1,'qa.csv'),(2,2,'other.csv');
                INSERT INTO transactions(id,statement_id,company_id,firm_id,tx_date,narration,ledger,tx_type,direction,amount,balance,line_sort)
                    SELECT n,1,1,1,CASE WHEN n%2=0 THEN '02/04/2026' ELSE '2026-04-01' END,
                        'Entry '||n,'Supplier','Payment','Withdrawal',n,10000-(n*(n+1)/2),n FROM generate_series(1,120) n;
                INSERT INTO transactions(id,statement_id,company_id,firm_id,tx_date,ledger,amount)
                    VALUES(121,2,2,2,'2026-04-01','Other firm',20);""")
            await conn.execute("""INSERT INTO company_bank_accounts(id,company_id,label,account_identifier,currency,tally_ledger) VALUES(1,1,'QA Bank','QA-123','INR','QA Bank');
                UPDATE statements SET bank_account_id=1,bank_account_revision=1 WHERE id=1;
                INSERT INTO firm_bridges(id,firm_id,name,credential_digest,enrolled_by) VALUES('00000000-0000-0000-0000-000000000001',1,'QA bridge','synthetic',1);""")
            for table in ('firms', 'users', 'statements', 'transactions'):
                await conn.execute(f"SELECT setval(pg_get_serial_sequence('{table}','id'), (SELECT MAX(id) FROM {table}))")
            from AI.statement_math_validator import validate_and_autocorrect
            rows = [dict(row) for row in await conn.fetch('SELECT * FROM transactions WHERE statement_id=1 ORDER BY id')]
            report = validate_and_autocorrect(rows, {'opening_balance': 10000, 'closing_balance': 2740, 'transaction_count': 120})['report']
            assert report['status'] == 'PASSED OK'
            # This fixture represents an already source-reviewed statement; dedicated tests cover legacy unknowns.
            report['review'] = {'version':1,'revision':1,'source_sha256':source_hash,'issues':[], 'summary_fields':{}}
            await conn.execute('UPDATE statements SET validation_status=$1, validation_report_json=$2 WHERE id=1', report['status'], json.dumps(report, default=str))
        yield pool, module
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA {schema} CASCADE')
        await admin.close()


@pytest.mark.asyncio
async def test_paginated_review_filters_and_tenant_scope(bank_db):
    pool, module = bank_db
    async with pool.acquire() as conn:
        await conn.execute("UPDATE companies SET tally_company_name='Linked QA Company' WHERE id=1")
    assert (await module.get_statement_by_id_with_company(1, 1))['tally_company_name'] == 'Linked QA Company'
    assert await module.get_statement_by_id_with_company(1, 2) is None
    first = await bank_review.listing(pool, 1, 1)
    second = await bank_review.listing(pool, 1, 1, page=2)
    assert len(first['items']) == len(second['items']) == 50
    assert first['total'] == 120
    assert first['counts']['pending'] == 120
    assert first['counts']['debits'] == '7260'
    assert not set(r['id'] for r in first['items']) & set(r['id'] for r in second['items'])
    assert first['items'][0]['revision'] == 1
    assert [row['validation_index'] for row in first['items']] == list(range(50))
    assert [row['validation_index'] for row in second['items']] == list(range(50, 100))
    dated = await bank_review.listing(pool, 1, 1, date_from='2026-04-02', date_to='2026-04-02')
    assert dated['total'] == 60 and all(row['id'] % 2 == 0 for row in dated['items'])
    amount = await bank_review.listing(pool, 1, 1, amount_min=110, amount_max=120, ledger='SUPPLIER')
    assert amount['total'] == 11
    assert [row['validation_index'] for row in amount['items']] == list(range(109, 120))
    assert all(row['validation_index'] == row['id'] - 1 for row in dated['items'])
    assert (await bank_review.listing(pool, 1, 1, search='%'))['total'] == 0
    with pytest.raises(bank_review.ReviewConflict):
        await bank_review.listing(pool, 2, 1)
    clamped = await bank_review.listing(pool, 1, 1, page=100)
    assert clamped['page'] == 3 and len(clamped['items']) == 20


@pytest.mark.asyncio
async def test_atomic_bulk_edits_revisions_verification_and_audit(bank_db):
    pool, module = bank_db
    verified = await bank_review.mutate(pool, 1, 1, {1: 1, 2: 1}, {'is_saved': 1})
    assert all(row['is_saved'] == 1 and row['revision'] == 2 for row in verified['items'])
    changed = await bank_review.mutate(pool, 1, 1, {1: 2, 2: 2}, {'ledger': 'Rent'})
    assert all(row['is_saved'] == 0 and row['revision'] == 3 for row in changed['items'])
    with pytest.raises(bank_review.ReviewConflict):
        await bank_review.mutate(pool, 1, 1, {1: 3, 121: 1}, {'ledger': 'Wrong tenant'})
    with pytest.raises(bank_review.ReviewConflict):
        await bank_review.mutate(pool, 1, 1, {1: 2, 2: 3}, {'ledger': 'Stale'})
    with pytest.raises(bank_review.ReviewConflict):
        await bank_review.mutate(pool, 1, 1, {1: 3, 999: 1}, delete=True)
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT ledger FROM transactions WHERE id=1') == 'Rent'
        assert await conn.fetchval('SELECT COUNT(*) FROM bank_review_events') == 4
        assert await conn.fetchval('SELECT saved FROM statements WHERE id=1') == 0
    await bank_review.mutate(pool, 1, 1, {1: 3}, {'tx_type': 'Receipt'})
    row = (await module.get_transactions(1))[0]
    assert row['direction'] == 'Deposit'
    await module.mark_tally_sync(1, {'1': 'synthetic-remote'})
    # mark_tally_sync only marks verified rows; explicitly set posted to test immutable records.
    async with pool.acquire() as conn:
        await conn.execute('UPDATE transactions SET tally_synced=1 WHERE id=1')
    for changes in ({'ledger': 'Blocked'}, None):
        with pytest.raises(bank_review.ReviewConflict):
            await bank_review.mutate(pool, 1, 1, {1: 4}, changes, delete=changes is None)
    await bank_review.mutate(pool, 1, 1, {2: 3}, delete=True)
    async with pool.acquire() as conn:
        event = await conn.fetchval("SELECT details FROM bank_review_events WHERE transaction_id=2 AND action='deleted'")
        assert json.loads(event)['before']['ledger'] == 'Rent'
        assert await conn.fetchval('SELECT total FROM statements WHERE id=1') == 119


@pytest.mark.asyncio
async def test_concurrent_review_edits_have_one_winner(bank_db):
    pool, _ = bank_db
    attempts = await asyncio.gather(*[
        bank_review.mutate(pool, 1, 1, {1: 1}, {'ledger': ledger}) for ledger in ('First', 'Second')
    ], return_exceptions=True)
    assert sum(isinstance(value, bank_review.ReviewConflict) for value in attempts) == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT revision FROM transactions WHERE id=1') == 2
        assert await conn.fetchval('SELECT COUNT(*) FROM bank_review_events') == 1


@pytest.mark.asyncio
async def test_invalid_verification_rolls_back_entire_batch(bank_db):
    pool, _ = bank_db
    async with pool.acquire() as conn:
        await conn.execute("UPDATE transactions SET ledger='' WHERE id=2")
    with pytest.raises(ValueError, match='ledger'):
        await bank_review.mutate(pool, 1, 1, {1: 1, 2: 1}, {'is_saved': 1})
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM transactions WHERE is_saved=1') == 0
        assert await conn.fetchval('SELECT COUNT(*) FROM bank_review_events') == 0
        await conn.execute('UPDATE transactions SET math_mismatch_flag=1 WHERE id=1')
    with pytest.raises(ValueError, match='discrepancy'):
        await bank_review.mutate(pool, 1, 1, {1: 1}, {'is_saved': 1})


@pytest.mark.asyncio
async def test_review_http_contracts(bank_db):
    pool, _ = bank_db
    async def caller(authorization):
        if authorization != 'Bearer synthetic': raise HTTPException(401)
        return {'firm_id': 1, 'user_id': 1}
    async def owned(info, statement):
        if statement != 1: raise HTTPException(404)
    async def get_pool(): return pool
    app = FastAPI()
    app.include_router(create_router(caller, lambda info: info['firm_id'], owned, get_pool))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.get('/api/bank-review/1')).status_code == 401
        client.headers['Authorization'] = 'Bearer synthetic'
        assert (await client.get('/api/bank-review/2')).status_code == 404
        for query in ('page_size=1000', 'date_from=2026-05-01&date_to=2026-04-01', 'amount_min=20&amount_max=10'):
            assert (await client.get('/api/bank-review/1?' + query)).status_code == 422
        assert (await client.get('/api/bank-review/1?status=missing_details')).status_code == 200
        response = await client.patch('/api/bank-review/entries', json={'revisions': {'1': 1}, 'changes': {'ledger': 'Updated'}})
        assert response.status_code == 200 and response.json()['items'][0]['revision'] == 2
        response = await client.patch('/api/bank-review/entries', json={'revisions': {'1': 1}, 'changes': {'is_saved': 1}})
        assert response.status_code == 409
        response = await client.post('/api/bank-review/delete', json={'revisions': {'1': 2, '121': 1}})
        assert response.status_code == 409
        response = await client.patch('/api/bank-review/entries', json={'revisions': {'1': 2}, 'changes': {'amount': None}})
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_revalidation_cannot_overwrite_newer_edits_or_source_evidence(bank_db):
    pool, module = bank_db
    rows = await module.get_transactions(1)
    updates = [{'id': row['id'], 'revision': row['revision'], 'math_mismatch_flag': 0,
                'amount': 999, 'tx_type': 'Receipt', 'direction': 'Deposit'} for row in rows]
    kwargs = dict(bank_name='QA bank', account_no='0000', from_date='2026-04-01',
                  to_date='2026-04-30', raw_json={}, validation_report={}, tx_updates=updates,
                  expected_snapshot=bank_review.statement_snapshot(await module.get_statement_by_id_with_company(1, 1)))
    await bank_review.mutate(pool, 1, 1, {1: 1}, {'ledger': 'Latest ledger'})
    with pytest.raises(ValueError, match='changed during validation'):
        await module.apply_statement_revalidation(1, **kwargs)
    updates[0]['revision'] = 2
    kwargs['expected_snapshot'] = bank_review.statement_snapshot(await module.get_statement_by_id_with_company(1,1))
    await module.apply_statement_revalidation(1, **kwargs)
    row = (await module.get_transactions(1))[0]
    assert row['amount'] == '1' and row['tx_type'] == 'Payment' and row['direction'] == 'Withdrawal'
    assert row['ledger'] == 'Latest ledger'


@pytest.mark.asyncio
async def test_amount_edits_require_revalidation_before_verification(bank_db):
    pool, _ = bank_db
    with pytest.raises(ValueError, match='recheck balances'):
        await bank_review.mutate(pool, 1, 1, {1: 1}, {'amount': 500, 'is_saved': 1})
    result = await bank_review.mutate(pool, 1, 1, {1: 1}, {'amount': 500})
    assert result['items'][0]['is_saved'] == 0
    assert result['items'][0]['revision'] == 2
    with pytest.raises(bank_review.ValidationConflict):
        await bank_review.mutate(pool, 1, 1, {1: 2}, {'is_saved': 1})


@pytest.mark.asyncio
async def test_blank_details_counts_span_pages_and_clear_after_edit_or_verification(bank_db):
    pool, _ = bank_db
    async with pool.acquire() as conn:
        await conn.execute("UPDATE transactions SET narration=E' \n ' WHERE id=110")
        await conn.execute('UPDATE transactions SET balance=NULL WHERE id=120')
    first = await bank_review.listing(pool, 1, 1, page_size=25, search='Entry 1')
    assert first['counts']['missing_details'] == 2
    assert all(row['id'] not in (110, 120) for row in first['items'])
    missing = await bank_review.listing(pool, 1, 1, status='missing_details')
    assert [row['id'] for row in missing['items']] == [110, 120]
    assert [row['validation_index'] for row in missing['items']] == [109, 119]
    with pytest.raises(bank_review.ReviewConflict):
        await bank_review.listing(pool, 2, 1)
    await bank_review.mutate(pool, 1, 1, {110: 1}, {'narration': 'Source checked'})
    missing = await bank_review.listing(pool, 1, 1, status='missing_details')
    assert missing['total'] == missing['counts']['missing_details'] == 1
    # Verification alone no longer acknowledges blanks. An audited issue decision is required.
    with pytest.raises(bank_review.ValidationConflict):
        await bank_review.mutate(pool, 1, 1, {120: 1}, {'is_saved': 1})
    assert (await bank_review.listing(pool, 1, 1))['counts']['missing_details'] == 1
    async with pool.acquire() as conn:
        await conn.execute('UPDATE transactions SET tally_synced=1 WHERE id=120')
    assert (await bank_review.listing(pool, 1, 1))['counts']['missing_details'] == 0
