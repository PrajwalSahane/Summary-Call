"""Failures remain diagnosable without exposing financial input or erasing evidence."""
import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import asyncpg
import httpx
import pytest
from google.genai.errors import ClientError

from AI.openrouter import OpenRouterError, OpenRouterTransportError
from accounting import entitlements as ent, processing
from accounting.processing_errors import describe_failure, public_failure


@pytest.mark.parametrize('failure,code', [
    (OpenRouterError('synthetic-financial-content', status=429), 'provider_rate_limited'),
    (ClientError(400, {'error': {'message': 'synthetic-financial-content'}}), 'provider_request_invalid'),
    (ClientError(403, {'error': {'message': 'synthetic-financial-content'}}), 'provider_auth_failed'),
    (ValueError('synthetic-financial-content'), 'processing_failed'),
    (TimeoutError('synthetic-financial-content'), 'processing_interrupted'),
    (httpx.ReadTimeout('synthetic-financial-content'), 'processing_interrupted'),
    (FileNotFoundError('synthetic-financial-content'), 'source_unavailable'),
    (asyncpg.UndefinedColumnError('synthetic-financial-content'), 'database_unavailable'),
])
async def test_background_saves_and_logs_safe_cause(monkeypatch, caplog, failure, code):
    failed = AsyncMock(return_value=None)
    monkeypatch.setattr(ent, 'fail', failed)
    extract = AsyncMock(side_effect=failure)
    await processing.background(None, {'id': 'synthetic-job', 'kind': 'bank'}, extract)
    details = failed.await_args.kwargs['failure']
    assert details['error_code'] == code
    assert failed.await_args.kwargs['uncertain'] == (code == 'processing_interrupted')
    assert 'job=synthetic-job' in caplog.text
    assert 'error_type=' + type(failure).__name__ in caplog.text
    assert 'traceback=processing.py:' in caplog.text
    assert 'synthetic-financial-content' not in caplog.text + json.dumps(details)


async def test_status_or_cleanup_failure_does_not_mask_original(monkeypatch, caplog):
    original = ClientError(429, {'error': {'message': 'private-original'}})
    monkeypatch.setattr(ent, 'fail', AsyncMock(side_effect=asyncpg.InterfaceError('private-database')))
    def cleanup(_):
        raise OSError('private-filename')
    monkeypatch.setattr(processing, 'cleanup_bank_sources', cleanup)
    with pytest.raises(ClientError) as caught:
        await processing.run(None, {'id': 'job', 'kind': 'bank'}, AsyncMock(side_effect=original))
    assert caught.value is original
    assert 'processing_failure_status_write_failed' in caplog.text
    assert 'processing_source_cleanup_failed' not in caplog.text
    assert 'code=provider_rate_limited' in caplog.text
    assert 'private-' not in caplog.text


@pytest.mark.parametrize('cause,kind', [
    (httpx.ConnectTimeout, 'connect_timeout'), (httpx.ReadTimeout, 'read_timeout'),
    (TimeoutError, 'request_timeout'), (httpx.ReadError, 'transport_error'),
])
async def test_openrouter_interruption_preserves_safe_provider_and_batch_diagnostics(monkeypatch, caplog, cause, kind):
    failure = OpenRouterTransportError(cause('private-financial-input'), summary=False,
                                      page_numbers=[5, 6, 7, 8, 9], elapsed_ms=300001, timeout_seconds=300)
    failed = AsyncMock(return_value=None)
    monkeypatch.setattr(ent, 'fail', failed)
    monkeypatch.setattr(processing, 'cleanup_bank_sources', lambda _: None)
    await processing.background(None, {'id': 'synthetic-job', 'kind': 'bank'}, AsyncMock(side_effect=failure))
    details = failed.await_args.kwargs['failure']
    assert details['provider'] == 'openrouter' and details['provider_failure_kind'] == kind
    assert details['provider_transport_error'] == cause.__name__
    assert details['provider_elapsed_ms'] == 300001
    assert 'OpenRouter' in details['error'] and 'five minutes' in details['error']
    assert failed.await_args.kwargs['uncertain'] is True
    assert 'job=synthetic-job' in caplog.text and 'provider=openrouter' in caplog.text
    assert 'transport_error=' + cause.__name__ in caplog.text
    assert 'phase=transactions page_start=5 page_end=9 page_count=5' in caplog.text
    assert 'elapsed_ms=300001 request_timeout_seconds=300' in caplog.text
    assert 'private-' not in caplog.text + json.dumps(details)


