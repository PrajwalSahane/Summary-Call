"""The browser requests posting; only an enrolled bridge can attest its outcome."""
import json
import secrets
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from accounting import bank_posting
from accounting.identity import digest


class Enrollment(BaseModel):
    token: str = Field(min_length=32,max_length=256)
    name: str = Field(min_length=1,max_length=100)


class BridgeResult(BaseModel):
    result: dict


async def authenticate(pool,authorization):
    raw = (authorization or '').removeprefix('Bearer ').strip()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT * FROM firm_bridges WHERE credential_digest=$1 AND revoked_at IS NULL',digest(raw))
    if not row:
        raise HTTPException(401,'An enrolled bridge credential is required')
    return dict(row)


def create_router(pool,caller,admin):
    router = APIRouter(prefix='/api/tally')

    @router.post('/bridges/enrollment')
    async def enrollment(authorization:str|None=Header(None)):
        firm,user = await admin(await caller(authorization))
        raw = secrets.token_urlsafe(48)
        async with (await pool()).acquire() as conn:
            await conn.execute("INSERT INTO bridge_enrollments(digest,firm_id,created_by,expires_at) VALUES($1,$2,$3,NOW()+INTERVAL '10 minutes')",digest(raw),firm,user['id'])
        return {'token':raw,'expires_in':600}

    @router.post('/bridges/enroll')
    async def enroll(body:Enrollment,request:Request):
        if request.headers.get('origin') or request.headers.get('sec-fetch-mode'):
            raise HTTPException(403,'Cloud credentials are issued directly to the bridge only')
        credential, identifier = secrets.token_urlsafe(48), uuid4()
        async with (await pool()).acquire() as conn, conn.transaction():
            row = await conn.fetchrow('SELECT * FROM bridge_enrollments WHERE digest=$1 AND consumed_at IS NULL AND expires_at>NOW() FOR UPDATE',digest(body.token))
            if not row:
                raise HTTPException(401,'Enrollment expired or already used')
            await conn.execute('UPDATE bridge_enrollments SET consumed_at=NOW() WHERE digest=$1',row['digest'])
            await conn.execute('INSERT INTO firm_bridges(id,firm_id,name,credential_digest,enrolled_by) VALUES($1,$2,$3,$4,$5)',identifier,row['firm_id'],body.name,digest(credential),row['created_by'])
            await conn.execute('INSERT INTO operation_audit(action,actor,details) VALUES($1,$2,$3::jsonb)','bridge_enrolled',str(row['created_by']),json.dumps({'bridge_id':str(identifier),'firm_id':row['firm_id']}))
        return {'bridge_id':str(identifier),'credential':credential,'protocol':2}

    @router.get('/bridges')
    async def listing(authorization:str|None=Header(None)):
        info=await caller(authorization)
        if not info.get('firm_id'):
            raise HTTPException(401,'Sign in first')
        async with (await pool()).acquire() as conn:
            return [dict(r) for r in await conn.fetch('SELECT id,name,created_at,revoked_at FROM firm_bridges WHERE firm_id=$1 ORDER BY created_at',info['firm_id'])]

    @router.delete('/bridges/{bridge_id}')
    async def revoke(bridge_id:UUID,authorization:str|None=Header(None)):
        firm,user=await admin(await caller(authorization))
        async with (await pool()).acquire() as conn, conn.transaction():
            await conn.execute('UPDATE firm_bridges SET revoked_at=NOW() WHERE id=$1 AND firm_id=$2',bridge_id,firm)
            await conn.execute('INSERT INTO operation_audit(action,actor,details) VALUES($1,$2,$3::jsonb)','bridge_revoked',str(user['id']),json.dumps({'bridge_id':str(bridge_id),'firm_id':firm}))
        return {'ok':True}

    @router.post('/bridge/batches/{token}/claim')
    async def claim(token:str,authorization:str|None=Header(None)):
        db = await pool()
        bridge = await authenticate(db,authorization)
        async with db.acquire() as conn, conn.transaction():
            row = await conn.fetchrow('SELECT * FROM bank_posting_batches WHERE token=$1 AND firm_id=$2 AND bridge_id=$3 FOR UPDATE',token,bridge['firm_id'],bridge['id'])
            if not row or row['status'] not in ('posting','uncertain') or row['dispatch_invalidated_at']:
                raise HTTPException(409,'Batch is unavailable for this bridge')
            if not await conn.fetchval('SELECT 1 FROM firm_bridges WHERE id=$1 AND revoked_at IS NULL FOR SHARE',bridge['id']):
                raise HTTPException(401,'Bridge enrollment revoked')
            await conn.execute('UPDATE bank_posting_batches SET dispatched_at=COALESCE(dispatched_at,NOW()) WHERE token=$1',token)
            return {**bank_posting.payload(row),'already_dispatched':row['dispatched_at'] is not None}

    @router.post('/bridge/batches/{token}/result')
    async def result(token:str,body:BridgeResult,authorization:str|None=Header(None)):
        db=await pool()
        bridge=await authenticate(db,authorization)
        async with db.acquire() as conn:
            batch=await conn.fetchrow('SELECT statement_id,user_id FROM bank_posting_batches WHERE token=$1 AND bridge_id=$2 AND firm_id=$3',token,bridge['id'],bridge['firm_id'])
        if not batch:
            raise HTTPException(404,'Batch unavailable')
        return await bank_posting.finish(db,bridge['firm_id'],batch['user_id'],batch['statement_id'],token,body.result,bridge_id=bridge['id'])
    @router.get('/bridge/batches/{token}/inspect')
    async def inspect(token:str,authorization:str|None=Header(None)):
        db=await pool(); bridge=await authenticate(db,authorization)
        async with db.acquire() as conn:
            row=await conn.fetchrow('SELECT * FROM bank_posting_batches WHERE token=$1 AND bridge_id=$2 AND firm_id=$3',token,bridge['id'],bridge['firm_id'])
        if not row:raise HTTPException(404,'Batch unavailable')
        return bank_posting.payload(row)

    @router.get('/bridge/batches/{token}/reconciliation')
    async def reconciliation(token:str,authorization:str|None=Header(None)):
        db=await pool();bridge=await authenticate(db,authorization)
        async with db.acquire() as conn:
            row=await conn.fetchrow('SELECT * FROM bank_posting_batches WHERE token=$1 AND bridge_id=$2 AND firm_id=$3 AND dispatch_invalidated_at IS NOT NULL',token,bridge['id'],bridge['firm_id'])
        if not row:raise HTTPException(404,'No reconciliation result')
        result=json.loads(row['result']) if isinstance(row['result'],str) else row['result']
        if not result or 'operator_reconciliation' not in result:raise HTTPException(409,'Operator reconciliation is not complete')
        return {**result,'scope':row['tally_url']+'\n'+row['company']}

    @router.post('/bridge/batches/{token}/quiesce')
    async def quiesce(token:str,authorization:str|None=Header(None)):
        db=await pool(); bridge=await authenticate(db,authorization)
        async with db.acquire() as conn,conn.transaction():
            row=await conn.fetchrow("UPDATE bank_posting_batches SET quiesced_at=NOW(),dispatch_invalidated_at=NOW(),status='uncertain' WHERE token=$1 AND bridge_id=$2 AND firm_id=$3 AND status IN ('posting','uncertain') RETURNING *",token,bridge['id'],bridge['firm_id'])
            if not row:raise HTTPException(409,'Batch cannot be reconciled')
            await conn.execute('INSERT INTO operation_audit(action,actor,details) VALUES($1,$2,$3::jsonb)','bridge_quiesced',str(bridge['id']),json.dumps({'token':token}))
        return {'token':token,'quiesced_at':row['quiesced_at'].isoformat()}
    return router
