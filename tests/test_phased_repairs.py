"""Expected-safe behavior for the October failure audit; synthetic PostgreSQL only."""
import asyncio
import hashlib
import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from unittest.mock import AsyncMock

import security
from accounting import identity, durable_jobs, bank_review, bank_posting, entitlements as ent
from accounting.bridge_api import create_router
from test_bank_review import bank_db as bank_db
from test_bank_posting import verified, prepare, accepted

@pytest.fixture
def mail_config(monkeypatch):
    for key,value in {'SMTP_HOST':'smtp.example.invalid','SMTP_USERNAME':'test','SMTP_PASSWORD':'synthetic','SMTP_FROM':'qa@example.invalid','APP_SECRET_KEY':'synthetic-repair-secret-'*3}.items():
        monkeypatch.setenv(key,value)


@pytest.mark.asyncio
async def test_pending_signup_is_canonical_single_use_and_never_stores_password(billing_db,mail_config):
    pool=billing_db.pool
    fields=dict(first_name='New',last_name='Owner',email=' Mixed@Example.test ',mobile='',password='unused-pending-secret',firm_name='New firm')
    await asyncio.gather(identity.request_registration(pool,fields),identity.request_registration(pool,{**fields,'email':'mixed@example.test'}))
    async with pool.acquire() as conn:
        assert not await conn.fetchval("SELECT 1 FROM users WHERE lower(email)='mixed@example.test'")
        row=await conn.fetchrow("SELECT * FROM auth_challenges WHERE email='mixed@example.test' AND consumed_at IS NULL")
        assert 'password' not in ent.json_value(row['payload'])
    token=identity.challenge_token(row['id'])
    assert identity.digest(token)==row['digest']
    await identity.complete_challenge(pool,token,' meaningful spaces ')
    with pytest.raises(HTTPException):await identity.complete_challenge(pool,token,'second password')
    async with pool.acquire() as conn:
        user=await conn.fetchrow("SELECT * FROM users WHERE email='mixed@example.test'")
        assert user['email_verified_at'] and user['firm_id']
        assert security.verify_password(user['password'],' meaningful spaces ')[0]
        assert not security.verify_password(user['password'],'meaningful spaces')[0]


@pytest.mark.asyncio
async def test_refresh_rotation_reuse_revokes_family_and_legacy_jwt_is_rejected(billing_db,mail_config):
    pool=billing_db.pool
    user=await billing_db.database.get_user_by_id(11)
    access,refresh=await identity.issue_session(pool,user)
    claims=security.decode_access_token(access)
    assert await identity.session_valid(pool,claims)
    access2,refresh2,ttl=await identity.rotate_session(pool,refresh)
    assert refresh2!=refresh and ttl>0
    assert await identity.session_valid(pool,security.decode_access_token(access2))
    with pytest.raises(HTTPException):await identity.rotate_session(pool,refresh)
    assert not await identity.session_valid(pool,claims)
    with pytest.raises(HTTPException):await identity.rotate_session(pool,refresh2)
    assert not await identity.session_valid(pool,security.decode_access_token(security.create_access_token(11,user['email'])))


@pytest.mark.asyncio
async def test_reset_expires_and_revokes_every_session_and_challenge(billing_db,mail_config):
    pool=billing_db.pool
    user=await billing_db.database.get_user_by_id(11)
    access,_=await identity.issue_session(pool,user)
    await identity.request_recovery(pool,user['email'])
    async with pool.acquire() as conn:
        row=await conn.fetchrow('SELECT * FROM auth_challenges WHERE user_id=11')
        await conn.execute("UPDATE auth_challenges SET expires_at=NOW()-INTERVAL '1 second'")
    with pytest.raises(HTTPException):await identity.complete_challenge(pool,identity.challenge_token(row['id']),'new-long-password')
    await identity.request_recovery(pool,user['email'])
    async with pool.acquire() as conn:
        row=await conn.fetchrow('SELECT * FROM auth_challenges WHERE user_id=11 AND consumed_at IS NULL')
    await identity.complete_challenge(pool,identity.challenge_token(row['id']),'new-long-password')
    assert not await identity.session_valid(pool,security.decode_access_token(access))
    async with pool.acquire() as conn:assert not await conn.fetchval('SELECT 1 FROM auth_challenges WHERE user_id=11 AND consumed_at IS NULL')


@pytest.mark.asyncio
async def test_recipient_bound_invitation_consumes_once(billing_db,mail_config):
    pool=billing_db.pool
    result=await identity.invite(pool,7,11,'New@Example.test')
    token=identity.challenge_token(result['id'])
    async with pool.acquire() as conn,conn.transaction():
        with pytest.raises(HTTPException):await identity.consume_invitation(conn,token,'other@example.test')
        assert (await identity.consume_invitation(conn,token,'new@example.test'))['firm_id']==7
        with pytest.raises(HTTPException):await identity.consume_invitation(conn,token,'new@example.test')


