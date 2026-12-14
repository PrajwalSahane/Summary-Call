"""Billing boundaries against a disposable PostgreSQL database; no live providers."""
import asyncio
import hashlib
import hmac
import importlib
import json
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from fastapi import HTTPException

from accounting import entitlements as ent, processing


def statement(name='Payment', amount=10):
    return {'bank_name': 'Bank', 'account_no': '1234', 'from_date': '2026-04-01', 'to_date': '2026-04-30',
            'file_name': name + '.csv', 'raw_json': {}, 'transactions': [{'Date': '2026-04-01',
            'Description': name, 'Type': 'Payment', 'Withdrawal': amount, 'Amount': amount, 'Balance': 1000-amount}]}


async def paid(conn, *, code='plus', start=None, end=None):
    now = datetime.now(timezone.utc)
    await conn.execute("INSERT INTO firm_subscriptions(firm_id,plan_code,status,provider,external_subscription_id) VALUES(7,$1,'active','razorpay','sub_qa') ON CONFLICT(firm_id) DO UPDATE SET plan_code=EXCLUDED.plan_code,external_subscription_id='sub_qa'", code)
    return await conn.fetchval('''INSERT INTO billing_periods(firm_id,subscription_id,payment_id,plan_code,starts_at,ends_at)
        VALUES(7,'sub_qa',$1,$2,$3,$4) RETURNING id''', str(uuid.uuid4()), code, start or now-timedelta(days=1), end or now+timedelta(days=364))


async def consume(pool, identities):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ent.consume(conn, 7, identities)


async def test_concurrent_last_unit_and_duplicate_retries(billing_db):
    db = billing_db
    await consume(db.pool, [str(i) for i in range(99)])
    results = await asyncio.gather(*[consume(db.pool, [f'last-{i}']) for i in range(8)], return_exceptions=True)
    assert sum(result is None for result in results) == 1
    assert sum(isinstance(result, ent.QuotaExceeded) for result in results) == 7
    await consume(db.pool, ['0'])
    async with db.pool.acquire() as conn:
        assert (await ent.status(conn, 7))['used_units'] == 100


async def test_bank_rollback_hold_release_and_no_leakage(billing_db):
    db = billing_db
    await consume(db.pool, [str(i) for i in range(99)])
    job, _ = await ent.admit(db.pool, 7, 11, 10, 'batch-request', 'fingerprint', 'bank')
    payload = [statement('A'), statement('B')]
    result = await ent.finish(db.pool, job['id'], payload, processing.persist)
    assert result['status'] == 'held' and 'result' not in result
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM statements') == 0
        assert await conn.fetchval('SELECT COUNT(*) FROM transactions') == 0
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_usage') == 99
        await paid(conn)
    released = await ent.finish(db.pool, job['id'], None, processing.persist, release_user=11)
    assert released['status'] == 'complete'
    assert len(released['result']) == 2
    replay = await ent.finish(db.pool, job['id'], None, processing.persist, release_user=11)
    assert replay == released
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_usage') == 101


async def test_period_expiry_preserves_lifetime_usage_and_expires_addons(billing_db):
    db = billing_db
    await consume(db.pool, ['free-unit'])
    async with db.pool.acquire() as conn:
        period = await paid(conn)
        await conn.execute('INSERT INTO billing_grants(firm_id,period_id,payment_id,units) VALUES(7,$1,\'addon\',10000)', period)
    await consume(db.pool, ['paid-unit'])
    async with db.pool.acquire() as conn:
        current = await ent.status(conn, 7)
        assert current['used_units'] == 1 and current['effective_limit'] == 20000
        await conn.execute("UPDATE billing_periods SET starts_at=NOW()-INTERVAL '366 days',ends_at=NOW()-INTERVAL '1 day'")
        current = await ent.status(conn, 7)
        assert current['plan_code'] == 'free' and current['used_units'] == 2 and current['addon_units'] == 0