async def test_cancellation_is_recorded_then_propagated(monkeypatch):
    failed = AsyncMock(return_value=None)
    monkeypatch.setattr(ent, 'fail', failed)
    with pytest.raises(asyncio.CancelledError):
        await processing.background(None, {'id': 'job', 'kind': 'bank'}, AsyncMock(side_effect=asyncio.CancelledError()))
    assert failed.await_args.kwargs['uncertain'] is True


def test_public_job_never_exposes_untrusted_failure_details_or_held_results():
    row = dict(id='job', state='failed', required_units=0, progress=45, stage='Analyzing batches',
               expires_at=datetime.now(timezone.utc), payload={'secret': 'private'},
               response=json.dumps({'error_code': 'provider_rate_limited', 'provider_status': 429,
                                    'error': 'private', 'traceback': 'private', 'result': 'private'}))
    public = ent.public_job(row)
    assert public['error_code'] == 'provider_rate_limited'
    assert 'HTTP 429' in public['error']
    assert 'private' not in json.dumps(public)
    for state in ('held', 'processing', 'expired'):
        public = ent.public_job(dict(row, state=state))
        assert not {'error', 'error_code', 'result', 'payload'} & public.keys()
    assert public_failure({'error_code': ['private']})['error_code'] == 'previous_processing_failure'
    for untrusted in ('private', ['private']):
        details = public_failure({'error_code': 'processing_interrupted', 'provider': 'openrouter',
                                  'provider_failure_kind': untrusted, 'error': 'private'})
        assert 'private' not in json.dumps(details)
        assert 'provider_failure_kind' not in details
        details = public_failure({'error_code': 'processing_interrupted', 'provider': 'openrouter',
                                  'provider_failure_kind': 'transport_error', 'provider_transport_error': untrusted,
                                  'provider_elapsed_ms': untrusted})
        assert 'private' not in json.dumps(details)
        assert 'provider_transport_error' not in details and 'provider_elapsed_ms' not in details


async def test_durable_failure_replay_and_explicit_retry_preserve_usage(billing_db):
    from test_secure_billing import statement
    db = billing_db
    job, _ = await ent.admit(db.pool, 7, 11, 10, 'attempt-one', 'same-file', 'bank')
    await ent.job_progress(db.pool, job['id'], 45, 'Analyzing batches')
    failure = ClientError(429, {'error': {'message': 'private-financial-input'}})
    await processing.background(db.pool, job, AsyncMock(side_effect=failure))
    replay, fresh = await ent.admit(db.pool, 7, 11, 10, 'attempt-one', 'same-file', 'bank')
    assert not fresh and replay['state'] == 'failed'
    assert ent.public_job(replay)['error_code'] == 'provider_rate_limited'
    assert ent.public_job(replay)['job_stage'] == 'Analyzing batches'
    assert 'private' not in replay['response']
    retry, fresh = await ent.admit(db.pool, 7, 11, 10, 'attempt-two', 'same-file', 'bank')
    assert fresh and retry['id'] != job['id']
    result = await processing.run(db.pool, retry, AsyncMock(return_value=[statement()]))
    assert result['status'] == 'complete'
    replay, fresh = await ent.admit(db.pool, 7, 11, 10, 'attempt-two', 'same-file', 'bank')
    assert not fresh and replay['state'] == 'complete'
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_usage') == 1
        assert await conn.fetchval('SELECT COUNT(*) FROM statements') == 1


