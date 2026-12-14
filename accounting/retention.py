"""Thirty-day draft restoration and reference-aware source cleanup."""
import asyncio
import json
import hashlib
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse

from settings import get_settings


def source_path(name):
    root=Path(get_settings().DOCS_DIR).resolve()
    if not name or Path(name).name!=name or '\\' in name:
        raise HTTPException(404,'Source unavailable')
    path=(root/name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404,'Source unavailable')
    return path


async def cleanup(pool):
    async with pool.acquire() as conn:
        if await conn.fetchval('SELECT mutations_paused FROM operation_control WHERE id=1'):
            return
        ids=await conn.fetch("SELECT id FROM statements WHERE deleted_at<NOW()-INTERVAL '30 days' AND source_purged_at IS NULL ORDER BY id LIMIT 100")
    for item in ids:
        try:
            async with pool.acquire() as conn,conn.transaction():
                row=await conn.fetchrow("SELECT * FROM statements WHERE id=$1 AND deleted_at<NOW()-INTERVAL '30 days' AND source_purged_at IS NULL FOR UPDATE",item['id'])
                if not row:
                    continue
                if await conn.fetchval('SELECT 1 FROM transactions WHERE statement_id=$1 AND (posting_batch_id IS NOT NULL OR tally_synced=1 OR tally_pushed_at IS NOT NULL) LIMIT 1',row['id']):
                    continue
                root=Path(get_settings().DOCS_DIR).resolve()
                names={row['file_name'],row['file_name']+'.encrypted'}
                if row['original_source']:
                    names.add(row['original_source'])
                    if row['original_source'].endswith('.encrypted'):
                        names.add(row['original_source'].removesuffix('.encrypted'))
                for name in names:
                    if await conn.fetchval("SELECT 1 FROM statements WHERE id<>$1 AND (file_name=$2 OR original_source=$2 OR original_source=$2||'.encrypted') AND source_purged_at IS NULL LIMIT 1",row['id'],name):
                        continue
                    if await conn.fetchval("SELECT 1 FROM billing_jobs WHERE state IN ('queued','processing','held','retry_required') AND position($1 in input_manifest::text)>0 LIMIT 1",name):
                        continue
                    path=(root/name).resolve()
                    if Path(name).name!=name or not path.is_relative_to(root):
                        raise OSError('Invalid source path')
                    await asyncio.to_thread(path.unlink,missing_ok=True)
                from accounting.extraction_diagnostics import delete_source
                await asyncio.to_thread(delete_source,row['file_name'])
                await conn.execute('UPDATE statements SET source_purged_at=NOW() WHERE id=$1',row['id'])
                await conn.execute('INSERT INTO operation_audit(action,actor,details) VALUES($1,$2,$3::jsonb)','draft_source_purged','retention',json.dumps({'statement_id':row['id']}))
        except OSError:
            # Retain the tombstone and retry independently on the next sweep.
            continue


def create_router(pool,caller,require_firm):
    router=APIRouter(prefix='/api')

    @router.get('/deleted-statements')
    async def deleted(authorization:str|None=Header(None)):
        firm=require_firm(await caller(authorization))
        async with (await pool()).acquire() as conn:
            rows=await conn.fetch('''SELECT s.id,s.file_name,s.deleted_at,s.source_purged_at,s.deleted_at+INTERVAL '30 days' AS restore_until
                FROM statements s JOIN companies c ON c.id=s.company_id WHERE c.firm_id=$1 AND s.deleted_at IS NOT NULL ORDER BY s.deleted_at DESC LIMIT 100''',firm)
        return {'items':[dict(r) for r in rows]}

    @router.post('/deleted-statements/{statement_id}/restore')
    async def restore(statement_id:int,authorization:str|None=Header(None)):
        info=await caller(authorization)
        firm=require_firm(info)
        async with (await pool()).acquire() as conn,conn.transaction():
            row=await conn.fetchrow('''SELECT s.* FROM statements s JOIN companies c ON c.id=s.company_id WHERE s.id=$1 AND c.firm_id=$2
                AND c.deleted_at IS NULL AND s.deleted_at>NOW()-INTERVAL '30 days' AND s.source_purged_at IS NULL FOR UPDATE OF s''',statement_id,firm)
            if not row:
                raise HTTPException(409,'Draft cannot be restored after its retention period')
            source_path(row['file_name'])
            await conn.execute('UPDATE statements SET deleted_at=NULL WHERE id=$1',statement_id)
            await conn.execute('INSERT INTO bank_review_events(firm_id,user_id,statement_id,action,details) VALUES($1,$2,$3,$4,$5::jsonb)',firm,info['user_id'],statement_id,'statement_restored','{}')
        return {'ok':True}

    @router.get('/statements/{statement_id}/source')
    async def source(statement_id:int,authorization:str|None=Header(None)):
        firm=require_firm(await caller(authorization))
        async with (await pool()).acquire() as conn:
            row=await conn.fetchrow('''SELECT s.file_name,s.original_source,s.original_source_sha256 FROM statements s JOIN companies c ON c.id=s.company_id
                WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL AND c.deleted_at IS NULL''',statement_id,firm)
        if not row:
            raise HTTPException(404,'Source unavailable')
        path=source_path(row['file_name'])
        encrypted=Path(str(path)+'.encrypted')
        original=source_path(row['original_source']) if row['original_source'] else encrypted if encrypted.is_file() else path
        if row['original_source_sha256'] and await asyncio.to_thread(lambda:hashlib.sha256(original.read_bytes()).hexdigest()) != row['original_source_sha256']:
            raise HTTPException(409,'Original source hash mismatch; contact an operator')
        return FileResponse(original,filename=path.name,media_type='application/octet-stream',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
    return router
