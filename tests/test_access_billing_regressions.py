"""Authentication, mapping and signed-payment boundaries; providers are never called."""
import asyncio
import importlib
import importlib.util
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import asyncpg
import httpx
import pytest
import pytest_asyncio

import security


@pytest_asyncio.fixture
async def api(monkeypatch):
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', '1')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused:unused@127.0.0.1:1/never-connect')
    monkeypatch.setenv('GOOGLE_API_KEY', 'synthetic-never-used')
    monkeypatch.setenv('APP_SECRET_KEY', 'synthetic-boundary-secret-' * 3)
    monkeypatch.setenv('APP_ENV', 'test')
    monkeypatch.setenv('RENDER', 'false')
    main = importlib.import_module('main')
    billing = main.billing_service
    user = dict(id=11, firm_id=7, email='qa@gmail.com', first_name='QA', last_name='User',
                role='admin', is_active=1, session_version=0, google_sub=None)
    monkeypatch.setattr(main.database, 'get_user_by_id', AsyncMock(side_effect=lambda _: dict(user)))
    monkeypatch.setattr(main.database, 'get_user_by_google_sub', AsyncMock(return_value=None))
    monkeypatch.setattr(main.database, 'get_user_by_email_only', AsyncMock(side_effect=lambda _: dict(user)))
    monkeypatch.setattr(main.database, 'link_google_sub', AsyncMock(return_value={'ok': True}))
    monkeypatch.setattr(main.database, 'consume_auth_attempt', AsyncMock(return_value=1))
    monkeypatch.setattr(main.database, 'get_firm', AsyncMock(return_value={'name': 'QA', 'invite_code': 'synthetic'}))
    monkeypatch.setattr(main, 'GOOGLE_CLIENT_ID', 'synthetic-client')
    claims = {'sub': 'google-original', 'email': user['email'], 'email_verified': True}
    monkeypatch.setattr(main.google_id_token, 'verify_oauth2_token', Mock(side_effect=lambda *_: dict(claims)))
    addon = {'code': 'tx_10k', 'name': 'Capacity', 'bonus_amount': 10000, 'price_inr': 999, 'eligible_plans': ['plus', 'pro']}
    plan = {'code': 'plus', 'name': 'Plus', 'limits': {'max_users': 2}, 'razorpay_plan_id': 'plan_plus', 'stripe_price_id': 'price_plus'}
    monkeypatch.setattr(main.database, 'get_subscription_addon', AsyncMock(return_value=addon))
    monkeypatch.setattr(main.database, 'get_subscription_plan', AsyncMock(return_value=plan))
    monkeypatch.setattr(main.database, 'get_firm_subscription', AsyncMock(return_value={'plan_code': 'plus', 'status': 'active'}))
    monkeypatch.setattr(main.database, 'list_subscription_plans', AsyncMock(return_value=[plan]))
    monkeypatch.setattr(main.database, 'list_subscription_addons', AsyncMock(return_value=[addon]))
    monkeypatch.setattr(billing, 'pool', AsyncMock(side_effect=AssertionError('Unexpected billing database call')))
    for key in ('RAZORPAY_KEY_ID', 'RAZORPAY_KEY_SECRET', 'RAZORPAY_WEBHOOK_SECRET'):
        monkeypatch.setattr(billing, key, 'synthetic-' + key)
    monkeypatch.setattr(billing, '_razorpay_client', Mock(side_effect=AssertionError('Unexpected provider request')))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
        yield SimpleNamespace(client=client, main=main, billing=billing, user=user, claims=claims, plan=plan, addon=addon)


def headers(api):
    return {'Authorization': 'Bearer ' + security.create_access_token(api.user['id'], api.user['email'])}


