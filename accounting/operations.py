"""Independent operational duties, readiness and deduplicated notifications."""
import asyncio
import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import HTTPException

from settings import get_settings

logger=logging.getLogger(__name__)


async def record(pool,name,error=None):
    async with pool.acquire() as conn,conn.transaction():
        previous=await conn.fetchrow('SELECT * FROM operation_status WHERE name=$1 FOR UPDATE',name)
        await conn.execute('''INSERT INTO operation_status(name,last_success,last_failure,error_type,alerted)
            VALUES($1,CASE WHEN $2::text IS NULL THEN NOW() END,CASE WHEN $2::text IS NOT NULL THEN NOW() END,$2,FALSE)
            ON CONFLICT(name) DO UPDATE SET last_success=CASE WHEN $2::text IS NULL THEN NOW() ELSE operation_status.last_success END,
            last_failure=CASE WHEN $2::text IS NOT NULL THEN NOW() ELSE operation_status.last_failure END,error_type=$2,
            alerted=CASE WHEN $2::text IS NULL OR operation_status.error_type IS DISTINCT FROM $2 THEN FALSE ELSE operation_status.alerted END''',name,error)
        if error and get_settings().OPERATIONS_EMAIL and (not previous or not previous['alerted'] or previous['error_type']!=error):
            await conn.execute('INSERT INTO mail_outbox(recipient,subject,payload) VALUES($1,$2,$3::jsonb)',get_settings().OPERATIONS_EMAIL,
                'Accounting operation needs attention',json.dumps({'message':f'{name}: {error}. Inspect the operator status report. No financial data is included.'}))
            await conn.execute('UPDATE operation_status SET alerted=TRUE WHERE name=$1',name)


async def duty(pool,name,action):
    try:
        async with asyncio.timeout(60):
            await action()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error('operation_failed name=%s type=%s',name,type(exc).__name__)
        await record(pool,name,type(exc).__name__)
    else:
        await record(pool,name)


def validate_deployment():
    config=get_settings()
    if config.production:
        from accounting.identity import require_mail
        require_mail()
    if config.production and config.BILLING_PROCESSING_ENABLED and config.BANK_EXTRACTION_STRATEGY=='config_first':
        if not config.OPENROUTER_API_KEY or not config.OPENROUTER_MODEL:
            raise RuntimeError('Config-first processing requires OPENROUTER_API_KEY and OPENROUTER_MODEL')
    import os
    if config.APP_INSTANCES!=1 or int(os.environ.get('WEB_CONCURRENCY','1'))!=1:
        raise RuntimeError('Only one persistent application instance is supported')


def check_disk():
    from accounting.storage import ensure_capacity
    path=Path(get_settings().DOCS_DIR)
    ensure_capacity(path,0)
    with NamedTemporaryFile(dir=path,prefix='.readiness-') as probe:
        probe.write(b'ready'); probe.flush()


async def readiness(pool):
    try:
        async with asyncio.timeout(2):
            async with pool.acquire() as conn:
                if not await conn.fetchval("SELECT 1 FROM repair_migrations WHERE version='006'"):
                    raise RuntimeError('Schema unavailable')
                count=await conn.fetchval("SELECT count(*) FROM operation_status WHERE name IN ('billing_worker','processing_worker') AND last_success>NOW()-INTERVAL '90 seconds'")
                if count!=2:
                    raise RuntimeError('Worker heartbeat is stale')
            await asyncio.to_thread(check_disk)
    except Exception:
        raise HTTPException(503,detail={'code':'not_ready','message':'A required service is unavailable'}) from None
    return {'ok':True}


async def monitor(pool):
    async with pool.acquire() as conn:
        counts=await conn.fetchrow('''SELECT
            (SELECT 2-count(*) FROM operation_status WHERE name IN ('billing_worker','processing_worker') AND last_success>=NOW()-INTERVAL '90 seconds') AS readiness,
            (SELECT count(*) FROM billing_webhooks WHERE state='review') AS webhooks,
            (SELECT count(*) FROM billing_checkouts WHERE attempts>=8 AND state IN ('creating','pending','uncertain','paid')) AS checkouts,
            (SELECT count(*) FROM billing_changes WHERE attempts>=8 AND state IN ('uncertain','requesting')) AS changes,
            (SELECT count(*) FROM mail_outbox WHERE state='review') AS mail,
            (SELECT count(*) FROM billing_jobs WHERE state='retry_required' OR (state='processing' AND lease_until<NOW())) AS jobs,
            (SELECT count(*) FROM statements WHERE deleted_at<NOW()-INTERVAL '30 days' AND source_purged_at IS NULL) AS cleanup''')
    for name,count in counts.items():
        await record(pool,'backlog_'+name,'needs_review' if count else None)
    await duty(pool,'storage',lambda: asyncio.to_thread(check_disk))
