"""Private cloud credential and a durable result outbox; never replay a dispatch."""
import base64
import ctypes
import json
import os
import sqlite3
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from app_settings import settings_path
from posting_journal import journal_path


def _protect(raw,decode=False):
    if os.name != 'nt':
        return raw
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_byte))]
    buffer=ctypes.create_string_buffer(raw)
    source=Blob(len(raw),ctypes.cast(buffer,ctypes.POINTER(ctypes.c_byte)))
    target=Blob()
    function=ctypes.windll.crypt32.CryptUnprotectData if decode else ctypes.windll.crypt32.CryptProtectData
    if not function(ctypes.byref(source),None,None,None,None,1,ctypes.byref(target)):
        raise OSError('Cannot protect bridge credential for this Windows user')
    try:
        return ctypes.string_at(target.data,target.size)
    finally:
        ctypes.windll.kernel32.LocalFree(target.data)


def save_credentials(data):
    path=settings_path().with_name('cloud-credential.json')
    path.parent.mkdir(parents=True,exist_ok=True)
    raw=base64.b64encode(_protect(json.dumps(data).encode()))
    temporary=path.with_suffix('.tmp')
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'wb') as output:
        output.write(raw); output.flush(); os.fsync(output.fileno())
    os.replace(temporary,path)


def credentials():
    try:
        return json.loads(_protect(base64.b64decode(settings_path().with_name('cloud-credential.json').read_bytes()),decode=True))
    except (OSError,ValueError):
        raise HTTPException(409,'Enroll this bridge with your firm first') from None


def cloud_schema(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS cloud_batches(token TEXT PRIMARY KEY,result TEXT,quiesced INTEGER NOT NULL DEFAULT 0)')
    columns={row[1] for row in conn.execute('PRAGMA table_info(cloud_batches)')}
    for name,kind in [('reported','INTEGER NOT NULL DEFAULT 0'),('cloud_status','TEXT')]:
        if name not in columns:conn.execute(f'ALTER TABLE cloud_batches ADD COLUMN {name} {kind}')


async def enroll(url,token,name,allowed):
    from posting_guard import exclusive
    try:
        with exclusive():
            path=journal_path()
            if path.exists():
                with sqlite3.connect(path) as conn:
                    cloud_schema(conn)
                    if conn.execute("SELECT 1 FROM cloud_batches WHERE COALESCE(cloud_status,'unknown') NOT IN ('posted','not_sent','reconciled') LIMIT 1").fetchone():
                        raise HTTPException(409,'Reconcile outstanding posting results before replacing this bridge enrollment')
            return await _enroll(url,token,name,allowed)
    except RuntimeError as exc:
        raise HTTPException(409,str(exc)) from exc


async def _enroll(url,token,name,allowed):
    url=url.rstrip('/')
    parsed=urlsplit(url)
    if url not in allowed or parsed.username or parsed.password or (parsed.scheme!='https' and parsed.hostname not in ('localhost','127.0.0.1')):
        raise HTTPException(422,'Use the configured application origin')
    async with httpx.AsyncClient(timeout=20) as client:
        response=await client.post(url+'/api/tally/bridges/enroll',json={'token':token,'name':name})
        if response.status_code!=200:
            raise HTTPException(409,'Enrollment was rejected; request a fresh enrollment code')
        data=response.json()
    save_credentials({'origin':url,'credential':data['credential'],'bridge_id':data['bridge_id']})
    return {'bridge_id':data['bridge_id'],'protocol':2}


async def post(token,execute):
    from posting_guard import exclusive
    try:
        with exclusive():
            return await _post(token,execute)
    except RuntimeError as exc:
        raise HTTPException(409,str(exc)) from exc


async def _post(token,execute):
    config=credentials()
    path=journal_path()
    path.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(path,timeout=10) as conn:
        cloud_schema(conn)
        previous=conn.execute('SELECT result,quiesced FROM cloud_batches WHERE token=?',(token,)).fetchone()
    headers={'Authorization':'Bearer '+config['credential']}
    async with httpx.AsyncClient(timeout=30) as client:
        if previous:
            if previous[1]:
                raise HTTPException(409,'Batch was quiesced for operator reconciliation')
            result=json.loads(previous[0]) if previous[0] else {'ok':False,'error':'Interrupted dispatch; operator reconciliation required','diagnostics':{}}
        else:
            claim=await client.post(config['origin']+'/api/tally/bridge/batches/'+token+'/claim',headers=headers)
            if claim.status_code!=200:
                raise HTTPException(409,'Cloud posting claim was rejected')
            batch=claim.json()
            with sqlite3.connect(path,timeout=10) as conn:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    conn.execute('INSERT INTO cloud_batches(token) VALUES(?)',(token,))
                except sqlite3.IntegrityError:
                    raise HTTPException(409,'This batch is already running; check its status') from None
            if batch.get('already_dispatched'):
                result={'ok':False,'error':'Dispatch history is missing locally; operator reconciliation required','diagnostics':{}}
            else:
                try:
                    result=await execute(batch['xml'],batch['tally_url'])
                except Exception:
                    result={'ok':False,'error':'Tally outcome is uncertain; no automatic resend','diagnostics':{}}
        with sqlite3.connect(path,timeout=10) as conn:
            conn.execute('UPDATE cloud_batches SET result=? WHERE token=?',(json.dumps(result),token))
        response=await client.post(config['origin']+'/api/tally/bridge/batches/'+token+'/result',headers=headers,json={'result':{'ok':bool(result.get('ok')),'data':result}})
        if response.status_code!=200:
            raise HTTPException(503,'Result retained locally. Check posting status to report it again without resending.')
        outcome=response.json()
        with sqlite3.connect(path) as conn:
            conn.execute('UPDATE cloud_batches SET reported=1,cloud_status=? WHERE token=?',(outcome.get('status'),token))
        return {'ok':True,'outcome':outcome}


async def retry_results_once():
    """Retry cloud acknowledgment only; no claim or Tally dispatch occurs here."""
    path=journal_path()
    if not path.exists():return
    config=credentials()
    with sqlite3.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_batches'").fetchone():return
        cloud_schema(conn)
        rows=conn.execute('SELECT token,result FROM cloud_batches WHERE result IS NOT NULL AND quiesced=0 AND reported=0 LIMIT 100').fetchall()
    async with httpx.AsyncClient(timeout=20) as client:
        for token,result in rows:
            data=json.loads(result)
            response=await client.post(config['origin']+'/api/tally/bridge/batches/'+token+'/result',headers={'Authorization':'Bearer '+config['credential']},json={'result':{'ok':bool(data.get('ok')),'data':data}})
            if response.status_code==200:
                with sqlite3.connect(path) as conn:conn.execute('UPDATE cloud_batches SET reported=1,cloud_status=? WHERE token=?',(response.json().get('status'),token))


async def retry_results():
    import asyncio
    while True:
        try:await retry_results_once()
        except (HTTPException,httpx.HTTPError,OSError,ValueError,sqlite3.Error):pass
        await asyncio.sleep(30)
