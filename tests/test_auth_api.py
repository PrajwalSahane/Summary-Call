"""HTTP auth boundaries with real tokens and isolated database substitutes."""
import importlib
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio

import security


@pytest_asyncio.fixture
async def auth_api(monkeypatch):
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', '1')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused:unused@127.0.0.1:1/never-connect')
    monkeypatch.setenv('GOOGLE_API_KEY', 'synthetic-test-key-never-use')
    monkeypatch.setenv('APP_SECRET_KEY', 'auth-boundary-test-secret-' * 3)
    monkeypatch.setenv('APP_ENV', 'test')
    monkeypatch.setenv('RENDER', 'false')
    main = importlib.import_module('main')
    user = dict(id=11, email='qa@example.invalid', first_name='QA', last_name='User',
                role='admin', firm_id=7, is_active=1, session_version=0)
    monkeypatch.setattr(main.database, 'get_user_by_id', AsyncMock(side_effect=lambda _: dict(user)))
    monkeypatch.setattr(main.database, 'get_user_by_email', AsyncMock(side_effect=lambda *_: dict(user)))
    monkeypatch.setattr(main.database, 'get_firm', AsyncMock(return_value={'name': 'QA firm', 'invite_code': 'QA-INVITE'}))
    monkeypatch.setattr(main.database, 'consume_auth_attempt', AsyncMock(return_value=1))
    monkeypatch.setattr(main.database, 'list_companies', AsyncMock(return_value=[]))
    # ASGITransport does not run lifespan: no configured database/provider is opened.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
        yield client, main, user


@pytest.mark.asyncio
async def test_revoked_and_suspended_sessions_rejected_at_api(auth_api):
    client, main, user = auth_api
    login = await client.post('/api/auth/login', json={'email': user['email'], 'password': 'synthetic-passphrase'})
    assert login.status_code == 200
    payload = login.json()
    assert payload['user']['first_name'] == 'QA'
    headers = {'Authorization': 'Bearer ' + payload['token']}
    cookie = login.headers.get('set-cookie', '')
    assert 'accounting_refresh=' in cookie and 'HttpOnly' in cookie and 'SameSite=strict' in cookie
    assert (await client.get('/api/companies', headers=headers)).status_code == 200
    cookie_refresh = await client.post('/api/auth/refresh', json={})
    assert cookie_refresh.status_code == 200 and cookie_refresh.json()['token']
    for state in [dict(is_active=0), dict(is_active=1, session_version=1)]:
        user.update(state)
        assert (await client.get('/api/companies', headers=headers)).status_code == 401
        assert (await client.post('/api/auth/refresh', json={'refresh_token': payload['refresh_token']})).status_code == 401


@pytest.mark.asyncio
async def test_password_change_requires_current_password_and_rotates_session(auth_api, monkeypatch):
    client, main, user = auth_api
    old_access = security.create_access_token(user['id'], user['email'])
    old_refresh = security.create_refresh_token(user['id'], user['email'])
    headers = {'Authorization': 'Bearer ' + old_access}

    async def update(_id, **values):
        if values['current_password'] != 'correct-current-passphrase':
            raise ValueError('Current password is incorrect.')
        user['session_version'] += 1
        return {key: user[key] for key in ['id', 'email', 'first_name', 'last_name', 'session_version']}

    monkeypatch.setattr(main.database, 'update_user_profile', update)
    assert (await client.patch('/api/user/profile', headers=headers, json={'password': 'short'})).status_code == 422
    rejected = await client.patch('/api/user/profile', headers=headers, json={'password': 'new-long-passphrase'})
    assert rejected.status_code == 400 and user['session_version'] == 0
    changed = await client.patch('/api/user/profile', headers=headers, json={'password': 'new-long-passphrase', 'current_password': 'correct-current-passphrase'})
    assert changed.status_code == 200 and 'session_version' not in changed.json()
    assert (await client.get('/api/companies', headers=headers)).status_code == 401
    assert (await client.post('/api/auth/refresh', json={'refresh_token': old_refresh})).status_code == 401
    new_headers = {'Authorization': 'Bearer ' + changed.json()['token']}
    assert (await client.get('/api/companies', headers=new_headers)).status_code == 200
    assert (await client.post('/api/auth/refresh', json={'refresh_token': changed.json()['refresh_token']})).status_code == 200


@pytest.mark.asyncio
async def test_auth_throttle_prevents_password_lookup(auth_api, monkeypatch):
    client, main, user = auth_api
    counter = AsyncMock(side_effect=[1, 11])
    monkeypatch.setattr(main.database, 'consume_auth_attempt', counter)
    response = await client.post('/api/auth/login', json={'email': user['email'], 'password': 'synthetic-passphrase'})
    assert response.status_code == 429 and response.headers['retry-after'] == '300'
    main.database.get_user_by_email.assert_not_called()
    assert all(len(call.args[0]) == 64 and '@' not in call.args[0] for call in counter.call_args_list)


@pytest.mark.asyncio
async def test_unassigned_account_cannot_read_firm_records(auth_api):
    client, main, user = auth_api
    user['firm_id'] = None
    token = security.create_access_token(user['id'], user['email'])
    assert (await client.get('/api/companies', headers={'Authorization': 'Bearer ' + token})).status_code == 403
    main.database.list_companies.assert_not_called()


@pytest.mark.asyncio
async def test_invalid_team_patch_never_partially_changes_access(auth_api, monkeypatch):
    client, main, user = auth_api
    change = AsyncMock()
    monkeypatch.setattr(main.database, 'update_user_access', change)
    headers = {'Authorization': 'Bearer ' + security.create_access_token(user['id'], user['email'])}
    assert (await client.patch('/api/users/12', headers=headers, json={'is_active': 0, 'role': 'invalid'})).status_code == 422
    assert (await client.patch('/api/users/12', headers=headers, json={'is_active': 2})).status_code == 422
    change.assert_not_called()
    assert (await client.patch('/api/users/11', headers=headers, json={'role': 'tax_professional'})).status_code == 400
