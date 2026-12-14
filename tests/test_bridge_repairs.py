"""Local bridge protocol tests without a Tally process or external network."""
import json
import sqlite3

import httpx
import pytest
from fastapi import HTTPException


def test_pairing_secret_persists_and_unreadable_settings_fail_closed(tmp_path,monkeypatch):
    import app_settings
    path=tmp_path/'settings.json'
    monkeypatch.setattr(app_settings,'settings_path',lambda:path)
    first=app_settings.load_settings()
    assert len(first.bridge_token)>=32 and app_settings.load_settings().bridge_token==first.bridge_token
    path.write_text('{broken')
    with pytest.raises(RuntimeError):app_settings.load_settings()
    first.bridge_host='0.0.0.0'
    with pytest.raises(ValueError):first.apply_env()


@pytest.mark.asyncio
async def test_bridge_operations_require_pairing_and_trusted_origin(monkeypatch):
    import bridge_server
    monkeypatch.setattr(bridge_server,'BRIDGE_TOKEN','synthetic-pairing-token')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge_server.app),base_url='http://test') as client:
        health=await client.get('/health')
        assert health.status_code==200 and health.json()['protocol']==2
        assert 'tally_url' not in health.json()
        assert (await client.post('/tally/ping',json={})).status_code==401
        assert (await client.post('/tally/ping',json={},headers={'Authorization':'Bearer synthetic-pairing-token','Origin':'https://hostile.invalid'})).status_code==403
        monkeypatch.setattr(bridge_server,'BRIDGE_TOKEN','')
        assert (await client.post('/tally/ping',json={})).status_code==503


@pytest.mark.asyncio
async def test_lost_cloud_ack_retries_only_the_saved_result(tmp_path,monkeypatch):
    import cloud_posting
    path=tmp_path/'journal.sqlite3'
    monkeypatch.setattr(cloud_posting,'journal_path',lambda:path)
    monkeypatch.setenv('TALLY_POSTING_JOURNAL',str(path))
    monkeypatch.setattr(cloud_posting,'credentials',lambda:dict(origin='https://cloud.invalid',credential='synthetic-cloud-credential'))
    counts=dict(claim=0,dispatch=0,report=0)
    def cloud(request):
        assert request.headers['Authorization']=='Bearer synthetic-cloud-credential'
        if request.url.path.endswith('/claim'):
            counts['claim']+=1
            return httpx.Response(200,json={'xml':'frozen','tally_url':'http://127.0.0.1:9000','already_dispatched':False})
        counts['report']+=1
        assert json.loads(request.content)['result']['data']['diagnostics']['created']==1
        return httpx.Response(503 if counts['report']==1 else 200,json={'status':'posted'})
    original=httpx.AsyncClient
    monkeypatch.setattr(cloud_posting.httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(cloud),**kw))
    async def execute(xml,url):
        counts['dispatch']+=1
        assert xml=='frozen'
        return {'ok':True,'diagnostics':{'created':1}}
    with pytest.raises(HTTPException):await cloud_posting.post('synthetic-batch',execute)
    with sqlite3.connect(path) as conn:assert conn.execute('SELECT result FROM cloud_batches').fetchone()[0]
    assert (await cloud_posting.post('synthetic-batch',execute))['outcome']['status']=='posted'
    assert counts==dict(claim=1,dispatch=1,report=2)


def test_quiescence_lock_rejects_an_active_dispatch(tmp_path,monkeypatch):
    from posting_guard import exclusive
    monkeypatch.setenv('TALLY_POSTING_JOURNAL',str(tmp_path/'journal.sqlite3'))
    with exclusive(),pytest.raises(RuntimeError):
        with exclusive():pass


@pytest.mark.asyncio
async def test_bridge_identity_exposes_only_public_enrollment_fields(monkeypatch):
    import bridge_server,cloud_posting
    monkeypatch.setattr(bridge_server,'BRIDGE_TOKEN','pairing')
    monkeypatch.setattr(cloud_posting,'credentials',lambda:{'bridge_id':'synthetic-id','origin':'https://application.invalid','credential':'private-cloud-secret'})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge_server.app),base_url='http://test') as client:
        assert (await client.get('/bridge/identity')).status_code==401
        response=await client.get('/bridge/identity',headers={'Authorization':'Bearer pairing'})
        assert response.json()=={'bridge_id':'synthetic-id','origin':'https://application.invalid','protocol':2}
        assert 'private-cloud-secret' not in response.text


@pytest.mark.asyncio
async def test_reenrollment_cannot_strand_an_unacknowledged_result(tmp_path,monkeypatch):
    import cloud_posting
    from unittest.mock import AsyncMock
    path=tmp_path/'journal.sqlite3'
    monkeypatch.setattr(cloud_posting,'journal_path',lambda:path)
    monkeypatch.setenv('TALLY_POSTING_JOURNAL',str(path))
    enroll=AsyncMock(return_value={'bridge_id':'new'})
    monkeypatch.setattr(cloud_posting,'_enroll',enroll)
    with sqlite3.connect(path) as conn:
        cloud_posting.cloud_schema(conn)
        conn.execute("INSERT INTO cloud_batches(token,result) VALUES('old','{\"ok\":true}')")
    with pytest.raises(HTTPException):await cloud_posting.enroll('https://test','code','Synthetic',[])
    enroll.assert_not_awaited()
    with sqlite3.connect(path) as conn:conn.execute("UPDATE cloud_batches SET cloud_status='posted',reported=1")
    assert (await cloud_posting.enroll('https://test','code','Synthetic',[]))['bridge_id']=='new'
