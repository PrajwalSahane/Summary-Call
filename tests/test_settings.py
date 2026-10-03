import asyncio
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import settings


def test_dotenv_resolves_from_project_and_preserves_process_environment(tmp_path):
    for name in ('settings.py', 'config.toml'):
        shutil.copyfile(settings.ROOT / name, tmp_path / name)
    (tmp_path / '.env').write_text('GEMINI_BATCH_SIZE=3\nBILLING_FREE_PAGES=15\n')
    child = tmp_path / 'other-working-directory'
    child.mkdir()
    environment = {key: value for key, value in os.environ.items()
                   if key not in settings.Settings.model_fields and key != 'PYTHON_DOTENV_DISABLED'}
    environment.update(PYTHONPATH=str(tmp_path), GEMINI_BATCH_SIZE='7')
    result = subprocess.run(
        [sys.executable, '-c', 'from settings import get_settings; s=get_settings(); print(s.GEMINI_BATCH_SIZE, s.BILLING_FREE_PAGES)'],
        cwd=child, env=environment, capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == '7 15'


def test_config_defaults_and_environment_precedence(monkeypatch):
    config = settings.validate_settings(settings._defaults(), {'GEMINI_BATCH_SIZE': '7', 'BILLING_FREE_PAGES': '12'})
    assert config.GEMINI_BATCH_SIZE == 7
    assert config.BILLING_FREE_PAGES == 12
    assert config.BILLING_PAID_PAGES == 2000
    monkeypatch.setenv('GEMINI_BATCH_SIZE', '8')
    assert settings.get_settings().GEMINI_BATCH_SIZE == 8
    monkeypatch.setenv('GEMINI_BATCH_SIZE', '9')
    assert settings.get_settings().GEMINI_BATCH_SIZE == 9


@pytest.mark.parametrize('key,value', [
    ('DB_POOL_MAX', '0'), ('DB_COMMAND_TIMEOUT', '-1'), ('GEMINI_BATCH_SIZE', '17'),
    ('GEMINI_REQUEST_TIMEOUT_SECONDS', '301'),
    ('OPENROUTER_REQUEST_TIMEOUT_SECONDS', '29'), ('OPENROUTER_REQUEST_TIMEOUT_SECONDS', '601'),
    ('BILLING_FREE_PAGES', '0'), ('BILLING_PROCESSING_ENABLED', 'perhaps'),
    ('ACCESS_TOKEN_TTL_SECONDS', '-5'), ('PDF_TEXT_EXTRACTION', 'typo'),
    ('DATABASE_PORT', 'secret-that-must-not-be-logged'),
])
def test_invalid_settings_fail_without_echoing_values(key, value):
    with pytest.raises(RuntimeError) as error:
        settings.validate_settings(settings._defaults(), {key: value})
    assert key in str(error.value)
    assert value not in str(error.value)


def test_pool_bounds_and_secret_repr():
    with pytest.raises(RuntimeError, match='DB_POOL_MIN/DB_POOL_MAX'):
        settings.validate_settings(settings._defaults(), {'DB_POOL_MIN': '30', 'DB_POOL_MAX': '2'})
    config = settings.validate_settings(settings._defaults(), {'DATABASE_PASSWORD': 'synthetic-secret'})
    assert 'synthetic-secret' not in repr(config)


def test_config_rejects_unknown_keys_and_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'ROOT', tmp_path)
    for text in ['[unknown]\nx = 1', '[database]\nDATABASE_PASSWORD = "synthetic-secret"', '[database]\nDB_POOL_MXA = 3']:
        (tmp_path / 'config.toml').write_text(text)
        settings._defaults.cache_clear()
        try:
            with pytest.raises(RuntimeError):
                settings._defaults()
        finally:
            settings._defaults.cache_clear()


def test_production_rejects_wildcard_cors():
    config = settings.validate_settings(settings._defaults(), {'APP_ENV': 'production', 'CORS_ALLOW_ORIGINS': '*'})
    with pytest.raises(ValueError, match='explicit origins'):
        _ = config.cors_origins
    config = settings.validate_settings(settings._defaults(), {'CORS_ALLOW_ORIGINS': 'https://example.test/, https://app.example.test'})
    assert config.cors_origins == ['https://example.test', 'https://app.example.test']


