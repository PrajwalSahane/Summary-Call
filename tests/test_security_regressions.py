"""Regression coverage for the confirmed production security findings."""
import importlib
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from starlette.requests import Request

import main


def _request(*, client, headers=None, path='/api/auth/login'):
    encoded = [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()]
    return Request({
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': 'POST',
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode(),
        'query_string': b'',
        'headers': encoded,
        'client': client,
        'server': ('test', 80),
    })


def test_spa_fallback_rejects_absolute_and_traversal_paths(tmp_path):
    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'index.html').write_text('<html>spa</html>')
    (dist / 'app.js').write_text('console.log(1)')
    secret = tmp_path / 'secret.txt'
    secret.write_text('classified')

    assert main._frontend_file('app.js', dist) == (dist / 'app.js').resolve()
    assert main._frontend_file('/etc/passwd', dist) is None
    assert main._frontend_file('../secret.txt', dist) is None
    assert main._frontend_file('..\\secret.txt', dist) is None
    assert main._frontend_file('%2e%2e/secret.txt', dist) is None
    escaped = Path('nested') / '..' / '..' / 'secret.txt'
    assert main._frontend_file(str(escaped), dist) is None


@pytest.mark.asyncio
async def test_spa_http_traversal_does_not_read_outside_dist(tmp_path, monkeypatch):
    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'index.html').write_text('<html>spa-index</html>')
    (tmp_path / 'secret.txt').write_text('classified')
    monkeypatch.setattr(main, '_FRONTEND_DIST', str(dist))

    app = main.FastAPI()

    @app.get('/{full_path:path}')
    async def spa_fallback(full_path: str):
        safe_file = main._frontend_file(full_path, dist)
        if safe_file is not None:
            return main.FileResponse(safe_file)
        return main.FileResponse(dist / 'index.html')

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        for path in ('//etc/passwd', '/../secret.txt', '/%2e%2e/secret.txt', '/nested/../../secret.txt'):
            response = await client.get(path)
            assert response.status_code == 200
            assert 'classified' not in response.text
            assert 'spa-index' in response.text


def test_auth_rate_limit_uses_render_client_ip_without_trusting_spoofed_headers(monkeypatch):
    direct = _request(client=('203.0.113.10', 443), headers={'x-forwarded-for': '198.51.100.9'})
    assert main._client_ip(direct) == '203.0.113.10'

    monkeypatch.setenv('RENDER', 'true')
    spoofed_public_peer = _request(
        client=('203.0.113.10', 443),
        headers={'x-forwarded-for': '198.51.100.9', 'cf-connecting-ip': '198.51.100.9'},
    )
    assert main._client_ip(spoofed_public_peer) == '203.0.113.10'

    first = _request(
        client=('10.0.0.8', 443),
        headers={'x-forwarded-for': '198.51.100.1, 10.0.0.8'},
    )
    second = _request(
        client=('10.0.0.8', 443),
        headers={'x-forwarded-for': '203.0.113.77, 10.0.0.8'},
    )
    assert main._client_ip(first) == '198.51.100.1'
    assert main._client_ip(second) == '203.0.113.77'

    cloudflare = _request(
        client=('10.0.0.8', 443),
        headers={
            'x-forwarded-for': '198.51.100.9, 203.0.113.20, 10.0.0.8',
            'cf-connecting-ip': '203.0.113.20',
        },
    )
    assert main._client_ip(cloudflare) == '203.0.113.20'


def test_bridge_defaults_exclude_localhost_and_compare_tokens_safely(monkeypatch):
    monkeypatch.delenv('TALLY_BRIDGE_ALLOW_ORIGINS', raising=False)
    monkeypatch.setenv('TALLY_BRIDGE_TOKEN', 'bridge-secret-token')
    bridge = importlib.import_module('bridge_server')
    bridge = importlib.reload(bridge)
    origins = bridge._bridge_cors_origins()
    assert origins == ['https://godvalley.ai', 'https://www.godvalley.ai']
    assert 'http://localhost:5173' not in origins
    assert bridge._token_matches('bridge-secret-token')
    assert not bridge._token_matches('bridge-secret-toker')
    assert not bridge._token_matches('short')

    monkeypatch.setenv('TALLY_BRIDGE_ALLOW_ORIGINS', 'http://localhost:5173')
    bridge = importlib.reload(bridge)
    assert bridge._bridge_cors_origins() == ['http://localhost:5173']


@pytest.mark.asyncio
async def test_bridge_rejects_untrusted_browser_origin(monkeypatch):
    monkeypatch.delenv('TALLY_BRIDGE_ALLOW_ORIGINS', raising=False)
    monkeypatch.setenv('TALLY_BRIDGE_TOKEN', '')
    bridge = importlib.reload(importlib.import_module('bridge_server'))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.app), base_url='http://127.0.0.1:17412') as client:
        denied = await client.get('/health', headers={'Origin': 'http://localhost:5173'})
        allowed = await client.get('/health', headers={'Origin': 'https://godvalley.ai'})
    assert denied.status_code == 403
    assert allowed.status_code == 200


def test_production_disables_openapi_docs():
    environment = os.environ.copy()
    environment.update({
        'APP_ENV': 'production',
        'APP_SECRET_KEY': 'production-docs-test-secret-' * 3,
        'PYTHON_DOTENV_DISABLED': '1',
        'RENDER': 'false',
        'DOCS_DIR': '/tmp/godvalley-docs-test',
    })
    result = subprocess.run(
        [sys.executable, '-c', 'import main; print(main.app.docs_url, main.app.redoc_url, main.app.openapi_url)'],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == 'None None None'
    assert main.app.docs_url == '/docs'


async def test_recipe_tables_revoke_browser_roles(billing_db):
    db = billing_db
    async with db.pool.acquire() as conn:
        schema = await conn.fetchval('SELECT current_schema()')
        created = not await conn.fetchval("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='anon')")
        if created:
            await conn.execute('CREATE ROLE anon NOLOGIN')
        try:
            await conn.execute('GRANT SELECT ON statement_recipes TO anon')
            await conn.execute(f'GRANT USAGE ON SCHEMA {schema} TO anon')
            from accounting.statement_recipes import initialize as initialize_recipes
            await initialize_recipes(db.pool)
            assert not await conn.fetchval("SELECT has_table_privilege('anon','statement_recipes','SELECT')")
            assert await conn.fetchval("SELECT relrowsecurity FROM pg_class WHERE relname='statement_recipes' AND relnamespace=current_schema()::regnamespace")
        finally:
            await conn.execute('REVOKE SELECT ON statement_recipes FROM anon')
            await conn.execute(f'REVOKE USAGE ON SCHEMA {schema} FROM anon')
            if created:
                await conn.execute('DROP ROLE anon')
