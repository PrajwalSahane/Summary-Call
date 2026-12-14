import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from accounting import bank_review, bank_posting
from AI.statement_math_validator import validate_and_autocorrect
from test_bank_review import bank_db as bank_db
from test_bank_posting import prepare, verified, accepted
from test_auth_api import auth_api as auth_api


@pytest.mark.parametrize('status,report,code', [
    ('PASSED OK', {'status': 'PASSED OK'}, 'validation_required'),
    ('STALE', {'status': 'PASSED OK', 'validator_version': 2}, 'validation_required'),
    ('FAILED', {'status': 'FAILED', 'validator_version': 2}, 'validation_failed'),
    ('PARTIAL', {'status': 'PARTIAL', 'validator_version': 2, 'checks': {'transaction_count': {'ok': False}}}, 'validation_failed'),
])
@pytest.mark.asyncio
async def test_stale_failed_outdated_reports_block_verification_and_posting(bank_db, status, report, code):
    pool, _ = bank_db
    revisions = await verified(pool)
    async with pool.acquire() as conn:
        await conn.execute('UPDATE statements SET validation_status=$1,validation_report_json=$2 WHERE id=1', status, json.dumps(report))
    for operation in (bank_review.mutate(pool, 1, 1, {2: 1}, {'is_saved': 1}), prepare(pool, revisions)):
        with pytest.raises(bank_review.ValidationConflict) as raised:
            await operation
        assert raised.value.detail['code'] == code
    assert await bank_posting.pending(pool, 1, 1) == []


@pytest.mark.asyncio
async def test_partial_unknown_evidence_blocks_new_posting_but_not_existing_recovery(bank_db):
    pool, _ = bank_db
    batch = await prepare(pool, await verified(pool))
    report = validate_and_autocorrect([{'Amount': 1, 'Type': 'Withdrawal'}])['report']
    assert report['status'] == 'PARTIAL'
    async with pool.acquire() as conn:
        await conn.execute('UPDATE statements SET validation_status=$1,validation_report_json=$2 WHERE id=1', report['status'], json.dumps(report))
    with pytest.raises(bank_review.ValidationConflict):
        await verified(pool)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE statements SET validation_status='STALE' WHERE id=1")
    assert (await bank_posting.finish(pool, 1, 1, 1, batch['token'], accepted(), bridge_id='00000000-0000-0000-0000-000000000001'))['status'] == 'posted'


@pytest.mark.asyncio
@pytest.mark.parametrize('patch', [{'amount': 5}, {'balance': 5}, {'tx_type': 'Receipt'}, {'tx_date': '2026-04-03'}, None])
async def test_financial_edit_or_deletion_invalidates_statement_atomically(bank_db, patch):
    pool, module = bank_db
    await bank_review.mutate(pool, 1, 1, {1: 1}, patch, delete=patch is None)
    stmt = await module.get_statement_by_id_with_company(1, 1)
    assert stmt['validation_status'] == 'STALE'
    with pytest.raises(bank_review.ValidationConflict):
        await bank_review.mutate(pool, 1, 1, {2: 1}, {'is_saved': 1})


@pytest.mark.asyncio
async def test_manual_insert_invalidates_validation_and_retry_is_idempotent(bank_db):
    pool, module = bank_db
    row = await module.insert_manual_transaction(1, request_key='new-row-attempt', values={'amount': '5.00', 'tx_type': 'Payment', 'tx_date': '2026-04-01'}, expected_firm_id=1, user_id=1)
    assert (await module.get_statement_by_id_with_company(1, 1))['validation_status'] == 'STALE'
    again = await module.insert_manual_transaction(1, request_key='new-row-attempt', values={'amount': '5.00', 'tx_type': 'Payment', 'tx_date': '2026-04-01'}, expected_firm_id=1, user_id=1)
    assert row['id'] == again['id']
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM transactions WHERE statement_id=1') == 121


