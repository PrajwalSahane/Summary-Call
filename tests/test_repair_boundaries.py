"""Failure boundaries for migration, evidence, paid retries, and restoration."""
import asyncio
import hashlib
import io
import json
import uuid
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from accounting import durable_jobs, entitlements as ent, identity, processing
from test_bank_review import bank_db as bank_db
from test_phased_repairs import mail_config as mail_config


@pytest.mark.asyncio
async def test_lost_commit_ack_preserves_completed_statement_and_evidence(billing_db,tmp_path,monkeypatch):
    from test_secure_billing import statement
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    job,_=await ent.admit(billing_db.pool,7,11,10,'lost-commit-ack','synthetic','bank')
    filename=f"billing-{job['id']}-source.csv"
    source=tmp_path/filename;source.write_bytes(b'original synthetic evidence')
    item=statement();item['file_name']=filename
    finish=ent.finish
    async def committed_then_disconnected(*args):
        await finish(*args)
        raise ConnectionError('synthetic lost commit acknowledgment')
    monkeypatch.setattr(ent,'finish',committed_then_disconnected)
    with pytest.raises(ConnectionError):
        await processing.run(billing_db.pool,job,AsyncMock(return_value=[item]))
    assert source.read_bytes()==b'original synthetic evidence'
    async with billing_db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT state FROM billing_jobs WHERE id=$1',job['id'])=='complete'
        assert await conn.fetchval('SELECT file_name FROM statements')==filename
        assert await conn.fetchval('SELECT count(*) FROM billing_usage')==1
    assert not await processing.cleanup_unreferenced_sources(billing_db.pool,job['id'])


@pytest.mark.asyncio
async def test_unknown_database_state_never_calls_filesystem_cleanup(monkeypatch):
    cleanup=Mock()
    monkeypatch.setattr(processing,'cleanup_bank_sources',cleanup)
    monkeypatch.setattr(ent,'fail',AsyncMock(side_effect=ConnectionError()))
    pool=Mock();pool.acquire.side_effect=ConnectionError()
    with pytest.raises(ValueError):
        await processing.run(pool,{'id':str(uuid.uuid4()),'kind':'bank'},AsyncMock(side_effect=ValueError('synthetic')))
    cleanup.assert_not_called()


@pytest.mark.asyncio
async def test_stale_worker_failure_cannot_overwrite_a_new_lease(billing_db):
    pool=billing_db.pool
    job,_=await ent.admit(pool,7,11,10,'lease-fence','synthetic','bank')
    context=durable_jobs.current_job.set((pool,{**job,'lease_generation':1}))
    try:
        async with pool.acquire() as conn:
            await conn.execute('UPDATE billing_jobs SET lease_generation=2 WHERE id=$1',job['id'])
        assert await ent.fail(pool,job['id']) is None
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT state FROM billing_jobs WHERE id=$1',job['id'])=='processing'
            with pytest.raises(HTTPException):await durable_jobs.ensure_current(conn,job['id'])
    finally:durable_jobs.current_job.reset(context)


@pytest.mark.asyncio
async def test_unknown_attempt_requires_consent_even_after_cancellation(billing_db):
    pool=billing_db.pool
    job,_=await ent.admit(pool,7,11,10,'unknown-old','synthetic','bank')
    async with pool.acquire() as conn:
        await conn.execute("UPDATE billing_jobs SET state='cancelled',lease_until=NOW() WHERE id=$1",job['id'])
        await conn.execute("INSERT INTO provider_attempts(id,job_id,firm_id,company_id,stage,provider,state) VALUES($1,$2,7,10,'summary','synthetic','unknown')",uuid.uuid4(),job['id'])
    with pytest.raises(HTTPException) as caught:
        await ent.admit(pool,7,11,10,'unknown-new','synthetic','bank')
    assert caught.value.detail['action']=='review_jobs'
    retry,fresh=await ent.admit(pool,7,11,10,'confirmed-new','synthetic','bank',accept_possible_charge=True)
    assert fresh and retry['id']!=job['id']


