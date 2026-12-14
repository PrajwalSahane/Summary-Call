"""The app can be served under a preserved /v1 prefix without moving the root deployment."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

import main
from accounting import identity, mailer
from settings import get_settings


def test_root_deployment_is_unchanged_until_a_prefix_is_configured():
    assert get_settings().APP_BASE_PATH == ''
    assert get_settings().route_path('/api/health') == '/api/health'
    assert get_settings().refresh_cookie_path == '/api/auth'
    assert get_settings().public_link('/account') == 'http://localhost:5173/account'


def test_public_links_include_the_prefix_once(monkeypatch):
    monkeypatch.setenv('APP_PUBLIC_URL', 'https://godvalley.ai')
    monkeypatch.setenv('APP_BASE_PATH', '/v1')
    config = get_settings()
    assert config.browser_origin == 'https://godvalley.ai'
    assert config.route_path('/v1/api/billing/webhooks/razorpay') == '/api/billing/webhooks/razorpay'
    assert config.route_path('/v1/assets/app.js') == '/assets/app.js'
    assert config.route_path('/api/ready') == '/api/ready'
    assert config.route_path('/login') is None
    assert config.public_link('/account') == 'https://godvalley.ai/v1/account'
    monkeypatch.setenv('APP_PUBLIC_URL', 'https://godvalley.ai/v1')
    assert get_settings().public_link('/account') == 'https://godvalley.ai/v1/account'


def test_base_path_rejects_a_path_that_is_not_a_prefix(monkeypatch):
    monkeypatch.setenv('APP_BASE_PATH', '/v1/../api')
    with pytest.raises(RuntimeError, match='APP_BASE_PATH'):
        get_settings()


def test_origin_check_accepts_the_site_without_the_path(monkeypatch):
    monkeypatch.setenv('APP_PUBLIC_URL', 'https://godvalley.ai/v1')
    monkeypatch.setenv('APP_BASE_PATH', '/v1')
    monkeypatch.setenv('CORS_ALLOW_ORIGINS', 'https://godvalley.ai')
    identity.check_origin(SimpleNamespace(headers={'origin': 'https://godvalley.ai'}))
    with pytest.raises(HTTPException):
        identity.check_origin(SimpleNamespace(headers={'origin': 'https://other.example'}))


def test_mail_links_use_the_prefixed_account_page(monkeypatch):
    monkeypatch.setenv('APP_PUBLIC_URL', 'https://godvalley.ai')
    monkeypatch.setenv('APP_BASE_PATH', '/v1')
    for key, value in {'SMTP_HOST': 'smtp.example.invalid', 'SMTP_USERNAME': 'qa', 'SMTP_PASSWORD': 'synthetic', 'SMTP_FROM': 'qa@example.test'}.items():
        monkeypatch.setenv(key, value)
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            assert host == 'smtp.example.invalid'
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def starttls(self, context):
            return None
        def login(self, username, password):
            return None
        def send_message(self, message):
            sent.append(message)

    monkeypatch.setattr(mailer.smtplib, 'SMTP', FakeSMTP)
    mailer.send('person@example.test', 'Verify', {'challenge_id': '00000000-0000-0000-0000-000000000001', 'kind': 'verify'})
    assert 'https://godvalley.ai/v1/account#' in sent[0].get_content()


@pytest.mark.asyncio
async def test_prefixed_api_spa_and_refresh_cookie(monkeypatch, tmp_path):
    monkeypatch.setenv('APP_BASE_PATH', '/v1')
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('APP_PUBLIC_URL', 'https://godvalley.ai')
    monkeypatch.setenv('APP_SECRET_KEY', 'prefixed-cookie-test-secret-value')
    monkeypatch.setenv('CORS_ALLOW_ORIGINS', 'https://godvalley.ai')
    index = tmp_path / 'index.html'
    index.write_text('<!doctype html><div id="root">prefixed</div>')
    marker = tmp_path / 'marker.txt'
    marker.write_text('static-file')
    monkeypatch.setattr(main, '_FRONTEND_DIST', str(tmp_path))

    async def ready(_pool):
        return {'ready': True}

    monkeypatch.setattr('accounting.operations.readiness', ready)
    monkeypatch.setattr(main, 'accounting_pool', AsyncMock())
    user = dict(id=1, email='a@example.test', first_name='A', last_name='B', role='admin', firm_id=1,
                is_active=1, session_version=0, email_verified_at='yes')
    monkeypatch.setattr(main.database, 'get_user_by_email', AsyncMock(return_value=user))
    monkeypatch.setattr(main.database, 'get_firm', AsyncMock(return_value={'name': 'Firm'}))
    monkeypatch.setattr(main.database, 'consume_auth_attempt', AsyncMock(return_value=1))
    monkeypatch.setattr(main.identity, 'issue_session', AsyncMock(return_value=('access-token', 'refresh-token')))

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://godvalley.ai') as client:
        health = await client.get('/v1/api/health')
        ready_response = await client.get('/v1/api/ready')
        internal = await client.get('/api/ready')
        assert health.status_code == 200 and health.json() == {'ok': True}
        assert ready_response.status_code == 200 and ready_response.json() == {'ready': True}
        assert internal.status_code == 200
        assert (await client.get('/api/health')).status_code == 200
        assert (await client.post('/api/auth/login', json={'email': user['email'], 'password': 'synthetic-passphrase'})).status_code == 404
        assert (await client.get('/')).status_code == 404
        assert (await client.get('/review/42')).status_code == 404
        page = await client.get('/v1/review/42')
        assert page.status_code == 200 and 'prefixed' in page.text
        assert (await client.get('/v1')).status_code == 200
        assert (await client.get('/v1/')).status_code == 200
        assert (await client.get('/v1/marker.txt')).text == 'static-file'
        webhook = await client.post('/v1/api/billing/webhooks/razorpay', content=b'{}')
        assert webhook.status_code in (400, 503)
        assert (await client.post('/api/billing/webhooks/razorpay', content=b'{}')).status_code == 404
        login = await client.post('/v1/api/auth/login', json={'email': user['email'], 'password': 'synthetic-passphrase'})
    assert login.status_code == 200
    cookie = login.headers['set-cookie']
    assert 'Path=/v1/api/auth' in cookie
    assert 'HttpOnly' in cookie and 'Secure' in cookie and 'samesite=strict' in cookie.lower()
