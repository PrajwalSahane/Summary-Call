from unittest.mock import AsyncMock

import pytest

from test_auth_api import auth_api as auth_api
from test_bank_review import bank_db as bank_db


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [
    {'first_name': '   '}, {'first_name': 'a' * 101}, {'firm_name': '   '},
    {'email': 'not-an-email'}, {'email': 'Name <a@example.com>'},
    {'mobile': '1' * 33}, {'firm_name': None}, {'invite_code': 'JOINME'},
])
async def test_invalid_registration_never_writes(auth_api, monkeypatch, change):
    client, main, _ = auth_api
    create = AsyncMock(return_value={'ok': True, 'firm': {'invite_code': 'CODE'}})
    monkeypatch.setattr(main.database, 'create_user', create)
    # Old registration creates the firm before checking the user fields.
    monkeypatch.setattr(main.database, 'create_firm', AsyncMock(return_value={'id': 9, 'invite_code': 'CODE'}), raising=False)
    payload = dict(first_name='QA', last_name='', email='qa@example.test', mobile='', password='synthetic-password', firm_name='QA Firm')
    response = await client.post('/api/auth/register', json={**payload, **change})
    assert response.status_code == 422
    create.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('google_sub', [None, 'synthetic-google-id'])
async def test_new_firm_rolls_back_on_duplicate_email(bank_db, google_sub):
    pool, module = bank_db
    async with pool.acquire() as conn:
        before = await conn.fetchval('SELECT COUNT(*) FROM firms')
    result = await module.create_user('QA', '', 'qa@example.invalid', '', '', 'admin', new_firm_name='Must roll back', google_sub=google_sub)
    assert 'error' in result
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM firms') == before


@pytest.mark.asyncio
@pytest.mark.parametrize('google_sub', [None, 'synthetic-google-new'])
async def test_new_firm_and_admin_commit_together(bank_db, google_sub):
    pool, module = bank_db
    result = await module.create_user('New', '', 'new@example.test', '', '', 'tax_professional',
                                      new_firm_name='New firm', google_sub=google_sub)
    assert result['ok']
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT role,firm_id FROM users WHERE email=$1', 'new@example.test')
        assert row['role'] == 'admin'
        assert row['firm_id'] == result['firm']['id']


@pytest.mark.asyncio
async def test_registration_queues_canonical_identity_without_an_account(auth_api, monkeypatch):
    client, main, _ = auth_api
    create = AsyncMock(return_value={'ok': True, 'firm': {'invite_code': 'CODE'}})
    monkeypatch.setattr(main.database, 'create_user', create)
    response = await client.post('/api/auth/register', json=dict(first_name=' QA ', last_name=' User ', email=' Mixed@Example.test ', mobile=' 123 ', password='synthetic-password', firm_name=' QA Firm '))
    assert response.status_code == 202
    create.assert_not_called()
    async with (await main.accounting_pool()).acquire() as conn:
        from accounting.entitlements import json_value
        pending=await conn.fetchrow("SELECT email,payload FROM auth_challenges WHERE email='mixed@example.test'")
        assert pending and json_value(pending['payload'])['firm_name']=='QA Firm'


@pytest.mark.asyncio
async def test_google_new_registration_uses_atomic_path(auth_api, monkeypatch):
    client, main, _ = auth_api
    monkeypatch.setattr(main, 'GOOGLE_CLIENT_ID', 'synthetic-client')
    monkeypatch.setattr(main.google_id_token, 'verify_oauth2_token', lambda *a, **k: dict(sub='synthetic-sub', email='new@gmail.com', email_verified=True, given_name='New', family_name='User'))
    monkeypatch.setattr(main.database, 'get_user_by_google_sub', AsyncMock(return_value=None))
    monkeypatch.setattr(main.database, 'get_user_by_email_only', AsyncMock(return_value=None))
    create = AsyncMock(return_value={'error': 'Email already registered'})
    monkeypatch.setattr(main.database, 'create_user', create)
    response = await client.post('/api/auth/google', json={'id_token': 'synthetic', 'firm_name': 'New firm'})
    assert response.status_code == 409
    assert create.call_args.kwargs['new_firm_name'] == 'New firm'


@pytest.mark.asyncio
@pytest.mark.parametrize('google', [False, True])
async def test_failed_signup_http_leaves_no_orphan_firm(auth_api, bank_db, monkeypatch, google):
    client, main, _ = auth_api
    pool, module = bank_db
    monkeypatch.setattr(main,"accounting_pool",AsyncMock(return_value=pool))
    monkeypatch.setattr(main.database, 'create_user', module.create_user)
    if hasattr(module, 'create_firm'):
        monkeypatch.setattr(main.database, 'create_firm', module.create_firm)
    async with pool.acquire() as conn:
        before = await conn.fetchval('SELECT COUNT(*) FROM firms')
    if google:
        monkeypatch.setattr(main, 'GOOGLE_CLIENT_ID', 'synthetic-client')
        monkeypatch.setattr(main.google_id_token, 'verify_oauth2_token', lambda *a, **k: dict(sub='synthetic-race', email='qa@example.invalid', email_verified=True, given_name='New'))
        monkeypatch.setattr(main.database, 'get_user_by_google_sub', AsyncMock(return_value=None))
        monkeypatch.setattr(main.database, 'get_user_by_email_only', AsyncMock(return_value=None))
        response = await client.post('/api/auth/google', json={'id_token': 'synthetic', 'firm_name': 'Rollback firm'})
    else:
        response = await client.post('/api/auth/register', json=dict(first_name='QA', last_name='', email='qa@example.invalid', password='synthetic-password', firm_name='Rollback firm'))
    assert response.status_code == (409 if google else 202)
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM firms') == before