@pytest.mark.asyncio
async def test_explicit_google_link_requires_verified_mail_and_fresh_password(billing_db,mail_config):
    import security
    from accounting.identity_api import create_router
    pool=billing_db.pool
    async with pool.acquire() as conn:await conn.execute('UPDATE users SET password=$1 WHERE id=11',security.hash_password('synthetic fresh password'))
    user=await billing_db.database.get_user_by_id(11)
    access,_=await identity.issue_session(pool,user)
    async def login_response(updated,email):
        token,refresh=await identity.issue_session(pool,updated)
        return {'token':token,'_refresh':refresh}
    app=FastAPI();app.include_router(create_router(AsyncMock(return_value=pool),AsyncMock(return_value={'user_id':11,'firm_id':7}),AsyncMock(),AsyncMock(),
        AsyncMock(return_value={'email':user['email'],'sub':'synthetic-google-sub','email_verified':True}),login_response))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        assert (await client.post('/api/auth/google/link',json={'id_token':'synthetic','password':'wrong'})).status_code==403
        response=await client.post('/api/auth/google/link',json={'id_token':'synthetic','password':'synthetic fresh password'})
        assert response.status_code==200 and 'refresh_token' not in response.json()
        assert 'HttpOnly' in response.headers['set-cookie'] and 'SameSite=strict' in response.headers['set-cookie']
        assert not await identity.session_valid(pool,security.decode_access_token(access))
        assert (await client.post('/api/auth/logout',headers={'Origin':'https://hostile.invalid'})).status_code==403
        assert (await client.post('/api/auth/logout',headers={'Origin':'http://localhost:5173'})).status_code==200
        assert not await identity.session_valid(pool,security.decode_access_token(response.json()['token']))


@pytest.mark.asyncio
async def test_referenced_user_is_tombstoned_without_erasing_audit(bank_db):
    pool,db=bank_db
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO users(id,first_name,last_name,email,password,role,firm_id) VALUES(3,'Another','Admin','another-admin@example.test','unused','admin',1)")
        await conn.execute("INSERT INTO bank_review_events(firm_id,user_id,statement_id,action,details) VALUES(1,1,1,'synthetic','{}')")
    await db.delete_user(1)
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT deleted_at IS NOT NULL AND is_active=0 FROM users WHERE id=1')
        assert await conn.fetchval('SELECT user_id FROM bank_review_events LIMIT 1')==1
    with pytest.raises(ValueError):await db.delete_user(3)


def test_workbook_omissions_precision_and_account_context():
    from openpyxl import Workbook
    from accounting.imports import bank_import,ImportProblem
    header=['Date','Narration','Debit','Credit','Balance','Account','Currency']
    row=['2026-04-01','Synthetic debit','1.00','','9.00','123456','INR']
    workbook=Workbook();workbook.active.title='Transactions';workbook.active.append(header);workbook.active.append(row)
    workbook.create_sheet('Unrecognized').append(['Unfamiliar nonempty data'])
    late=workbook.create_sheet('Late header')
    for _ in range(51):late.append(['Statement notes'])
    late.append(header);late.append(row)
    stream=io.BytesIO();workbook.save(stream)
    parsed=bank_import(stream.getvalue(),'synthetic.xlsx')
    assert parsed['transactions'][0]['source_sheet']=='Transactions'
    assert parsed['transactions'][0]['source_row']==2
    coverage=parsed['validation_report']['sheet_coverage']
    assert len(coverage)==3 and all(item['nonempty'] for item in coverage)
    assert all(not item['parsed'] for item in coverage[1:])
    assert parsed['validation_report']['tabular_context_required']
    for data in (b'Date,Narration,Debit,Balance\n2026-04-01,Synthetic,1.005,8.995',
                 b'Date,Narration,Debit,Currency\n2026-04-01,Synthetic,1,USD',
                 b'Date,Narration,Debit,Account\n2026-04-01,Synthetic,1,123\n2026-04-02,Synthetic,1,456'):
        with pytest.raises(ImportProblem):bank_import(data,'synthetic.csv')


@pytest.mark.asyncio
@pytest.mark.parametrize('extension',['csv','xls','xlsx','pdf'])
async def test_original_download_is_exact_and_firm_authorized(bank_db,tmp_path,extension):
    from accounting.retention import create_router
    pool,_=bank_db
    source=tmp_path/('exact.'+extension);raw=b'exact synthetic original';source.write_bytes(raw)
    async with pool.acquire() as conn:
        await conn.execute('UPDATE statements SET original_source=$1,original_source_sha256=$2 WHERE id=1',source.name,hashlib.sha256(raw).hexdigest())
    caller=AsyncMock(return_value={'user_id':1,'firm_id':1})
    app=FastAPI();app.include_router(create_router(AsyncMock(return_value=pool),caller,lambda info:info['firm_id']))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        assert (await client.get('/api/statements/1/source')).content==raw
        caller.return_value={'user_id':2,'firm_id':2}
        assert (await client.get('/api/statements/1/source')).status_code==404
        caller.return_value={'user_id':1,'firm_id':1};source.write_bytes(b'changed')
        assert (await client.get('/api/statements/1/source')).status_code==409