async def test_auth_idempotency_limits_and_expiry(billing_db):
    db = billing_db
    with pytest.raises(HTTPException) as exc:
        await ent.admit(db.pool, 7, 12, 10, 'auth-request', 'f', 'bank')
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        await ent.admit(db.pool, 7, 11, 20, 'auth-request', 'f', 'bank')
    assert exc.value.status_code == 404
    job, fresh = await ent.admit(db.pool, 7, 11, 10, 'auth-request', 'f', 'bank')
    assert fresh
    repeated, fresh = await ent.admit(db.pool, 7, 11, 10, 'auth-request', 'f', 'bank')
    assert not fresh and repeated['id'] == job['id']
    with pytest.raises(HTTPException) as exc:
        await ent.admit(db.pool, 7, 11, 10, 'auth-request', 'changed', 'bank')
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        await ent.admit(db.pool, 7, 11, 10, 'another-request', 'f', 'bank')
    assert exc.value.status_code == 429
    async with db.pool.acquire() as conn:
        await conn.execute("UPDATE billing_jobs SET state='held',expires_at=NOW()-INTERVAL '1 minute',payload='{\"secret\":true}'")
    await ent.maintenance(db.pool)
    async with db.pool.acquire() as conn:
        row = await conn.fetchrow('SELECT * FROM billing_jobs')
        assert row['state'] == 'expired' and row['payload'] is None


async def test_max_still_has_operational_limits(billing_db, monkeypatch):
    async with billing_db.pool.acquire() as conn:
        await paid(conn, code='max')
    monkeypatch.setenv('BILLING_PAID_PAGES', '2')
    with pytest.raises(HTTPException) as exc:
        await ent.admit(billing_db.pool, 7, 11, 10, 'max-request', 'f', 'bank', pages=3)
    assert exc.value.status_code == 429


async def test_migrations_repeat_without_overwriting_catalogue(billing_db):
    async with billing_db.pool.acquire() as conn:
        await conn.execute("UPDATE subscription_plans SET price_inr=1500 WHERE code='plus'")
        await conn.execute("UPDATE subscription_plans SET limits=jsonb_set(limits,'{units_limit}','12345') WHERE code='plus'")
    await billing_db.database.init_db()
    async with billing_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT price_inr FROM subscription_plans WHERE code='plus'") == 1500
        assert await conn.fetchval("SELECT (limits->>'units_limit')::int FROM subscription_plans WHERE code='plus'") == 12345
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_migrations') == 6


@pytest.mark.parametrize('migration_recorded', [False, True])
async def test_startup_repairs_legacy_plan_limits_without_resetting_evidence(billing_db, migration_recorded):
    db = billing_db
    await consume(db.pool, ['free-before-migration'])
    async with db.pool.acquire() as conn:
        period = await paid(conn)
        await conn.execute("INSERT INTO billing_grants(firm_id,period_id,payment_id,units) VALUES(7,$1,'preserved-addon',10000)", period)
    await consume(db.pool, ['paid-before-migration'])
    async with db.pool.acquire() as conn:
        evidence = {table: await conn.fetch(f'SELECT * FROM {table} ORDER BY id')
                    for table in ('billing_usage', 'billing_periods', 'billing_grants')}
        if not migration_recorded:
            await conn.execute("DELETE FROM billing_migrations WHERE version='005'")
        for code, limits in {'free': {'transactions_limit': 100},
                             'plus': {'statements_per_year': 10, 'custom_flag': True},
                             'pro': None, 'max': []}.items():
            await conn.execute('UPDATE subscription_plans SET limits=$2::jsonb WHERE code=$1', code, json.dumps(limits))
        await conn.execute("UPDATE subscription_plans SET price_inr=1500,razorpay_plan_id='plan_preserved' WHERE code='plus'")
        with pytest.raises(HTTPException) as exc:
            await ent.status(conn, 7)
        assert exc.value.status_code == 503
        assert exc.value.detail['message'] == 'Billing migration required'

    await db.database.init_db()
    await db.database.init_db()
    async with db.pool.acquire() as conn:
        for code in ent.PLAN_DEFAULTS:
            row = await conn.fetchrow('SELECT * FROM subscription_plans WHERE code=$1', code)
            expected = ent.plan_limits(code)
            if code == 'plus':
                expected['custom_flag'] = True
                assert row['price_inr'] == 1500 and row['razorpay_plan_id'] == 'plan_preserved'
            assert ent.json_value(row['limits']) == expected
        for table, before in evidence.items():
            assert await conn.fetch(f'SELECT * FROM {table} ORDER BY id') == before
        current = await ent.status(conn, 7)
        assert current['used_units'] == 1 and current['effective_limit'] == 20000
        assert (await ent.status(conn, 8))['effective_limit'] == 100
        assert await conn.fetchval("SELECT COUNT(*) FROM billing_migrations WHERE version='005'") == 1
        assert await conn.fetchval("SELECT COUNT(*) FROM billing_audit WHERE action='plan_catalogue_repaired'") == 4