async def recheck_kwargs(module):
    stmt = await module.get_statement_by_id_with_company(1, 1)
    rows = await module.get_transactions(1)
    report = validate_and_autocorrect(rows, {'opening_balance': 10000, 'closing_balance': 2740, 'transaction_count': 120})['report']
    return dict(bank_name=stmt['bank_name'], account_no=stmt['account_no'], from_date=stmt['from_date'],
        to_date=stmt['to_date'], raw_json={}, validation_report=report,
        tx_updates=[{'id': row['id'], 'revision': row['revision'], 'math_mismatch_flag': 0} for row in rows],
        expected_snapshot=bank_review.statement_snapshot(stmt))


@pytest.mark.asyncio
async def test_concurrent_rechecks_cannot_overwrite_summary_snapshot(bank_db):
    pool, module = bank_db
    kwargs = await recheck_kwargs(module)
    results = await asyncio.gather(*[module.apply_statement_revalidation(1, **{**kwargs, 'account_no': account})
                                   for account in ('first', 'second')], return_exceptions=True)
    assert sum(isinstance(result, ValueError) for result in results) == 1
    assert 'changed during validation' in str(next(result for result in results if isinstance(result, ValueError)))


@pytest.mark.asyncio
async def test_count_correction_requires_reason_preserves_source_and_audits(auth_api, bank_db, monkeypatch):
    client, main, _ = auth_api
    pool, module = bank_db
    monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'firm_id': 1, 'user_id': 1}))
    for name in ('get_statement_by_id_for_firm', 'get_transactions', 'apply_statement_revalidation'):
        monkeypatch.setattr(main.database, name, getattr(module, name))
    response = await client.post('/api/statements/1/revalidate', json={'transaction_count': 119})
    assert response.status_code == 422
    response = await client.post('/api/statements/1/revalidate', json={'transaction_count': 119, 'count_change_reason': 'Checked printed count'})
    assert response.status_code == 200
    assert response.json()['validation']['status'] == 'FAILED'
    with pytest.raises(bank_review.ValidationConflict):
        await bank_review.mutate(pool, 1, 1, {1: 1}, {'is_saved': 1})
    response = await client.post('/api/statements/1/revalidate', json={'transaction_count': None, 'count_change_reason': 'PDF has no printed count'})
    report = response.json()['validation']
    assert report['checks']['transaction_count']['ok'] is None
    assert report['source_summary']['transaction_count'] == 120
    async with pool.acquire() as conn:
        events = await conn.fetch("SELECT details,transaction_id FROM bank_review_events WHERE action='summary_updated' ORDER BY id")
        assert len(events) == 2 and all(event['transaction_id'] is None for event in events)
        assert json.loads(events[-1]['details'])['reason'] == 'PDF has no printed count'


@pytest.mark.asyncio
async def test_summary_clear_requires_audited_source_review_and_revision(auth_api,bank_db,monkeypatch):
    client, main, _ = auth_api
    pool,module = bank_db
    monkeypatch.setattr(main,'_get_caller_info',AsyncMock(return_value={'firm_id':1,'user_id':1}))
    for name in ('get_statement_by_id_for_firm','get_transactions','apply_statement_revalidation'):
        monkeypatch.setattr(main.database,name,getattr(module,name))
    result = await client.post('/api/statements/1/revalidate',json={'closing_balance':None,'expected_review_revision':1})
    assert result.status_code == 422
    result = await client.post('/api/statements/1/revalidate',json={'closing_balance':None,'summary_change_reason':'Checked source; this total was not printed','expected_review_revision':1})
    assert result.status_code == 200,result.text
    report = result.json()['validation']
    assert report['extracted_summary']['closing_balance'] is None
    assert str(report['source_summary']['closing_balance']) == '2740'
    assert report['review']['summary_fields']['closing_balance']['origin'] == 'reviewer'
    assert not report['review']['permission_to_post']
    assert any(i['fields']==['closing_balance'] and i['state']=='open' for i in report['review']['issues'])
    stale = await client.post('/api/statements/1/revalidate',json={'closing_balance':2740,'expected_review_revision':1})
    assert stale.status_code == 409
    async with pool.acquire() as conn:
        events = await conn.fetch("SELECT details FROM bank_review_events WHERE action='summary_updated'")
        assert len(events)==1
        assert json.loads(events[0]['details'])['reason'] == 'Checked source; this total was not printed'