@pytest.mark.asyncio
async def test_restore_before_deadline_and_failed_purge_retry(bank_db,tmp_path,monkeypatch):
    from pathlib import Path
    from accounting.retention import create_router,cleanup
    pool,db=bank_db
    await db.delete_statement(1)
    app=FastAPI();app.include_router(create_router(AsyncMock(return_value=pool),AsyncMock(return_value={'user_id':1,'firm_id':1}),lambda info:info['firm_id']))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        assert (await client.post('/api/deleted-statements/1/restore')).status_code==200
        await db.delete_statement(1)
        async with pool.acquire() as conn:await conn.execute("UPDATE statements SET deleted_at=NOW()-INTERVAL '30 days' WHERE id=1")
        assert (await client.post('/api/deleted-statements/1/restore')).status_code==409
    unlink=Path.unlink
    def fail(path,*args,**kwargs):
        if path.name=='qa.csv':raise OSError('synthetic disk failure')
        return unlink(path,*args,**kwargs)
    monkeypatch.setattr(Path,'unlink',fail)
    await cleanup(pool)
    async with pool.acquire() as conn:assert await conn.fetchval('SELECT source_purged_at FROM statements WHERE id=1') is None
    monkeypatch.setattr(Path,'unlink',unlink)
    await cleanup(pool)
    assert not (tmp_path/'qa.csv').exists()


def test_backup_verification_detects_missing_or_changed_sources(tmp_path):
    from accounting.backup import hashes,verify
    root=tmp_path/'sources';root.mkdir();(root/'synthetic.csv').write_bytes(b'original')
    manifest=tmp_path/'manifest.json';manifest.write_text(json.dumps({'sources':hashes(root)}))
    assert verify(root,manifest)==1
    (root/'synthetic.csv').write_bytes(b'changed')
    with pytest.raises(ValueError):verify(root,manifest)


@pytest.mark.asyncio
async def test_blocking_auth_does_not_block_the_event_loop():
    import threading
    from accounting.auth_work import run
    started=threading.Event();release=threading.Event()
    def slow():started.set();release.wait(2);return 'finished'
    task=asyncio.create_task(run(slow))
    try:
        for _ in range(100):
            if started.is_set():break
            await asyncio.sleep(.001)
        assert started.is_set() and not task.done()
    finally:release.set()
    assert await task=='finished'


@pytest.mark.asyncio
async def test_legacy_identity_migration_reports_collisions_and_preserves_membership(billing_db):
    from accounting import repair_schema
    from contextlib import asynccontextmanager
    schema='legacy_repair_'+uuid.uuid4().hex
    async with billing_db.pool.acquire() as conn,conn.transaction():
        await conn.execute(f'CREATE SCHEMA {schema}')
        await conn.execute(f'SET LOCAL search_path TO {schema}')
        await conn.execute('''CREATE TABLE firms(id int PRIMARY KEY);
            CREATE TABLE users(id int PRIMARY KEY,email text,password text,google_sub text,session_version int DEFAULT 0,firm_id int REFERENCES firms(id));
            CREATE TABLE companies(id int PRIMARY KEY);
            CREATE TABLE statements(id int PRIMARY KEY);
            CREATE TABLE transactions(id int PRIMARY KEY,tx_date text,narration text,cheque_no text,direction text,amount numeric,balance numeric);
            CREATE TABLE bank_posting_batches(token text PRIMARY KEY);
            CREATE TABLE billing_jobs(id text PRIMARY KEY,kind text,state text);
            INSERT INTO firms VALUES(7);
            INSERT INTO users VALUES(1,'Owner@example.test','first',NULL,0,7),(2,' owner@EXAMPLE.test ','second',NULL,0,7),(3,'google@example.test','legacy-password','google-sub',0,7);''')
        @asynccontextmanager
        async def acquire():yield conn
        local_pool=Mock(acquire=acquire)
        await repair_schema.initialize(local_pool)
        await repair_schema.initialize(local_pool)
        rows=await conn.fetch('SELECT * FROM users ORDER BY id')
        assert rows[0]['identity_conflict'] and rows[1]['identity_conflict']
        assert rows[2]['password']=='' and rows[2]['session_version']==1
        assert [row['id'] for row in rows]==[1,2,3] and all(row['firm_id']==7 for row in rows)
        await conn.execute(f'DROP SCHEMA {schema} CASCADE')