@pytest.mark.parametrize('route,helper', [('/api/dashboard/stats', 'get_dashboard_stats'), ('/api/statements', 'list_statements'), ('/api/tally/status', 'get_tally_config')])
async def test_private_lists_require_firm_and_ignore_requested_tenant(api, monkeypatch, route, helper):
    read = AsyncMock(return_value={})
    monkeypatch.setattr(api.main.database, helper, read)
    assert (await api.client.get(route)).status_code == 401
    assert (await api.client.get(route, headers={'Authorization': 'Bearer invalid'})).status_code == 401
    api.user['firm_id'] = None
    assert (await api.client.get(route, headers=headers(api))).status_code == 400
    read.assert_not_called()
    for firm in [7, 8]:
        api.user['firm_id'] = firm
        assert (await api.client.get(route + '?firm_id=99', headers=headers(api))).status_code == 200
        if helper == 'get_tally_config':
            assert read.await_args.args == (firm,)
        else:
            assert read.await_args.kwargs['firm_id'] == firm


async def test_tally_report_and_disconnect_always_bind_caller_firm(api, monkeypatch):
    report, disconnect = AsyncMock(), AsyncMock()
    monkeypatch.setattr(api.main.database, 'record_tally_connect', report)
    monkeypatch.setattr(api.main.database, 'update_tally_config', disconnect)
    monkeypatch.setattr(api.main.database, 'get_tally_config', AsyncMock(return_value={'host': 'localhost', 'port': 9000}))
    assert (await api.client.post('/api/tally/connect/report', json={})).status_code == 401
    assert (await api.client.post('/api/tally/disconnect')).status_code == 401
    report.assert_not_called()
    disconnect.assert_not_called()
    body = {'firm_id': 99, 'bridge_url': 'http://127.0.0.1:17412', 'tally_url': 'http://127.0.0.1:9000', 'connected': True}
    assert (await api.client.post('/api/tally/connect/report', json=body, headers=headers(api))).status_code == 200
    assert report.await_args.kwargs['firm_id'] == 7
    assert (await api.client.post('/api/tally/disconnect', headers=headers(api))).status_code == 200
    disconnect.assert_awaited_once_with(7, 'localhost', 9000, connected=0)


async def test_manual_create_accepts_values_together_and_rejects_unsafe_requests(api, monkeypatch):
    monkeypatch.setattr(api.main.database, 'statement_firm_id', AsyncMock(return_value=7))
    create = AsyncMock(return_value={'id': 21, 'revision': 1, 'sl_no': 3, 'is_saved': 0})
    monkeypatch.setattr(api.main.database, 'insert_manual_transaction', create)
    endpoint = '/api/statements/4/transactions'
    values = {'tx_date': '2026-04-06', 'narration': 'Manual payment', 'amount': '12.50', 'ledger': 'Office', 'tx_type': 'Payment', 'direction': 'Withdrawal'}
    for body in [{'values': dict(values, amount='bad')}, {'values': dict(values, tx_date='invalid')}, {'values': values, 'verify': True}]:
        assert (await api.client.post(endpoint, headers=headers(api), json=body)).status_code == 422
    create.assert_not_called()
    request_key = str(uuid.uuid4())
    response = await api.client.post(endpoint, headers=headers(api), json={'values': values, 'request_key': request_key})
    assert response.status_code == 200 and response.json()['id'] == 21
    create.assert_awaited_once_with(4, after_tx_id=None, values=values, user_id=11, expected_firm_id=7, request_key=request_key)
    create.reset_mock()
    monkeypatch.setattr(api.main.database, 'statement_firm_id', AsyncMock(return_value=8))
    assert (await api.client.post(endpoint, headers=headers(api), json={'values': values})).status_code == 403
    create.assert_not_called()


@pytest.mark.parametrize('claim_value', [None, False, 'true'])
async def test_google_requires_explicit_verified_claim(api, claim_value):
    api.claims['email_verified'] = claim_value
    response = await api.client.post('/api/auth/google', json={'id_token': 'synthetic'})
    assert response.status_code == 400
    api.main.database.link_google_sub.assert_not_called()