@pytest.mark.asyncio
async def test_bridge_enrollment_expiry_reuse_revocation_and_cross_firm(billing_db):
    pool=billing_db.pool
    caller=AsyncMock(return_value={'user_id':11,'firm_id':7})
    admin=AsyncMock(return_value=(7,{'id':11}))
    app=FastAPI();app.include_router(create_router(AsyncMock(return_value=pool),caller,admin))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        code=(await client.post('/api/tally/bridges/enrollment')).json()['token']
        enrolled=await client.post('/api/tally/bridges/enroll',json={'token':code,'name':'Synthetic bridge'})
        assert enrolled.status_code==200
        body=enrolled.json()
        assert (await client.post('/api/tally/bridges/enroll',json={'token':code,'name':'Replay'})).status_code==401
        headers={'Authorization':'Bearer '+body['credential']}
        assert (await client.post('/api/tally/bridge/batches/unknown/claim',headers=headers)).status_code==409
        assert (await client.post('/api/tally/bridge/batches/unknown/claim')).status_code==401
        async with pool.acquire() as conn:
            stored=await conn.fetchval('SELECT credential_digest FROM firm_bridges WHERE id=$1',uuid.UUID(body['bridge_id']))
            assert stored==identity.digest(body['credential']) and stored!=body['credential']
        await client.delete('/api/tally/bridges/'+body['bridge_id'])
        assert (await client.post('/api/tally/bridge/batches/unknown/claim',headers=headers)).status_code==401
        code=(await client.post('/api/tally/bridges/enrollment')).json()['token']
        async with pool.acquire() as conn:await conn.execute("UPDATE bridge_enrollments SET expires_at=NOW()-INTERVAL '1 second'")
        assert (await client.post('/api/tally/bridges/enroll',json={'token':code,'name':'Expired'})).status_code==401


@pytest.mark.asyncio
async def test_account_mapping_wrong_ledger_and_revision_block_posting(bank_db):
    pool,_=bank_db
    revisions=await verified(pool)
    async with pool.acquire() as conn:await conn.execute("UPDATE company_bank_accounts SET tally_ledger='Other bank',revision=2 WHERE id=1")
    with pytest.raises(bank_posting.PostingConflict):await prepare(pool,revisions)
    async with pool.acquire() as conn:await conn.execute('UPDATE statements SET bank_account_revision=2 WHERE id=1')
    batch = await prepare(pool, revisions)
    assert '<LEDGERNAME>Other bank</LEDGERNAME>' in batch['xml']
    assert '<LEDGERNAME>QA Bank</LEDGERNAME>' not in batch['xml']


@pytest.mark.asyncio
async def test_old_bridge_and_browser_cannot_attest_success(bank_db):
    pool,_=bank_db
    revisions=await verified(pool)
    batch=await prepare(pool,revisions)
    with pytest.raises(bank_posting.PostingConflict):await bank_posting.finish(pool,1,1,1,batch['token'],accepted())
    async with pool.acquire() as conn:await conn.execute('UPDATE firm_bridges SET revoked_at=NOW()')
    with pytest.raises(bank_posting.PostingConflict):await bank_posting.finish(pool,1,1,1,batch['token'],accepted(),bridge_id='00000000-0000-0000-0000-000000000001')
    assert (await bank_posting.pending(pool,1,1))[0]['status']=='posting'


@pytest.mark.asyncio
async def test_pagination_conflict_after_row_edit_and_soft_delete(bank_db):
    pool,db=bank_db
    first=await bank_review.listing(pool,1,1)
    await bank_review.mutate(pool,1,1,{1:1},{'narration':'Changed'})
    with pytest.raises(bank_review.ReviewConflict):await bank_review.listing(pool,1,1,page=2,data_revision=first['data_revision'])
    await db.delete_statement(1)
    with pytest.raises(bank_review.ReviewConflict):await bank_review.mutate(pool,1,1,{2:1},{'ledger':'New'})
    assert await db.statement_firm_id(1) is None
    async with pool.acquire() as conn:assert await conn.fetchval('SELECT count(*) FROM transactions WHERE statement_id=1')==120


