"""PostgreSQL leases and persisted input; provider uncertainty requires user retry."""
import asyncio
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
import uuid

from fastapi import HTTPException
from pydantic_core import to_jsonable_python

from accounting import entitlements as ent, processing, storage
from settings import get_settings

current_job = ContextVar('durable_job',default=None)


async def enqueue(pool,job,files,bank_name,password=''):
    root=Path(get_settings().DOCS_DIR)
    manifest={'bank_name':bank_name,'files':[]}
    try:
        for name,raw in files:
            path=root/f"billing-{job['id']}-input-{uuid.uuid4().hex}{Path(name).suffix.lower()}"
            prepared=await asyncio.to_thread(processing._unlock_pdf,raw,password) if password and name.lower().endswith('.pdf') else raw
            if prepared is not raw:
                await asyncio.to_thread(storage.write_source,Path(str(path)+'.encrypted'),raw)
            await asyncio.to_thread(storage.write_source,path,prepared)
            manifest['files'].append({'name':name,'path':path.name,'sha256':hashlib.sha256(prepared).hexdigest(),'original_path':path.name+'.encrypted' if prepared is not raw else path.name,'original_sha256':hashlib.sha256(raw).hexdigest()})
        async with pool.acquire() as conn:
            result=await conn.fetchrow("UPDATE billing_jobs SET state='queued',input_manifest=$2::jsonb WHERE id=$1 AND state='processing' RETURNING *",job['id'],json.dumps(manifest))
            if not result:
                raise HTTPException(409,'Upload admission changed; inspect job status')
        return dict(result)
    except BaseException:
        # A lost commit acknowledgment can mean queued. Reconciliation owns cleanup.
        raise


async def provider_start(stage,record):
    context=current_job.get()
    if not context:
        return None
    pool,job=context
    if not get_settings().BILLING_PROCESSING_ENABLED:
        raise HTTPException(503,'New provider work is disabled')
    identifier=uuid.uuid4()
    async with pool.acquire() as conn, conn.transaction():
        live=await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1 FOR UPDATE',job['id'])
        if live['lease_generation']!=job['lease_generation'] or live['state']!='processing' or live['cancel_requested']:
            raise asyncio.CancelledError()
        if await conn.fetchval("SELECT 1 FROM provider_attempts WHERE job_id=$1 AND state IN ('dispatched','unknown') LIMIT 1",job['id']):
            raise HTTPException(409,'A provider outcome is unknown. Explicit retry consent is required.')
        await conn.execute('''INSERT INTO provider_attempts(id,job_id,firm_id,company_id,statement_id,stage,provider)
            VALUES($1,$2,$3,$4,$5,$6,$7)''',identifier,job['id'],job['firm_id'],job['company_id'],job.get('statement_id'),stage,record.get('provider','unknown'))
    return identifier


async def provider_finish(identifier,record,failed=False,unknown=False):
    context=current_job.get()
    if not context or not identifier:
        return
    pool,_=context
    from accounting.layout_guidance import public_record
    record = dict(record)
    if all(key in record for key in ('attempts','provider','model','status')):
        record['_summary'] = public_record(record)
    async with pool.acquire() as conn:
        await conn.execute('UPDATE provider_attempts SET state=$2,usage=$3::jsonb,finished_at=NOW() WHERE id=$1',identifier,'unknown' if unknown else 'failed' if failed else 'complete',json.dumps(record,default=str))


async def provider_cached(stage,record):
    context=current_job.get()
    if not context:
        return
    pool,job=context
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO provider_attempts(id,job_id,firm_id,company_id,statement_id,stage,provider,state,usage,finished_at) VALUES($1,$2,$3,$4,$5,$6,$7,'cached',$8::jsonb,NOW())",
            uuid.uuid4(),job['id'],job['firm_id'],job['company_id'],job.get('statement_id'),stage,record.get('provider','unknown'),json.dumps(record,default=str))


async def ensure_current(conn,job_id):
    context=current_job.get()
    if not context:
        return
    _,job=context
    row=await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1 FOR UPDATE',job_id)
    if await conn.fetchval("SELECT 1 FROM provider_attempts WHERE job_id=$1 AND state IN ('dispatched','unknown') LIMIT 1",job_id):
        raise HTTPException(409,'Provider outcome is unknown; explicitly retry this attempt')
    if row['lease_generation']!=job['lease_generation'] or row['state']!='processing' or row['cancel_requested']:
        raise HTTPException(409,'Processing lease expired or was cancelled')