async def test_google_email_fallback_cannot_replace_linked_subject(api):
    api.user['google_sub'] = 'another-google-account'
    response = await api.client.post('/api/auth/google', json={'id_token': 'synthetic'})
    assert response.status_code == 401
    api.main.database.link_google_sub.assert_not_called()


async def test_google_email_link_requires_authoritative_domain(api):
    api.claims['email'] = api.user['email'] = 'qa@third-party.invalid'
    assert (await api.client.post('/api/auth/google', json={'id_token': 'synthetic'})).status_code == 403
    api.main.database.link_google_sub.assert_not_called()
    api.claims['hd'] = 'third-party.invalid'
    assert (await api.client.post('/api/auth/google', json={'id_token': 'synthetic'})).status_code == 200
    api.main.database.link_google_sub.assert_awaited_once_with(11, 'google-original')


async def test_google_does_not_link_suspended_account(api):
    api.user['is_active'] = 0
    assert (await api.client.post('/api/auth/google', json={'id_token': 'synthetic'})).status_code == 403
    api.main.database.link_google_sub.assert_not_called()


@pytest.mark.parametrize('route', ['/api/billing/checkout/stripe', '/api/billing/portal/stripe', '/api/billing/webhooks/stripe'])
async def test_stripe_routes_disabled_without_mutations(api, route):
    response = await api.client.post(route, headers=headers(api), json={'plan_code': 'plus'})
    assert response.status_code == 410
    api.billing.pool.assert_not_called()


async def test_razorpay_requires_admin_and_one_product(api, monkeypatch):
    checkout = AsyncMock(return_value={'subscription_id': 'sub_test'})
    monkeypatch.setattr(api.billing, 'create_razorpay_checkout', checkout)
    endpoint = '/api/billing/checkout/razorpay'
    assert (await api.client.post(endpoint, headers=headers(api), json={'plan_code': 'plus', 'addon': 'tx_10k'})).status_code == 400
    api.user['role'] = 'tax_professional'
    assert (await api.client.post(endpoint, headers=headers(api), json={'plan_code': 'plus'})).status_code == 403
    checkout.assert_not_called()
    api.user['role'] = 'admin'
    assert (await api.client.post(endpoint, headers={**headers(api), 'Idempotency-Key': 'request-qa'}, json={'plan_code': 'plus', 'firm_id': 99})).status_code == 200
    assert checkout.await_args.kwargs['firm_id'] == 7
    assert checkout.await_args.kwargs['user_id'] == 11
    assert checkout.await_args.kwargs['request_key'] == 'request-qa'


async def test_invalid_signature_never_persists(api, monkeypatch):
    pool = AsyncMock()
    monkeypatch.setattr(api.billing, 'pool', pool)
    response = await api.client.post('/api/billing/webhooks/razorpay', content=b'{}', headers={'X-Razorpay-Signature': 'invalid', 'X-Razorpay-Event-Id': 'evt'})
    assert response.status_code == 400
    pool.assert_not_called()


async def test_catalog_checkout_readiness_gate(api, monkeypatch):
    monkeypatch.delenv('BILLING_CHECKOUT_ENABLED', raising=False)
    plan = (await api.client.get('/api/billing/plans')).json()[0]
    assert not plan['stripe_available'] and not plan['razorpay_available']
    monkeypatch.setenv('BILLING_CHECKOUT_ENABLED', '1')
    plan = (await api.client.get('/api/billing/plans')).json()[0]
    assert not plan['stripe_available'] and plan['razorpay_available']
    monkeypatch.setattr(api.billing, 'RAZORPAY_WEBHOOK_SECRET', '')
    plan = (await api.client.get('/api/billing/plans')).json()[0]
    assert not plan['razorpay_available']


