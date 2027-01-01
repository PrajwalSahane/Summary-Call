import time
import jwt
import pytest
import security


@pytest.fixture(autouse=True)
def test_signing_key(monkeypatch):
    monkeypatch.setenv('APP_SECRET_KEY', 'synthetic-test-key-' * 4)
    monkeypatch.delenv('RENDER', raising=False)
    monkeypatch.setenv('APP_ENV', 'test')


def test_tokens_require_expiry_and_correct_type():
    payload = {'sub':'11', 'type':'access', 'iat':int(time.time())}
    token = jwt.encode(payload, security._secret(), algorithm='HS256')
    assert security.decode_access_token(token) is None
    assert security.decode_access_token(security.create_refresh_token(11, 'demo@example.test')) is None
    payload['exp'] = int(time.time()) - 1
    assert security.decode_access_token(jwt.encode(payload, security._secret(), algorithm='HS256')) is None


def test_token_session_revocation_and_suspension():
    token = security.create_access_token(11, 'demo@example.test', 3)
    claims = security.decode_access_token(token)
    user = {'id':11, 'is_active':1, 'session_version':3}
    assert security.session_matches(claims, user)
    assert not security.session_matches(claims, dict(user, is_active=0))
    assert not security.session_matches(claims, dict(user, session_version=4))
    assert not security.session_matches(claims, None)
    assert not security.session_matches(claims, dict(user, id=12))
    refresh = security.decode_refresh_token(security.create_refresh_token(11, 'demo@example.test', 3))
    assert not security.session_matches(refresh, dict(user, session_version=4))


def test_production_requires_configured_strong_signing_secret(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.delenv('APP_SECRET_KEY')
    with pytest.raises(RuntimeError): security._secret()
    monkeypatch.setenv('APP_SECRET_KEY', 'short')
    with pytest.raises(RuntimeError): security._secret()


def test_legacy_unicode_password_and_corrupt_hash_are_handled():
    ok, upgraded = security.verify_password('a long café password', 'a long café password')
    assert ok and upgraded.startswith('$argon2')
    assert security.verify_password('$argon2id$invalid', 'anything') == (False, None)
    assert security.verify_password('a long café password', 'wrong') == (False, None)


@pytest.mark.asyncio
async def test_security_headers_protect_api_responses():
    import httpx
    from fastapi import FastAPI
    from security_headers import SecurityHeadersMiddleware
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)
    @app.get('/api/private')
    async def private(): return {'synthetic': True}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://test') as client:
        response = await client.get('/api/private')
    assert response.headers['Cache-Control']=='no-store'
    assert response.headers['X-Content-Type-Options']=='nosniff'
    assert response.headers['X-Frame-Options']=='DENY'
    policy = response.headers['Content-Security-Policy']
    assert "default-src 'self'" in policy
    assert "script-src 'self'" in policy
    assert "connect-src 'self'" in policy
    assert 'frame-ancestors' in policy
    assert response.headers['Strict-Transport-Security']=='max-age=31536000'