@pytest.mark.asyncio
async def test_resend_verification_replaces_token_without_creating_identity(billing_db,mail_config):
    pool=billing_db.pool
    fields=dict(email='pending@example.test',first_name='Synthetic',firm_name='New synthetic firm')
    await identity.request_registration(pool,fields)
    async with pool.acquire() as conn:old=await conn.fetchval("SELECT id FROM auth_challenges WHERE email='pending@example.test'")
    await identity.resend_verification(pool,fields['email'])
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT consumed_at IS NOT NULL FROM auth_challenges WHERE id=$1',old)
        assert await conn.fetchval("SELECT count(*) FROM auth_challenges WHERE email='pending@example.test' AND consumed_at IS NULL")==1
        assert not await conn.fetchval("SELECT 1 FROM users WHERE email='pending@example.test'")


@pytest.mark.asyncio
async def test_recovery_session_cannot_authorize_application_access(billing_db,mail_config):
    import security
    pool=billing_db.pool
    async with pool.acquire() as conn:await conn.execute('UPDATE users SET email_verified_at=NULL WHERE id=11')
    user=await billing_db.database.get_user_by_id(11)
    result=await identity.recovery_session(pool,user)
    claims=security.decode_access_token(result['recovery_token'])
    assert not await identity.session_valid(pool,claims)
    await identity.request_recovery(pool,user['email'],claims)
    with pytest.raises(HTTPException):await identity.request_recovery(pool,'other@example.test',claims)
    async with pool.acquire() as conn:
        challenge=await conn.fetchval('SELECT id FROM auth_challenges WHERE user_id=11 AND consumed_at IS NULL')
    await identity.complete_challenge(pool,identity.challenge_token(challenge),'a fresh verified password')
    with pytest.raises(HTTPException):await identity.request_recovery(pool,user['email'],claims)


