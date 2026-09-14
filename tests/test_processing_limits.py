"""Admission errors explain operational caps without bypassing durable budgets."""
import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
import pytest

from accounting import entitlements as ent


@pytest.mark.parametrize('metric,used,requested,reason', [
    ('attempts', 20, 1, 'daily_attempts'),
    ('pages', 99, 2, 'daily_pages'),
])
def test_daily_retry_uses_utc_midnight_with_ceil_seconds(metric, used, requested, reason):
    now = datetime(2026, 9, 13, 5, 29, 59, 250000, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    counts = {'checked_at': now, 'running': 0, 'attempts': 0, 'pages': 0, 'storage': 0, metric: used}
    caps = {'concurrency': 1, 'attempts': 20, 'pages': 100, 'storage_bytes': 1024}
    error = ent.processing_limit_error(counts, caps, pages=requested if metric == 'pages' else 0, size=0)
    assert error.status_code == 429
    assert error.detail['reason'] == reason
    assert error.detail['used'] == used and error.detail['requested'] == requested
    assert error.detail['retry_at'] == '2026-09-13T00:00:00+00:00'
    assert error.headers == {'Retry-After': '1'}
    assert 'Failed attempts also count' in error.detail['message']


@pytest.mark.parametrize('reason', ['concurrency', 'daily_attempts', 'daily_pages', 'pending_storage'])
async def test_admission_reports_actual_limit_without_new_job_or_charge(billing_db, monkeypatch, caplog, reason):
    pool = billing_db.pool
    job, _ = await ent.admit(pool, 7, 11, 10, 'original-upload', 'private-file-fingerprint', 'bank', pages=2, size=512)
    async with pool.acquire() as conn:
        if reason != 'concurrency':
            await conn.execute("UPDATE billing_jobs SET state='held' WHERE id=$1", job['id'])
    setting, limit, requested = {
        'concurrency': ('CONCURRENCY', 1, 1),
        'daily_attempts': ('ATTEMPTS', 1, 1),
        'daily_pages': ('PAGES', 2, 1),
        'pending_storage': ('STORAGE_BYTES', 512, 1),
    }[reason]
    monkeypatch.setenv('BILLING_FREE_' + setting, str(limit))
    with pytest.raises(HTTPException) as caught:
        await ent.admit(pool, 7, 11, 10, 'denied-upload', 'another-private-fingerprint', 'bank', pages=1, size=1)
    error = caught.value
    assert error.status_code == 429 and error.detail['code'] == 'processing_limit_exceeded'
    assert error.detail['reason'] == reason
    assert (error.detail['used'], error.detail['limit'], error.detail['requested']) == (limit, limit, requested)
    assert 'has not started extraction' in error.detail['message']
    if reason == 'pending_storage':
        assert error.headers is None and 'retry_at' not in error.detail
        assert error.detail['action'] == 'review_jobs'
    else:
        assert 1 <= error.detail['retry_after_seconds'] <= (1800 if reason == 'concurrency' else 86400)
        assert error.headers['Retry-After'] == str(error.detail['retry_after_seconds'])
    assert f'reason={reason} used={limit} limit={limit} requested={requested}' in caplog.text
    assert 'private' not in caplog.text
    replay, fresh = await ent.admit(pool, 7, 11, 10, 'original-upload', 'private-file-fingerprint', 'bank', pages=2, size=512)
    assert not fresh and replay['id'] == job['id']
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_jobs') == 1
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_usage') == 0


async def test_concurrent_admission_keeps_only_one_slot(billing_db):
    results = await asyncio.gather(*[
        ent.admit(billing_db.pool, 7, 11, 10, f'parallel-upload-{i}', 'fingerprint', 'bank')
        for i in range(6)
    ], return_exceptions=True)
    assert sum(isinstance(result, tuple) and result[1] for result in results) == 1
    failures = [result for result in results if isinstance(result, HTTPException)]
    assert len(failures) == 5
    assert all(error.status_code == 429 and error.detail['reason'] == 'concurrency' for error in failures)


async def test_cooldown_expires_but_failed_attempts_count_until_utc_reset(billing_db, monkeypatch):
    pool = billing_db.pool
    monkeypatch.setenv('BILLING_FREE_ATTEMPTS', '1')
    job, _ = await ent.admit(pool, 7, 11, 10, 'first-upload', 'fingerprint', 'bank', pages=2)
    await ent.fail(pool, job['id'], uncertain=True)
    with pytest.raises(HTTPException) as caught:
        await ent.admit(pool, 7, 11, 10, 'retry-upload', 'fingerprint', 'bank')
    assert caught.value.detail['reason'] == 'concurrency'
    assert 1 <= caught.value.detail['retry_after_seconds'] <= 300
    assert 'waiting after an interrupted request' in caught.value.detail['message']
    async with pool.acquire() as conn:
        await conn.execute("UPDATE billing_jobs SET lease_until=NOW()-INTERVAL '1 second'")
    with pytest.raises(HTTPException) as caught:
        await ent.admit(pool, 7, 11, 10, 'retry-upload', 'fingerprint', 'bank')
    assert caught.value.detail['reason'] == 'daily_attempts'
    async with pool.acquire() as conn:
        await conn.execute("UPDATE billing_jobs SET created_at=(date_trunc('day',NOW() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')-INTERVAL '1 second'")
    _, fresh = await ent.admit(pool, 7, 11, 10, 'retry-upload', 'fingerprint', 'bank')
    assert fresh


def test_exact_budget_is_allowed_but_oversized_upload_needs_splitting():
    counts = {'checked_at': datetime.now(timezone.utc), 'running': 0, 'attempts': 0, 'pages': 0, 'storage': 0}
    caps = {'concurrency': 1, 'attempts': 20, 'pages': 100, 'storage_bytes': 1024}
    assert ent.processing_limit_error(counts, caps, pages=100, size=1024) is None
    error = ent.processing_limit_error(counts, caps, pages=101, size=0)
    assert error.detail['action'] == 'split_upload'
    assert error.headers is None and 'retry_at' not in error.detail