async def recover(pool):
    async with pool.acquire() as conn, conn.transaction():
        expired=await conn.fetch("SELECT * FROM billing_jobs WHERE state='processing' AND input_manifest IS NOT NULL AND lease_until<NOW() ORDER BY id FOR UPDATE SKIP LOCKED")
        for job in expired:
            unknown=await conn.fetchval("SELECT 1 FROM provider_attempts WHERE job_id=$1 AND state IN ('dispatched','unknown') LIMIT 1",job['id'])
            state='cancelled' if job['cancel_requested'] else 'retry_required' if unknown else 'queued'
            await conn.execute('UPDATE billing_jobs SET state=$2,lease_generation=lease_generation+1 WHERE id=$1',job['id'],state)


async def heartbeat(pool,job):
    while True:
        await asyncio.sleep(10)
        async with pool.acquire() as conn:
            live=await conn.fetchrow("UPDATE billing_jobs SET lease_until=NOW()+INTERVAL '60 seconds' WHERE id=$1 AND state='processing' AND lease_generation=$2 RETURNING cancel_requested",job['id'],job['lease_generation'])
        from accounting.operations import record
        await record(pool,'processing_worker')
        if not live or live['cancel_requested']:
            return


async def execute(pool,job):
    token=current_job.set((pool,job))
    heartbeat_task=asyncio.create_task(heartbeat(pool,job))
    try:
        manifest=ent.json_value(job['input_manifest'])
        if job['kind']=='summary':
            from accounting.extraction_review import retry_summary
            result=await retry_summary(pool,job['firm_id'],job['user_id'],job['statement_id'],manifest['expected_revision'],job_id=job['id'])
            async with pool.acquire() as conn, conn.transaction():
                await ensure_current(conn,job['id'])
                await conn.execute("UPDATE billing_jobs SET state='complete',response=$2::jsonb,reserved_bytes=0 WHERE id=$1",job['id'],json.dumps(result,default=str))
            return
        async def extract():
            if job['stage_output']:
                return ent.json_value(job['stage_output'])
            from accounting.bank_extraction import extract_from_saved_pdf, apply_saved_ledger_mappings
            from accounting.imports import bank_import
            files=[]
            root=Path(get_settings().DOCS_DIR).resolve()
            for source in manifest['files']:
                path=(root/source['path']).resolve()
                if not path.is_relative_to(root):
                    raise ValueError('Source path is invalid')
                raw=await asyncio.to_thread(path.read_bytes)
                if hashlib.sha256(raw).hexdigest()!=source['sha256']:
                    raise ValueError('Source evidence changed')
                files.append((source['name'],raw))
            payload=await processing.extract_bank(files,job['company_id'],manifest['bank_name'],str(root),extract_from_saved_pdf,bank_import,apply_saved_ledger_mappings,job['id'])
            async with pool.acquire() as conn,conn.transaction():
                await ensure_current(conn,job['id'])
                await conn.execute('UPDATE billing_jobs SET stage_output=$2::jsonb WHERE id=$1',job['id'],json.dumps(to_jsonable_python(payload)))
            return payload
        await processing.run(pool,job,extract)
    except BaseException as exc:
        async with pool.acquire() as conn:
            unknown=await conn.fetchval("SELECT 1 FROM provider_attempts WHERE job_id=$1 AND state IN ('dispatched','unknown') LIMIT 1",job['id'])
            await conn.execute("""UPDATE billing_jobs SET state=CASE WHEN cancel_requested THEN 'cancelled' WHEN $3 THEN 'retry_required' ELSE 'failed' END
                WHERE id=$1 AND lease_generation=$2 AND state NOT IN ('complete','held')""",job['id'],job['lease_generation'],bool(unknown))
        if isinstance(exc,asyncio.CancelledError):
            raise
    finally:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task,return_exceptions=True)
        current_job.reset(token)


async def worker_once(pool):
    from accounting.operations import record
    await record(pool,'processing_worker')
    await recover(pool)
    async with pool.acquire() as conn:
        if await conn.fetchval('SELECT mutations_paused FROM operation_control WHERE id=1'):
            return False
    async with pool.acquire() as conn,conn.transaction():
        row=await conn.fetchrow("SELECT * FROM billing_jobs WHERE state='queued' ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1")
        if not row:
            return False
        job=await conn.fetchrow("UPDATE billing_jobs SET state='processing',lease_generation=lease_generation+1,lease_until=NOW()+INTERVAL '60 seconds' WHERE id=$1 RETURNING *",row['id'])
    await execute(pool,dict(job))
    return True


async def worker(pool):
    # The application lifespan holds the singleton PostgreSQL lock.
    while True:
        try:
            if not await worker_once(pool):
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(5)