@pytest.mark.asyncio
async def test_unknown_provider_dispatch_survives_restart_without_redispatch(billing_db,tmp_path,monkeypatch):
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    pool=billing_db.pool
    job,_=await ent.admit(pool,7,11,10,str(uuid.uuid4()),'synthetic','bank',0,4)
    job=await durable_jobs.enqueue(pool,job,[('source.csv',b'test')],'QA')
    manifest=ent.json_value(job['input_manifest'])
    assert hashlib.sha256((tmp_path/manifest['files'][0]['path']).read_bytes()).hexdigest()==manifest['files'][0]['sha256']
    async with pool.acquire() as conn:
        job=dict(await conn.fetchrow("UPDATE billing_jobs SET state='processing',lease_generation=1,lease_until=NOW()-INTERVAL '1 second' WHERE id=$1 RETURNING *",job['id']))
        await conn.execute("INSERT INTO provider_attempts(id,job_id,firm_id,company_id,stage,provider) VALUES($1,$2,7,10,'summary','synthetic')",uuid.uuid4(),job['id'])
    await durable_jobs.recover(pool)
    async with pool.acquire() as conn:
        saved=await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1',job['id'])
        assert saved['state']=='retry_required' and saved['lease_generation']==2
        context=durable_jobs.current_job.set((pool,job))
        try:
            with pytest.raises(HTTPException):await durable_jobs.ensure_current(conn,job['id'])
        finally:durable_jobs.current_job.reset(context)
    assert not await durable_jobs.worker_once(pool)


@pytest.mark.asyncio
async def test_usage_aggregation_has_no_ten_thousand_statement_ceiling(billing_db):
    pool=billing_db.pool
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO statements(company_id,file_name,genai_prompt_tokens) SELECT 10,'synthetic-'||n||'.csv',3 FROM generate_series(1,10005) n")
        summary=await conn.fetchrow('SELECT count(*) AS runs,sum(input_tokens) AS tokens FROM accounting_usage_runs WHERE firm_id=7')
    assert summary['runs']==10005 and summary['tokens']==30015


@pytest.mark.parametrize('password',[' '*12,'\t'*12,'\n'*12])
def test_whitespace_passwords_rejected(password):
    with pytest.raises(HTTPException):identity.password_check(password)

@pytest.mark.asyncio
async def test_duplicates_are_revision_bound_and_cannot_bypass_pending(bank_db):
    from accounting.bank_accounts import duplicate_matches,check_duplicates
    from accounting.extraction_review import digest
    pool,_=bank_db
    async with pool.acquire() as conn,conn.transaction():
        await conn.execute("UPDATE users SET role='admin' WHERE id=1")
        await conn.execute("INSERT INTO statements(id,company_id,file_name,bank_account_id,bank_account_revision) VALUES(3,1,'repeat.csv',1,1)")
        await conn.execute("INSERT INTO transactions(id,statement_id,company_id,firm_id,tx_date,narration,direction,amount,balance,tally_synced) SELECT 122,3,1,1,tx_date,narration,direction,amount,balance,1 FROM transactions WHERE id=1")
        account=dict(await conn.fetchrow('SELECT * FROM company_bank_accounts WHERE id=1'))
        rows=[dict(await conn.fetchrow('SELECT * FROM transactions WHERE id=1'))]
        matches=await duplicate_matches(conn,1,account,rows)
        assert len(matches)==1 and matches[0]['matches'][0]['kind']=='transaction_overlap'
        with pytest.raises(HTTPException):await check_duplicates(conn,1,1,1,account,rows)
        approval=uuid.uuid4()
        fingerprint=digest([account['id'],account['revision'],{str(r['id']):r['revision'] for r in rows},matches])
        await conn.execute('INSERT INTO posting_duplicate_approvals(id,firm_id,statement_id,approved_by,fingerprint,reason) VALUES($1,1,1,1,$2,$3)',approval,fingerprint,'Intentional corrected period import')
        stale=[{**rows[0],'revision':2}]
        with pytest.raises(HTTPException):await check_duplicates(conn,1,1,1,account,stale,approval)
        await check_duplicates(conn,1,1,1,account,rows,approval)
        with pytest.raises(HTTPException):await check_duplicates(conn,1,1,1,account,rows,approval)


@pytest.mark.asyncio
async def test_operator_requires_quiescence_then_reconciles_each_remote_id(bank_db):
    from accounting.operator import reconcile
    from datetime import datetime,timezone
    pool,_=bank_db
    batch=await prepare(pool,await verified(pool))
    evidence=dict(token=batch['token'],company=batch['company'],tally_url=batch['tally_url'],
        frozen_sha256=hashlib.sha256(batch['xml'].encode()).hexdigest(),observed_at=datetime.now(timezone.utc).isoformat(),
        tally_xml=batch['xml'],complete_export=False,tally_idle_confirmed=False)
    async with pool.acquire() as conn:
        with pytest.raises(ValueError,match='quiescence'):await reconcile(conn,evidence,'Synthetic operator','Reviewed source evidence')
        stamp=await conn.fetchval('UPDATE bank_posting_batches SET quiesced_at=NOW(),dispatch_invalidated_at=NOW() WHERE token=$1 RETURNING quiesced_at',batch['token'])
        evidence.update(quiesced_at=stamp.isoformat(),observed_at=datetime.now(timezone.utc).isoformat())
        result=await reconcile(conn,evidence,'Synthetic operator','Reviewed source evidence')
        assert set(result['operator_reconciliation']['outcomes'].values())=={'posted'}
        assert await conn.fetchval('SELECT count(*) FROM transactions WHERE tally_synced=1')==1