async def test_missing_plan_is_seeded_with_current_units_after_migrations(billing_db):
    async with billing_db.pool.acquire() as conn:
        await conn.execute("DELETE FROM subscription_plans WHERE code='max'")
    await billing_db.database.init_db()
    async with billing_db.pool.acquire() as conn:
        limits = await conn.fetchval("SELECT limits FROM subscription_plans WHERE code='max'")
        assert ent.json_value(limits) == ent.plan_limits('max')


async def test_startup_upgrades_previously_recorded_billing_schema(billing_db):

    db = billing_db
    await consume(db.pool, ['preserved-usage'])
    async with db.pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO billing_jobs(id,firm_id,company_id,user_id,request_key,
                fingerprint,kind,state,pages,reserved_bytes,payload)
            VALUES('00000000-0000-0000-0000-000000000004',7,10,11,'legacy-key','legacy-fingerprint',
                'bank','held',1,1024,'{"private":"evidence"}');
            DELETE FROM billing_migrations WHERE version='004';
            ALTER TABLE billing_changes DROP COLUMN checked_at, DROP COLUMN attempts;
            ALTER TABLE billing_jobs DROP COLUMN progress, DROP COLUMN stage, DROP COLUMN source_bytes;
            DROP TABLE billing_payment_guards;
        """)
    await db.service.worker_once()
    async with db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT error_type FROM operation_status WHERE name='subscription_changes'")== 'UndefinedColumnError'

    await db.database.init_db()
    await db.service.worker_once()
    async with db.pool.acquire() as conn:
        job = await conn.fetchrow("SELECT * FROM billing_jobs WHERE id='00000000-0000-0000-0000-000000000004'")
        assert job['state'] == 'held'
        assert job['source_bytes'] == job['reserved_bytes'] == 1024
        assert ent.json_value(job['payload']) == {'private': 'evidence'}
        assert job['progress'] == 0 and job['stage'] == ''
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_usage') == 1
        assert await conn.fetchval("SELECT relrowsecurity FROM pg_class WHERE oid='billing_payment_guards'::regclass")
        await conn.execute("UPDATE billing_jobs SET source_bytes=512,progress=42,stage='Saved' WHERE id='00000000-0000-0000-0000-000000000004'")
        await conn.execute("INSERT INTO billing_payment_guards VALUES('preserved-payment',TRUE)")
        await conn.execute("DELETE FROM billing_migrations WHERE version='004'")
    await db.database.init_db()
    async with db.pool.acquire() as conn:
        job = await conn.fetchrow("SELECT * FROM billing_jobs WHERE id='00000000-0000-0000-0000-000000000004'")
        assert (job['source_bytes'], job['progress'], job['stage']) == (512, 42, 'Saved')
        assert await conn.fetchval("SELECT frozen FROM billing_payment_guards WHERE payment_id='preserved-payment'")


async def test_webhook_is_durable_deduplicated_and_activation_grants_nothing(billing_db, monkeypatch):
    service = billing_db.service
    monkeypatch.setattr(service, 'RAZORPAY_WEBHOOK_SECRET', 'test-secret')
    body = json.dumps({'event': 'subscription.activated', 'payload': {'subscription': {'entity': {'id': 'sub_qa'}}}}).encode()
    signature = hmac.new(b'test-secret', body, hashlib.sha256).hexdigest()
    with pytest.raises(ValueError):
        await service.handle_razorpay_webhook(body, 'invalid', 'event-1')
    await service.handle_razorpay_webhook(body, signature, 'event-1')
    await service.handle_razorpay_webhook(body, signature, 'event-1')
    async with billing_db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_webhooks') == 1
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_periods') == 0


async def test_addon_binding_amount_and_duplicate_fulfillment(billing_db, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    db = billing_db
    order = {'id': 'order_qa', 'status': 'paid', 'amount': 99900, 'amount_paid': 99900, 'currency': 'INR'}
    monkeypatch.setattr(db.service, '_razorpay_client', lambda: SimpleNamespace(order=SimpleNamespace(fetch=Mock(return_value=order))))
    async with db.pool.acquire() as conn:
        period = await paid(conn)
        await conn.execute("INSERT INTO billing_checkouts(id,firm_id,user_id,request_key,fingerprint,product,amount,provider_id,period_id) VALUES('intent',7,11,'request','f','tx_10k',99900,'order_qa',$1)", period)
        intent = await conn.fetchrow("SELECT * FROM billing_checkouts WHERE id='intent'")
        payment = {'id': 'pay_qa', 'order_id': 'order_qa', 'status': 'captured', 'amount': 99900, 'currency': 'INR'}
        for overrides in ({'amount': 1}, {'currency': 'USD'}, {'order_id': 'foreign'}, {'status': 'authorized'}):
            with pytest.raises(ValueError):
                async with conn.transaction():
                    await ent.lock(conn, 7)
                    await db.service.settle_payment(conn, intent, dict(payment, **overrides))
        async with conn.transaction():
            await ent.lock(conn, 7)
            await db.service.settle_payment(conn, intent, payment)
            await db.service.settle_payment(conn, intent, payment)
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_grants') == 1


@pytest.mark.parametrize('remote', [
    {'period': 'monthly', 'interval': 1, 'item': {'currency': 'INR', 'amount': 149900}},
    {'period': 'yearly', 'interval': 1, 'item': {'currency': 'USD', 'amount': 149900}},
    {'period': 'yearly', 'interval': 1, 'item': {'currency': 'INR', 'amount': 100}},
])
def test_remote_plan_validation(remote, monkeypatch):
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', '1')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused:unused@127.0.0.1:1/never')
    service = importlib.import_module('billing_service')
    with pytest.raises(ValueError):
        service.validate_plan(remote, 149900)


async def test_bank_batch_all_or_nothing_and_changed_rows_are_billable(billing_db):
    db = billing_db
    await consume(db.pool, [str(i) for i in range(99)])
    job, _ = await ent.admit(db.pool, 7, 11, 10, 'bank-batch', 'f', 'bank')
    def statement(amount):
        return {'bank_name': 'Bank', 'account_no': '1234', 'from_date': '2026-04-01', 'to_date': '2026-04-30',
                'file_name': 'bank.csv', 'raw_json': {}, 'transactions': [{'Date': '2026-04-01', 'Description': 'Payment', 'Type': 'Payment', 'Withdrawal': amount, 'Amount': amount, 'Balance': 1000-amount}]}
    held = await ent.finish(db.pool, job['id'], [statement(10), statement(20)], processing.persist)
    assert held['status'] == 'held' and held['required_units'] == 2
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM statements') == 0
        assert await conn.fetchval('SELECT COUNT(*) FROM transactions') == 0
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_usage') == 99


async def test_revoked_member_cannot_complete_or_release_extraction(billing_db):
    db = billing_db
    job, _ = await ent.admit(db.pool, 7, 11, 10, 'suspend-job', 'f', 'bank')
    async with db.pool.acquire() as conn:
        await conn.execute('UPDATE users SET is_active=0 WHERE id=11')
    with pytest.raises(HTTPException) as exc:
        await ent.finish(db.pool, job['id'], [statement()], processing.persist)
    assert exc.value.status_code == 403
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM statements') == 0


async def test_usage_is_immutable_and_billing_tables_use_rls(billing_db):
    await consume(billing_db.pool, ['retained'])
    async with billing_db.pool.acquire() as conn:
        with pytest.raises(asyncpg.RaiseError):
            await conn.execute('DELETE FROM billing_usage')
        assert await conn.fetchval("SELECT bool_and(relrowsecurity) FROM pg_class WHERE relnamespace=current_schema()::regnamespace AND relname IN ('billing_jobs','billing_usage','billing_receipts')")


async def test_checkout_concurrency_and_ambiguous_timeout(billing_db, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    service = billing_db.service
    monkeypatch.setenv('BILLING_CHECKOUT_ENABLED', '1')
    monkeypatch.setenv('RAZORPAY_PLAN_ID_PLUS', 'plan_qa')
    for name in ('RAZORPAY_KEY_ID', 'RAZORPAY_KEY_SECRET', 'RAZORPAY_WEBHOOK_SECRET'):
        monkeypatch.setattr(service, name, 'synthetic')
    create = Mock(side_effect=TimeoutError('Synthetic ambiguous failure'))
    client = SimpleNamespace(plan=SimpleNamespace(fetch=Mock(return_value={'period': 'yearly', 'interval': 1, 'item': {'currency': 'INR', 'amount': 149900}})), subscription=SimpleNamespace(create=create))
    monkeypatch.setattr(service, '_razorpay_client', lambda: client)
    results = await asyncio.gather(*[
        service.create_razorpay_checkout(firm_id=7, user_id=11, request_key=f'checkout-{i}', plan_code='plus') for i in range(4)
    ], return_exceptions=True)
    assert create.call_count == 1
    assert sum(isinstance(result, TimeoutError) for result in results) == 1
    assert sum(isinstance(result, HTTPException) and result.status_code == 409 for result in results) == 3
    async with billing_db.pool.acquire() as conn:
        row = await conn.fetchrow('SELECT * FROM billing_checkouts')
        assert row['state'] == 'uncertain' and row['firm_id'] == 7 and row['amount'] == 149900
        assert set(create.call_args.args[0]['notes']) == {'billing_intent'}


async def test_verified_invoice_settlement_and_reversal(billing_db, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    db, now = billing_db, datetime.now(timezone.utc)
    invoice_data = {'id': 'inv_qa', 'payment_id': 'pay_qa', 'subscription_id': 'sub_qa', 'status': 'paid',
                    'billing_start': int((now-timedelta(days=1)).timestamp()), 'billing_end': int((now+timedelta(days=364)).timestamp())}
    payment = {'id': 'pay_qa', 'status': 'captured', 'amount': 149900, 'currency': 'INR', 'invoice_id': 'inv_qa'}
    client = SimpleNamespace(invoice=SimpleNamespace(fetch=Mock(return_value=invoice_data)), payment=SimpleNamespace(fetch=Mock(return_value=dict(payment, amount_refunded=149900))))
    monkeypatch.setattr(db.service, '_razorpay_client', lambda: client)
    async with db.pool.acquire() as conn:
        await conn.execute("INSERT INTO billing_checkouts(id,firm_id,user_id,request_key,fingerprint,product,amount,provider_id,provider_plan) VALUES('paid-intent',7,11,'payment-request','f','plus',149900,'sub_qa','plan_qa')")
        intent = await conn.fetchrow("SELECT * FROM billing_checkouts WHERE id='paid-intent'")
        subscription = {'id': 'sub_qa', 'plan_id': 'plan_qa'}
        async with conn.transaction():
            await ent.lock(conn, 7)
            await db.service.settle_payment(conn, intent, payment, subscription)
            await db.service.settle_payment(conn, intent, payment, subscription)
        assert (await ent.status(conn, 7))['plan_code'] == 'plus'
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_periods') == 1
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_receipts') == 1
        async with conn.transaction():
            await db.service.process_event(conn, {'event': 'refund.processed', 'payload': {'refund': {'entity': {'payment_id': 'pay_qa'}}}})
        assert (await ent.status(conn, 7))['plan_code'] == 'free'
        with pytest.raises(ValueError, match='frozen'):
            async with conn.transaction():
                await db.service.settle_payment(conn, intent, payment, subscription)


async def test_expiry_suspends_excess_seats_and_invalidates_sessions(billing_db):
    async with billing_db.pool.acquire() as conn:
        period = await paid(conn)
        await conn.execute("INSERT INTO users(id,first_name,last_name,email,password,role,firm_id) VALUES(13,'QA','Member','member@example.test','','tax_professional',7)")
        await conn.execute("UPDATE billing_periods SET starts_at=NOW()-INTERVAL '366 days',ends_at=NOW()-INTERVAL '1 day' WHERE id=$1", period)
    member = await billing_db.database.get_user_by_id(13)
    assert member['is_active'] == 0 and member['session_version'] == 1
    assert (await billing_db.database.get_user_by_id(11))['is_active'] == 1


@pytest.mark.parametrize('method,expected', [('card', 'scheduled'), ('upi', 'authorization_required')])
async def test_renewal_changes_use_correct_provider_workflow(billing_db, monkeypatch, method, expected):
    from types import SimpleNamespace
    from unittest.mock import Mock
    db = billing_db
    async with db.pool.acquire() as conn:
        await paid(conn)
    monkeypatch.setenv('RAZORPAY_PLAN_ID_PRO', 'plan_pro')
    client = SimpleNamespace(invoice=SimpleNamespace(all=Mock(return_value={'items': [{'payment_id': 'paid'}]})),
        payment=SimpleNamespace(fetch=Mock(return_value={'method': method})),
        plan=SimpleNamespace(fetch=Mock(return_value={'period': 'yearly', 'interval': 1, 'item': {'amount': 499900, 'currency': 'INR'}})),
        subscription=SimpleNamespace(edit=Mock(), cancel=Mock()))
    monkeypatch.setattr(db.service, '_razorpay_client', lambda: client)
    result = await db.service.change_plan(7, 11, 'pro', [11])
    assert result['state'] == expected
    if method == 'card':
        assert client.subscription.edit.call_args.args[1]['schedule_change_at'] == 'cycle_end'
        client.subscription.cancel.assert_not_called()
    else:
        assert client.subscription.cancel.call_args.args[1] == {'cancel_at_cycle_end': 1}
        client.subscription.edit.assert_not_called()


async def test_held_results_are_private_through_api_and_release_reuses_extraction(billing_db, monkeypatch):
    import httpx
    import security
    monkeypatch.setenv('GOOGLE_API_KEY', 'synthetic-unused')
    monkeypatch.setenv('APP_SECRET_KEY', 'synthetic-billing-api-secret-' * 3)
    monkeypatch.setenv('APP_ENV', 'test')
    main = importlib.import_module('main')
    db = billing_db
    await consume(db.pool, [str(i) for i in range(99)])
    job, _ = await ent.admit(db.pool, 7, 11, 10, 'private-api', 'f', 'bank')
    data = [statement('PRIVATE-A'), statement('PRIVATE-B')]
    assert (await ent.finish(db.pool, job['id'], data, processing.persist))['status'] == 'held'
    headers = {'Authorization': 'Bearer ' + security.create_access_token(11, 'billing@example.test', session_id='00000000-0000-0000-0000-000000000011')}
    other = {'Authorization': 'Bearer ' + security.create_access_token(12, 'other@example.test',session_id='00000000-0000-0000-0000-000000000012')}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
        for path in ('/api/billing/status', '/api/billing/jobs/' + job['id'], '/api/statements?company_id=10'):
            response = await client.get(path, headers=headers)
            assert response.status_code == 200
            assert 'PRIVATE-A' not in response.text and 'confidential' not in response.text
        assert (await client.get('/api/billing/jobs/' + job['id'], headers=other)).status_code == 404
        assert (await client.post('/api/billing/jobs/' + job['id'] + '/release', headers=other)).status_code == 404
        async with db.pool.acquire() as conn:
            await paid(conn)
        response = await client.post('/api/billing/jobs/' + job['id'] + '/release', headers=headers)
        assert response.status_code == 200 and response.json()['status'] == 'complete'
        documents = await client.get('/api/statements?company_id=10', headers=headers)
        assert len(documents.json()['items']) == 2


async def test_scheduled_card_renewal_uses_new_product_only_after_verified_payment(billing_db, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    db = billing_db
    now = datetime.now(timezone.utc)
    start = int((now-timedelta(seconds=10)).timestamp())
    invoice_data = {'payment_id': 'renewal-pay', 'subscription_id': 'sub_qa', 'status': 'paid', 'billing_start': start, 'billing_end': start+365*86400}
    monkeypatch.setenv('RAZORPAY_PLAN_ID_PRO', 'plan_pro')
    monkeypatch.setattr(db.service, '_razorpay_client', lambda: SimpleNamespace(invoice=SimpleNamespace(fetch=Mock(return_value=invoice_data))))
    async with db.pool.acquire() as conn:
        await paid(conn, start=now-timedelta(days=366), end=now-timedelta(seconds=20))
        await conn.execute("INSERT INTO billing_checkouts(id,firm_id,user_id,request_key,fingerprint,product,amount,provider_id,provider_plan) VALUES('renewal-intent',7,11,'renewal-request','f','plus',149900,'sub_qa','plan_plus')")
        await conn.execute("INSERT INTO billing_changes(firm_id,subscription_id,target_plan,retained_members,effective_at,state) VALUES(7,'sub_qa','pro',ARRAY[11],$1,'scheduled')", now-timedelta(seconds=20))
        assert (await ent.status(conn, 7))['plan_code'] == 'free'
        intent = await conn.fetchrow("SELECT * FROM billing_checkouts WHERE id='renewal-intent'")
        payment = {'id': 'renewal-pay', 'status': 'captured', 'currency': 'INR', 'amount': 499900, 'invoice_id': 'renewal-invoice'}
        async with conn.transaction():
            await ent.lock(conn, 7)
            await db.service.settle_payment(conn, intent, payment, {'id': 'sub_qa', 'plan_id': 'plan_pro'})
        assert (await ent.status(conn, 7))['plan_code'] == 'pro'
        assert await conn.fetchval('SELECT state FROM billing_changes') == 'applied'
        assert await conn.fetchval("SELECT amount FROM billing_receipts WHERE payment_id='renewal-pay'") == 499900


async def test_processing_rollback_switch_blocks_new_units_but_preserves_existing_usage(billing_db, monkeypatch):
    await consume(billing_db.pool, ['already-paid'])
    monkeypatch.setenv('BILLING_PROCESSING_ENABLED', '0')
    await consume(billing_db.pool, ['already-paid'])
    with pytest.raises(HTTPException) as exc:
        await consume(billing_db.pool, ['new-unit'])
    assert exc.value.status_code == 503
    async with billing_db.pool.acquire() as conn:
        assert (await ent.status(conn, 7))['used_units'] == 1


async def test_bank_deletion_and_reupload_preserve_consumed_usage(billing_db):
    db = billing_db
    job, _ = await ent.admit(db.pool, 7, 11, 10, 'original-bank', 'same-source', 'bank')
    result = await ent.finish(db.pool, job['id'], [statement()], processing.persist)
    assert result['status'] == 'complete'
    await db.database.delete_statement(result['result'][0]['id'])
    async with db.pool.acquire() as conn:
        assert (await ent.status(conn, 7))['used_units'] == 1
    job, _ = await ent.admit(db.pool, 7, 11, 10, 'reuploaded-bank', 'same-source', 'bank')
    result = await ent.finish(db.pool, job['id'], [statement()], processing.persist)
    assert result['status'] == 'complete'
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM transactions') == 2
        assert await conn.fetchval('SELECT COUNT(*) FROM transactions t JOIN statements s ON s.id=t.statement_id WHERE s.deleted_at IS NULL') == 1
        assert (await ent.status(conn, 7))['used_units'] == 1