@pytest.mark.parametrize('method,path', [('post', '/api/entity-ledger/save'), ('patch', '/api/entity-ledger')])
async def test_entity_ledger_validates_names_before_writing(api, monkeypatch, method, path):
    monkeypatch.setattr(api.main.database, 'company_firm_id', AsyncMock(return_value=7))
    create, update = AsyncMock(), AsyncMock(return_value=True)
    monkeypatch.setattr(api.main.database, 'upsert_entity_ledger_mapping', create)
    monkeypatch.setattr(api.main.database, 'update_entity_ledger_mapping', update)
    request = getattr(api.client, method)
    for field, value in [('entity_name', '   '), ('ledger_name', ''), ('ledger_name', 'x' * 513)]:
        body = {'company_id': 10, 'entity_name': 'Party', 'ledger_name': 'Ledger', field: value}
        assert (await request(path, headers=headers(api), json=body)).status_code == 422
    create.assert_not_called()
    update.assert_not_called()
    assert (await request(path, headers=headers(api), json={'company_id': 10, 'entity_name': ' Party ', 'ledger_name': ' Ledger '})).status_code == 200
    (create if method == 'post' else update).assert_awaited_once_with(10, 'Party', 'Ledger')


@pytest.mark.skipif(not os.environ.get('ACCOUNTING_TEST_DATABASE_URL'), reason='Disposable PostgreSQL URL not supplied')
async def test_atomic_team_seats_google_links_and_manual_entries(monkeypatch):
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', '1')
    uri = os.environ['ACCOUNTING_TEST_DATABASE_URL']
    schema = 'access_qa_' + uuid.uuid4().hex
    admin = await asyncpg.connect(uri)
    pool = None
    try:
        await admin.execute(f'CREATE SCHEMA {schema}')
        pool = await asyncpg.create_pool(uri, min_size=1, max_size=4, server_settings={'search_path': schema})
        spec = importlib.util.spec_from_file_location('isolated_access_db', Path(__file__).parents[1] / 'Database/supabasedb.py')
        database = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(database)
        database._pool = pool
        await database.init_db()
        async with pool.acquire() as conn:
            await conn.execute("UPDATE subscription_plans SET limits=jsonb_set(limits,'{max_users}','2') WHERE code='free'")
            firm = await conn.fetchval("INSERT INTO firms(name,invite_code) VALUES('Seat QA','SEATQA') RETURNING id")
            owner = await conn.fetchval("INSERT INTO users(first_name,last_name,email,password,role,firm_id) VALUES('QA','Owner','owner@example.test','','admin',$1) RETURNING id", firm)
        results = await asyncio.gather(*[
            database.create_user('QA', 'Member', f'join-{n}@example.test', '', '', 'tax_professional', firm, google_sub=f'join-{n}')
            for n in range(8)
        ])
        assert sum(result.get('ok') is True for result in results) == 1
        assert sum('seat limit' in result.get('error', '') for result in results) == 7
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT COUNT(*) FROM users WHERE firm_id=$1', firm) == 2
        links = await asyncio.gather(*[database.link_google_sub(owner, f'owner-google-{n}') for n in range(2)])
        assert sum(result.get('ok') is True for result in links) == 1
        assert sum('error' in result for result in links) == 1
        async with pool.acquire() as conn:
            await conn.execute('UPDATE users SET is_active=0 WHERE id=$1', owner)
        assert 'error' in await database.link_google_sub(owner, 'owner-google-0')
        await database.update_user_access(owner, is_active=1)
        async with pool.acquire() as conn:
            other_firm = await conn.fetchval("INSERT INTO firms(name,invite_code) VALUES('Other QA','OTHERQA') RETURNING id")
            await conn.execute("UPDATE tally_config SET host='legacy-private-host',connected=1 WHERE id=1")
        assert (await database.get_tally_config(firm))['host'] == 'localhost'
        await database.record_tally_connect(firm_id=firm, bridge_url='http://qa-bridge:17412',
            tally_url='http://qa-tally:9010', last_ping_ms=12, companies_seen=3, connected=1)
        assert (await database.get_tally_config(firm))['host'] == 'qa-tally'
        from accounting import bank_review
        await bank_review.initialize(pool)
        async with pool.acquire() as conn:
            manual_company = await conn.fetchval("INSERT INTO companies(name,code,firm_id) VALUES('Manual QA','MANUALQA',$1) RETURNING id", firm)
            manual_statement = await conn.fetchval("INSERT INTO statements(company_id,file_name) VALUES($1,'manual.csv') RETURNING id", manual_company)
        values = {'tx_date': '2026-04-06', 'amount': '12.50', 'balance': '87.50', 'ledger': 'Office',
                  'tx_type': 'Payment', 'direction': 'Deposit', 'narration': 'Manual payment'}
        request_key = str(uuid.uuid4())
        created = await database.insert_manual_transaction(manual_statement, values=values, user_id=owner, expected_firm_id=firm, request_key=request_key)
        assert created['amount'] == '12.50' and created['balance'] == '87.50'
        assert created['direction'] == 'Withdrawal' and created['is_saved'] == 0 and created['math_mismatch_flag'] == 1
        assert created['revision'] == 1 and created['sl_no'] == 1
        retries = await asyncio.gather(*[
            database.insert_manual_transaction(manual_statement, values=values, user_id=owner,
                expected_firm_id=firm, request_key=request_key) for _ in range(8)
        ])
        assert all(retry['id'] == created['id'] and retry['revision'] == 1 for retry in retries)
        with pytest.raises(ValueError, match='different values'):
            await database.insert_manual_transaction(manual_statement, values=dict(values, amount='13.00'), request_key=request_key)
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT COUNT(*) FROM bank_review_events WHERE action='created' AND transaction_id=$1", created['id']) == 1
            assert await conn.fetchval('SELECT total FROM statements WHERE id=$1', manual_statement) == 1
        for kwargs in [{'values': dict(values, is_saved=1)}, {'values': values, 'expected_firm_id': other_firm}, {'values': values, 'after_tx_id': -123}]:
            with pytest.raises(ValueError):
                await database.insert_manual_transaction(manual_statement, **kwargs)
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT COUNT(*) FROM transactions WHERE statement_id=$1', manual_statement) == 1
            await conn.execute("UPDATE transactions SET posting_batch_id='pending-qa' WHERE id=$1", created['id'])
        with pytest.raises(ValueError, match='pending posting'):
            await database.insert_manual_transaction(manual_statement, values=values)
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT COUNT(*) FROM transactions WHERE statement_id=$1', manual_statement) == 1
        assert (await database.get_tally_config(other_firm))['connected'] == 0
        await database.update_tally_config(other_firm, 'other-host', 9000, connected=0)
        assert (await database.get_tally_config(firm))['connected'] == 1
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT host FROM tally_config WHERE id=1') == 'legacy-private-host'
            await conn.execute("UPDATE users SET role='tax_professional' WHERE id=$1", owner)
            legacy_company = await conn.fetchval("INSERT INTO companies(name,code) VALUES('Legacy retained source','10000') RETURNING id")
            legacy_statement = await conn.fetchval("INSERT INTO statements(company_id,file_name,raw_json) VALUES($1,'retained.csv','original source evidence') RETURNING id", legacy_company)
            legacy_transaction = await conn.fetchval("INSERT INTO transactions(company_id,statement_id,amount,narration) VALUES($1,$2,100,'Retained history') RETURNING id", legacy_company, legacy_statement)
        await database.init_db()
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT role FROM users WHERE id=$1', owner) == 'tax_professional'
            assert await conn.fetchval('SELECT name FROM companies WHERE id=$1', legacy_company) == 'Legacy retained source'
            assert await conn.fetchval('SELECT raw_json FROM statements WHERE id=$1', legacy_statement) == 'original source evidence'
            assert await conn.fetchval('SELECT amount FROM transactions WHERE id=$1', legacy_transaction) == 100
        assert (await database.get_tally_config(firm))['host'] == 'qa-tally'
    finally:
        if pool:
            await pool.close()
        await admin.execute(f'DROP SCHEMA IF EXISTS {schema} CASCADE')
        await admin.close()