@pytest.mark.asyncio
async def test_deleted_draft_retention_and_shared_original_protection(bank_db,tmp_path):
    from accounting.retention import cleanup
    pool,db=bank_db
    shared=tmp_path/'original.csv';shared.write_bytes(b'exact original')
    async with pool.acquire() as conn:
        await conn.execute("UPDATE statements SET original_source='original.csv' WHERE id=1")
        await conn.execute("INSERT INTO statements(id,company_id,file_name,original_source) VALUES(3,1,'other-copy.csv','original.csv')")
    await db.delete_statement(1)
    await cleanup(pool)
    assert (tmp_path/'qa.csv').exists() and shared.exists()
    async with pool.acquire() as conn:await conn.execute("UPDATE statements SET deleted_at=NOW()-INTERVAL '31 days' WHERE id=1")
    await cleanup(pool)
    assert not (tmp_path/'qa.csv').exists() and shared.exists()
    async with pool.acquire() as conn:assert await conn.fetchval('SELECT source_purged_at IS NOT NULL FROM statements WHERE id=1')


def test_deleted_row_issue_is_superseded_only_after_deletion_is_reviewed():
    from accounting.extraction_review import issue,refresh,invalidate
    original=issue('a'*64,'blank_optional_field',source_ids=['source-1'],fields=['description'],actions=['confirm_blank','corrected'])
    original['transaction_ids']=[1]
    report={'status':'PASSED OK','review':{'version':1,'revision':1,'source_sha256':'a'*64,'issues':[original]}}
    invalidate(report,[1],[],deleted=True)
    assert original['state']=='open' and original['superseded_by']
    deletion=report['review']['issues'][-1]
    deletion.update(state='resolved',resolution={'type':'not_transaction','reason':'This was a repeated page header'})
    refresh(report)
    assert original['state']=='superseded' and report['review']['permission_to_post']

@pytest.mark.asyncio
async def test_dashboard_database_aggregates_pages_and_job_failures(billing_db,tmp_path,monkeypatch):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).parents[1]/'Dashboard/src'))
    from dashboard.api import create_app
    from dashboard import accounting_queries,accounting_source
    pool=billing_db.pool
    async def read(sql,*args):
        async with pool.acquire() as conn,conn.transaction(readonly=True):return await conn.fetch(sql,*args)
    monkeypatch.setattr(accounting_queries,'_read_rows',read)
    monkeypatch.setattr(accounting_source,'_read_rows',read)
    monkeypatch.setenv('DASHBOARD_DATA_SOURCE','accounting')
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO statements(company_id,file_name,genai_prompt_tokens) SELECT 10,'synthetic-'||n||'.csv',3 FROM generate_series(1,10005) n")
        job,_=await ent.admit(pool,7,11,10,'usage-job','usage','bank')
        await conn.execute("UPDATE billing_jobs SET input_manifest='{}',state='failed' WHERE id=$1",job['id'])
        await conn.execute("INSERT INTO provider_attempts(id,job_id,firm_id,company_id,stage,provider,state,usage) VALUES($1,$2,7,10,'summary','synthetic','unknown','{\"_summary\":{\"requests\":1,\"tokens\":{\"prompt\":19}}}')",uuid.uuid4(),job['id'])
    key='synthetic-dashboard-key-'*3
    app=create_app(path=tmp_path/'dashboard.sqlite3',read_key=key,scopes={'7'})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'Authorization':'Bearer '+key}) as client:
        summary=(await client.get('/api/analytics')).json()['summary']
        assert summary['runs']==10006 and summary['tokens']['input_tokens']['known']==30034
        assert summary['status']['failed']==1 and summary['unknown_cost_records']==10006
        page=(await client.get('/api/documents?limit=30')).json()
        assert page['total']==10006 and len(page['items'])==30
        assert (await client.get('/api/analytics?customer=8')).json()['summary']['runs']==0
        detail=(await client.get('/api/documents/accounting-job-'+job['id'])).json()
        assert detail['calls'][0]['status']=='unknown'
        assert (await client.get('/api/formats')).status_code==200