@pytest.mark.asyncio
async def test_summary_admission_kill_switch_posting_race_and_discarded_usage(bank_db,tmp_path,monkeypatch):
    from accounting import extraction_review,config_extraction,bank_posting,bank_review
    from test_bank_posting import prepare,verified
    from test_extraction_review import statement
    pool,_=bank_db
    revisions=await verified(pool)
    path=statement(tmp_path/'summary.pdf')
    async with pool.acquire() as conn:
        report=ent.json_value(await conn.fetchval('SELECT validation_report_json FROM statements WHERE id=1'))
        report['review']['source_sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
        await conn.execute("UPDATE statements SET file_name='summary.pdf',validation_report_json=$1 WHERE id=1",json.dumps(report))
        revision=await conn.fetchval('SELECT review_revision FROM statements WHERE id=1')
    monkeypatch.setenv('BILLING_PROCESSING_ENABLED','false')
    with pytest.raises(HTTPException) as caught:await extraction_review.queue_summary(pool,1,1,1,revision)
    assert caught.value.status_code==503
    monkeypatch.setenv('BILLING_PROCESSING_ENABLED','true')
    admitted=await extraction_review.queue_summary(pool,1,1,1,revision)
    with pytest.raises(bank_review.ReviewConflict):await extraction_review.queue_summary(pool,1,1,1,revision)
    with pytest.raises(bank_posting.PostingConflict,match='summary'):await prepare(pool,revisions)
    started,release=asyncio.Event(),asyncio.Event()
    async def provider(*args,**kwargs):
        attempt=await durable_jobs.provider_start('summary',{'provider':'synthetic'})
        started.set();await release.wait()
        await durable_jobs.provider_finish(attempt,{'_summary':{'requests':1,'tokens':{'prompt':17,'output':1,'thinking':0},'cost_usd':'0.001'}})
        return None,[]
    monkeypatch.setattr(config_extraction,'summary_only',provider)
    task=asyncio.create_task(durable_jobs.worker_once(pool))
    try:
        await asyncio.wait_for(started.wait(),5)
        async with pool.acquire() as conn:await conn.execute('UPDATE statements SET review_revision=review_revision+1 WHERE id=1')
    finally:release.set()
    await task
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT state FROM billing_jobs WHERE id=$1',admitted['job_id'])=='failed'
        assert await conn.fetchval('SELECT input_tokens FROM accounting_usage_calls WHERE run_id=$1','accounting-job-'+admitted['job_id'])==17
        assert await conn.fetchval('SELECT count(*) FROM billing_usage')==0


@pytest.mark.asyncio
async def test_cancelled_queued_job_never_invokes_provider(billing_db,tmp_path,monkeypatch):
    from accounting.jobs_api import create_router
    pool=billing_db.pool;monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    job,_=await ent.admit(pool,7,11,10,'cancel-queued','synthetic','bank')
    await durable_jobs.enqueue(pool,job,[('source.csv',b'synthetic source')],'Synthetic')
    app=FastAPI();app.include_router(create_router(AsyncMock(return_value=pool),AsyncMock(return_value={'user_id':11,'firm_id':7}),lambda info:info['firm_id']))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        assert (await client.post('/api/billing/jobs/'+job['id']+'/cancel')).json()['status']=='cancelled'
        assert (await client.post('/api/billing/jobs/'+job['id']+'/retry',json={'accept_possible_charge':False})).status_code==409
    assert not await durable_jobs.worker_once(pool)
    async with pool.acquire() as conn:assert await conn.fetchval('SELECT count(*) FROM provider_attempts')==0


@pytest.mark.asyncio
async def test_readiness_requires_schema_storage_and_both_worker_heartbeats(billing_db,tmp_path,monkeypatch):
    from accounting import operations
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    with pytest.raises(HTTPException) as caught:await operations.readiness(billing_db.pool)
    assert caught.value.status_code==503
    await operations.record(billing_db.pool,'processing_worker')
    await operations.record(billing_db.pool,'billing_worker')
    assert (await operations.readiness(billing_db.pool))['ok']
    monkeypatch.setattr(operations,'check_disk',Mock(side_effect=OSError('synthetic storage failure')))
    with pytest.raises(HTTPException):await operations.readiness(billing_db.pool)


@pytest.mark.asyncio
async def test_completed_job_orphan_derivatives_purge_only_after_retained_source(billing_db,tmp_path,monkeypatch):
    from accounting.retention import cleanup
    from test_secure_billing import statement
    monkeypatch.setenv('DOCS_DIR',str(tmp_path));pool=billing_db.pool
    job,_=await ent.admit(pool,7,11,10,'retention-job','synthetic','bank')
    name=f"billing-{job['id']}-source.csv"
    item=statement();item['file_name']=name
    (tmp_path/name).write_bytes(b'exact source')
    derivative=tmp_path/f"billing-{job['id']}-interrupted-derivative.csv";derivative.write_bytes(b'earlier local stage')
    result=await ent.finish(pool,job['id'],[item],processing.persist)
    assert not await processing.cleanup_unreferenced_sources(pool,job['id'])
    await billing_db.database.delete_statement(result['result'][0]['id'])
    async with pool.acquire() as conn:
        await conn.execute("UPDATE statements SET deleted_at=NOW()-INTERVAL '31 days'")
        await conn.execute("UPDATE billing_jobs SET lease_until=NOW()-INTERVAL '1 day',expires_at=NOW()-INTERVAL '1 day'")
    await cleanup(pool)
    await ent.maintenance(pool)
    assert not (tmp_path/name).exists() and not derivative.exists()


def test_deployment_rejects_multiple_instances(monkeypatch):
    from accounting.operations import validate_deployment
    monkeypatch.setenv('APP_INSTANCES','2')
    with pytest.raises(RuntimeError,match='APP_INSTANCES|one persistent'):validate_deployment()


@pytest.mark.asyncio
async def test_verification_completion_and_resend_share_a_deadlock_free_lock_order(billing_db,mail_config):
    pool=billing_db.pool;email='resend-race@example.test'
    await identity.request_registration(pool,dict(email=email,first_name='Synthetic',firm_name='Race test'))
    async with pool.acquire() as conn:
        challenge=await conn.fetchval('SELECT id FROM auth_challenges WHERE email=$1',email)
        transaction=conn.transaction();await transaction.start()
        await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))','identity:'+email)
        resend=asyncio.create_task(identity.resend_verification(pool,email))
        await asyncio.sleep(.02)
        complete=asyncio.create_task(identity.complete_challenge(pool,identity.challenge_token(challenge),'synthetic fresh password'))
        await asyncio.sleep(.02)
        await transaction.commit()
    results=await asyncio.wait_for(asyncio.gather(resend,complete,return_exceptions=True),5)
    assert all(isinstance(result,(dict,HTTPException)) for result in results),results