async def test_ambiguous_failure_preserves_cooldown(billing_db):
    job, _ = await ent.admit(billing_db.pool, 7, 11, 10, 'ambiguous-attempt', 'same-file', 'bank')
    failure = OpenRouterTransportError(httpx.ReadTimeout('private'), summary=False,
                                      page_numbers=[1, 2], elapsed_ms=300000, timeout_seconds=300)
    await processing.background(billing_db.pool, job, AsyncMock(side_effect=failure))
    async with billing_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT lease_until>NOW() FROM billing_jobs WHERE id=$1", job['id'])
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_usage') == 0
        public = ent.public_job(await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1', job['id']))
        assert public['provider'] == 'openrouter' and public['provider_failure_kind'] == 'read_timeout'
        assert public['provider_transport_error'] == 'ReadTimeout' and public['provider_elapsed_ms'] == 300000
        assert 'private' not in json.dumps(public)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as caught:
        await ent.admit(billing_db.pool, 7, 11, 10, 'another-attempt', 'same-file', 'bank')
    assert caught.value.status_code == 429


def test_google_and_openrouter_diagnostics_are_separate():
    google = describe_failure(ClientError(429, {'error': {'message': 'private'}}))
    router = describe_failure(OpenRouterError('private', status=429))
    assert google['provider'] == 'google_ai_studio'
    assert router['provider'] == 'openrouter'


@pytest.mark.parametrize('delay,expected', [('53.25s', 53.25), ('2s', 5), ('invalid', 5), ('nans', 5)])
async def test_google_retries_honor_provider_delay_without_logging_body(monkeypatch, caplog, delay, expected):
    from AI import gemini_client
    error = ClientError(429, {'error': {'message': 'private-financial-input', 'details': [
        {'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': delay}]}})
    sleep = AsyncMock()
    monkeypatch.setattr(gemini_client.asyncio, 'sleep', sleep)
    await gemini_client.retry_rejection(error, 0, 'summary')
    sleep.assert_awaited_once_with(expected)
    assert 'google_ai_retry status=429' in caplog.text
    assert 'private-financial-input' not in caplog.text


@pytest.mark.parametrize('error,attempt', [
    (ClientError(400, {'error': {'message': 'private'}}), 0),
    (ClientError(429, {'error': {'message': 'private'}}), 2),
    (httpx.ReadTimeout('private'), 0),
    (ClientError(429, {'error': {'details': [
        {'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '300s'}]}}), 0),
])
async def test_google_permanent_ambiguous_and_exhausted_requests_are_not_retried(monkeypatch, error, attempt):
    from AI import gemini_client
    sleep = AsyncMock()
    monkeypatch.setattr(gemini_client.asyncio, 'sleep', sleep)
    with pytest.raises(type(error)):
        await gemini_client.retry_rejection(error, attempt, 'transactions')
    sleep.assert_not_called()


async def test_failed_job_http_contract_and_firm_scope(billing_db, monkeypatch):
    import importlib
    main = importlib.import_module('main')
    job, _ = await ent.admit(billing_db.pool, 7, 11, 10, 'http-failure', 'file', 'bank')
    await ent.fail(billing_db.pool, job['id'], failure={'error_code': 'provider_rate_limited', 'provider_status': 429})
    monkeypatch.setattr(main, 'accounting_pool', AsyncMock(return_value=billing_db.pool))
    monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'firm_id': 7, 'user_id': 11}))
    ownership = AsyncMock()
    monkeypatch.setattr(main, '_require_company_owned', ownership)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
        response = await client.get('/api/billing/jobs/' + job['id'])
        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'failed' and data['error_code'] == 'provider_rate_limited'
        assert data['provider_status'] == 429 and 'result' not in data and 'payload' not in data
        ownership.assert_awaited_once_with({'firm_id': 7, 'user_id': 11}, 10)
        monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'firm_id': 8, 'user_id': 12}))
        assert (await client.get('/api/billing/jobs/' + job['id'])).status_code == 404


async def test_extract_cleanup_keeps_the_original_error(tmp_path, monkeypatch, caplog):
    from pathlib import Path
    original = ValueError('private-financial-input')
    def fail_parser(*_):
        raise original
    unlink = Path.unlink
    def fail_cleanup(path, *args, **kwargs):
        if path.name.startswith('.admission-'):
            return unlink(path, *args, **kwargs)
        raise OSError('private-source-name')
    monkeypatch.setattr(Path, 'unlink', fail_cleanup)
    with pytest.raises(ValueError) as caught:
        await processing.extract_bank([('synthetic.csv', b'synthetic')], 10, '', str(tmp_path),
                                      AsyncMock(), fail_parser, AsyncMock(), 'job')
    assert caught.value is original
    assert 'processing_source_cleanup_failed' in caplog.text
    assert 'private-' not in caplog.text


def test_mistral_status_is_safe_and_distinct():
    from mistralai.models.sdkerror import SDKError
    error = SDKError('private-key', httpx.Response(429, text='private-financial-input'))
    details = describe_failure(error)
    assert details['provider'] == 'mistral' and details['provider_status'] == 429
    assert details['error_code'] == 'provider_rate_limited'
    assert 'private-' not in json.dumps(details)