def test_unset_environment_cannot_enable_test_entitlements(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from accounting import entitlements
    monkeypatch.delenv('APP_ENV', raising=False)
    monkeypatch.delenv('RENDER', raising=False)
    now = datetime.now(timezone.utc)
    monkeypatch.setenv('BILLING_TEST_FIRM_NAME', 'Synthetic testing firm')
    monkeypatch.setenv('BILLING_TEST_UNTIL', (now + timedelta(days=1)).isoformat())
    assert not entitlements.development_max_enabled('Synthetic testing firm', now)


@pytest.fixture
def database_config(monkeypatch):
    for key in ('DATABASE_HOST', 'DATABASE_USER', 'DATABASE_PASSWORD', 'DATABASE_URL'):
        monkeypatch.delenv(key, raising=False)
    return importlib.import_module('Database.supabasedb')


@pytest.mark.parametrize('url,expected', [
    ('postgres://user:p%40ss%25@localhost:5433/my%20db', ('localhost', 5433, 'p@ss%', 'my db')),
    ('postgresql://user:@starts@localhost/postgres', ('localhost', 5432, '@starts', 'postgres')),
    ('postgresql://user:pass@[::1]:5434/db', ('::1', 5434, 'pass', 'db')),
])
def test_database_url_uses_standard_parser(database_config, monkeypatch, url, expected):
    monkeypatch.setenv('DATABASE_URL', url)
    result = database_config._connection_params()
    assert tuple(result[key] for key in ('host', 'port', 'password', 'database')) == expected


@pytest.mark.parametrize('url', ['https://user:secret@host/db', 'postgresql://user:secret@host:bad/db', 'postgresql:///db'])
def test_database_url_rejects_invalid_input_without_credentials(database_config, monkeypatch, url):
    monkeypatch.setenv('DATABASE_URL', url)
    with pytest.raises(RuntimeError) as error:
        database_config._connection_params()
    assert 'secret' not in str(error.value)


def test_discrete_database_password_is_literal(database_config, monkeypatch):
    for key, value in {'DATABASE_HOST': 'db.example.test', 'DATABASE_USER': 'user', 'DATABASE_PASSWORD': ' @%/literal ',
                       'DATABASE_URL': 'postgresql://other:other@wrong/db'}.items():
        monkeypatch.setenv(key, value)
    result = database_config._connection_params()
    assert result['host'] == 'db.example.test'
    assert result['password'] == ' @%/literal '


def test_database_tls_modes_are_not_silently_discarded(database_config, monkeypatch):
    monkeypatch.setenv('DATABASE_SSL', '1')
    assert database_config._ssl_for_host('aws.pooler.supabase.com') == 'require'
    assert database_config._ssl_for_host('database.example.test') == 'require'
    assert database_config._ssl_for_host('::1') is False
    assert database_config._ssl_for_host('host', 'postgresql://user:pass@host/db?sslmode=verify-full') == 'verify-full'
    with pytest.raises(RuntimeError, match='sslmode'):
        database_config._ssl_for_host('host', 'postgresql://user:pass@host/db?sslmode=typo')
    monkeypatch.setenv('DATABASE_SSL', '0')
    assert database_config._ssl_for_host('host') is False


@pytest.mark.asyncio
async def test_concurrent_pool_creation_and_retry(database_config, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'postgresql://test:test@127.0.0.1:6543/test')
    monkeypatch.setenv('DATABASE_SSL', '0')
    monkeypatch.setattr(database_config, '_pool', None)
    monkeypatch.setattr(database_config, '_pool_lock', asyncio.Lock())
    pool = SimpleNamespace(close=AsyncMock())
    async def connect(**kwargs):
        assert kwargs['ssl'] is False
        assert kwargs['statement_cache_size'] == 0
        await asyncio.sleep(0.01)
        return pool
    connect_mock = AsyncMock(side_effect=connect)
    monkeypatch.setattr(database_config.asyncpg, 'create_pool', connect_mock)
    results = await asyncio.gather(*(database_config._get_pool() for _ in range(8)))
    assert all(result is pool for result in results)
    assert connect_mock.await_count == 1
    await database_config.close_pool()
    connect_mock.side_effect = RuntimeError('synthetic unavailable')
    with pytest.raises(RuntimeError):
        await database_config._get_pool()
    connect_mock.side_effect = connect
    assert await database_config._get_pool() is pool
    await database_config.close_pool()


@pytest.mark.asyncio
async def test_configured_pool_connects_to_disposable_postgres(database_config, monkeypatch):
    uri = os.environ.get('ACCOUNTING_TEST_DATABASE_URL')
    if not uri:
        pytest.skip('Disposable PostgreSQL URL not supplied')
    monkeypatch.setenv('DATABASE_URL', uri)
    monkeypatch.setenv('DB_POOL_MIN', '1')
    monkeypatch.setenv('DB_POOL_MAX', '2')
    monkeypatch.setattr(database_config, '_pool', None)
    monkeypatch.setattr(database_config, '_pool_lock', asyncio.Lock())
    pool = await database_config._get_pool()
    try:
        assert await pool.fetchval('SELECT 1') == 1
        assert pool.get_max_size() == 2
    finally:
        await database_config.close_pool()


async def test_default_pool_queues_concurrent_work_within_session_budget(database_config, monkeypatch):
    uri = os.environ.get('ACCOUNTING_TEST_DATABASE_URL')
    if not uri:
        pytest.skip('Disposable PostgreSQL URL not supplied')
    monkeypatch.setenv('DATABASE_URL', uri)
    for key in ('DB_POOL_MIN', 'DB_POOL_MAX'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(database_config, '_pool', None)
    monkeypatch.setattr(database_config, '_pool_lock', asyncio.Lock())
    pool = await database_config._get_pool()
    full, release = asyncio.Event(), asyncio.Event()
    active, peak = 0, 0

    async def query():
        nonlocal active, peak
        async with pool.acquire() as conn:
            active += 1
            peak = max(peak, active)
            try:
                if active == 5:
                    full.set()
                await release.wait()
                return await conn.fetchval('SELECT pg_backend_pid()')
            finally:
                active -= 1

    tasks = []
    try:
        assert pool.get_min_size() == 1
        assert pool.get_max_size() == 5
        tasks = [asyncio.create_task(query()) for _ in range(15)]
        await asyncio.wait_for(full.wait(), timeout=5)
        assert pool.get_size() == 5
        release.set()
        backend_ids = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
        assert len(set(backend_ids)) == peak == 5
    finally:
        release.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await database_config.close_pool()


@pytest.mark.asyncio
async def test_status_does_not_query_test_firm_in_production(monkeypatch):
    from accounting import entitlements
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('BILLING_TEST_FIRM_NAME', 'Ignored testing firm')
    conn = SimpleNamespace(fetchrow=AsyncMock(side_effect=[None, {'name': 'Free', 'limits': json.dumps(entitlements.plan_limits('free'))}]),
                           fetchval=AsyncMock(side_effect=[25, 1]))
    result = await entitlements.status(conn, 7)
    assert result['remaining_units'] == 75
    assert result['testing_override'] is False
    assert conn.fetchrow.await_count + conn.fetchval.await_count == 4


def test_gemini_client_is_lazy_shared_and_has_bounded_sdk_retries(monkeypatch):
    from AI import gemini_client
    monkeypatch.delenv('GOOGLE_API_KEY', raising=False)
    monkeypatch.delenv('GEMINI_MODEL', raising=False)
    gemini_client.get_client.cache_clear()
    try:
        with pytest.raises(RuntimeError, match='GOOGLE_API_KEY and GEMINI_MODEL'):
            gemini_client.get_client()
        monkeypatch.setenv('GOOGLE_API_KEY', 'synthetic-test-key')
        monkeypatch.setenv('GEMINI_MODEL', 'synthetic-model')
        calls = []
        def create(**kwargs):
            calls.append(kwargs)
            return object()
        monkeypatch.setattr(gemini_client.genai, 'Client', create)
        assert gemini_client.get_client() is gemini_client.get_client()
        assert len(calls) == 1
        assert calls[0]['http_options'].retry_options.attempts == 1
        assert calls[0]['http_options'].timeout == 300000
        assert gemini_client.usage_from_response(SimpleNamespace()) == {'prompt': None, 'output': None, 'thinking': None}
        response = SimpleNamespace(usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=2))
        assert gemini_client.usage_from_response(response) == {'prompt': 10, 'output': 2, 'thinking': 0}
    finally:
        gemini_client.get_client.cache_clear()


def test_production_storage_requires_explicit_external_path(tmp_path, monkeypatch):
    from accounting.storage import initialize
    from settings import ROOT
    monkeypatch.setenv('APP_ENV', 'production')
    for path in (ROOT / 'Docs', ROOT / 'Docs' / 'uploads', Path('relative-evidence')):
        monkeypatch.setenv('DOCS_DIR', str(path))
        with pytest.raises(RuntimeError, match='persistent-storage'):
            initialize()
    monkeypatch.setenv('DOCS_DIR', str(tmp_path / 'evidence'))
    assert initialize() == tmp_path / 'evidence'
    assert list((tmp_path / 'evidence').iterdir()) == []
    (tmp_path / 'file').write_text('synthetic')
    monkeypatch.setenv('DOCS_DIR', str(tmp_path / 'file'))
    with pytest.raises(RuntimeError, match='not writable'):
        initialize()
