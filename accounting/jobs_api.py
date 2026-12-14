"""Tenant-scoped durable processing controls."""
import json
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from accounting import entitlements as ent


class RetryRequest(BaseModel):
    accept_possible_charge: bool = False


def create_router(pool,caller,require_firm):
    router=APIRouter(prefix='/api/billing/jobs')

    @router.get('')
    async def listing(authorization:str|None=Header(None)):
        firm=require_firm(await caller(authorization))
        async with (await pool()).acquire() as conn:
            rows=await conn.fetch("SELECT * FROM billing_jobs WHERE firm_id=$1 AND (state NOT IN ('complete','expired','cancelled') OR created_at>NOW()-INTERVAL '1 day') ORDER BY created_at DESC LIMIT 100",firm)
        return {'items':[dict(ent.public_job(r),kind=r['kind'],company_id=r['company_id'],statement_id=r['statement_id'],request_key=r['request_key'],user_id=r['user_id']) for r in rows]}

    @router.post('/{job_id}/cancel')
    async def cancel(job_id:str,authorization:str|None=Header(None)):
        info=await caller(authorization)
        firm=require_firm(info)
        async with (await pool()).acquire() as conn,conn.transaction():
            row=await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1 AND firm_id=$2 FOR UPDATE',job_id,firm)
            if not row:
                raise HTTPException(404,'Job not found')
            if row['state'] in ('queued','retry_required','failed'):
                row=await conn.fetchrow("UPDATE billing_jobs SET state='cancelled',cancel_requested=TRUE,lease_until=NOW(),reserved_bytes=0 WHERE id=$1 RETURNING *",job_id)
            elif row['state']=='processing':
                row=await conn.fetchrow('UPDATE billing_jobs SET cancel_requested=TRUE WHERE id=$1 RETURNING *',job_id)
            else:
                raise HTTPException(409,'This job can no longer be cancelled')
            await conn.execute('INSERT INTO billing_audit(firm_id,action,reference,details) VALUES($1,$2,$3,$4::jsonb)',firm,'job_cancel_requested',job_id,json.dumps({'user_id':info['user_id']}))
        return ent.public_job(row)

    @router.post('/{job_id}/retry')
    async def retry(job_id:str,body:RetryRequest,authorization:str|None=Header(None)):
        info=await caller(authorization)
        firm=require_firm(info)
        db=await pool()
        async with db.acquire() as conn,conn.transaction(),ent.bound(conn):
            await conn.fetchrow('SELECT id FROM firms WHERE id=$1 FOR UPDATE',firm)
            row=await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1 AND firm_id=$2 FOR UPDATE',job_id,firm)
            if not row or row['state'] not in ('failed','retry_required','cancelled') or not row['input_manifest'] or row['cleaned_at']:
                raise HTTPException(409,'This job has no retryable saved input')
            if not body.accept_possible_charge:
                raise HTTPException(409,'Confirm that retrying may incur another provider charge')
            manifest=ent.json_value(row['input_manifest'])
            if row['kind']=='summary':
                statement=await conn.fetchrow('SELECT * FROM statements WHERE id=$1 AND deleted_at IS NULL FOR UPDATE',row['statement_id'])
                if not statement or await conn.fetchval("SELECT 1 FROM billing_jobs WHERE statement_id=$1 AND kind='summary' AND state IN ('queued','processing')",row['statement_id']):
                    raise HTTPException(409,'Statement unavailable or a summary attempt is already active')
                if await conn.fetchval('SELECT 1 FROM transactions WHERE statement_id=$1 AND (posting_batch_id IS NOT NULL OR tally_synced=1 OR tally_pushed_at IS NOT NULL)',row['statement_id']):
                    raise HTTPException(409,'Posted or pending entries are locked')
                manifest['expected_revision']=statement['review_revision']
            job,_=await ent.admit(db,firm,info['user_id'],row['company_id'],str(uuid4()),row['fingerprint'],row['kind'],row['pages'],row['source_bytes'],accept_possible_charge=True)
            # Explicit consent permits a new attempt, not a restart of the old dispatch.
            await conn.execute("UPDATE statement_recipe_calls SET state='failed' WHERE state='started' AND usage->>'run_id'=$1",job_id)
            saved=await conn.fetchrow("UPDATE billing_jobs SET state='queued',input_manifest=$2::jsonb,statement_id=$3,stage_output=$4 WHERE id=$1 RETURNING *",job['id'],json.dumps(manifest),row['statement_id'],row['stage_output'])
            await conn.execute('INSERT INTO billing_audit(firm_id,action,reference,details) VALUES($1,$2,$3,$4::jsonb)',firm,'explicit_paid_retry',job['id'],json.dumps({'previous_job':job_id,'user_id':info['user_id']}))
        return ent.public_job(saved)
    return router
