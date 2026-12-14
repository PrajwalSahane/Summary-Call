"""The launch surface includes bank workflows and cannot revive retired imports."""
import importlib
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from accounting import entitlements


@pytest.mark.asyncio
async def test_retired_product_routes_are_absent(monkeypatch):
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', '1')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused:unused@127.0.0.1:1/never')
    main = importlib.import_module('main')
    paths = {route.path for route in main.app.routes if hasattr(route, 'path')}
    assert '/api/statements/upload' in paths
    assert '/api/statements/{stmt_id}/transactions' in paths
    assert not any(path.startswith(('/api/accounting', '/api/purchase', '/api/tally/vouchers')) for path in paths)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
        for path in ('/api/purchase/upload', '/api/accounting/documents', '/api/accounting/documents/import', '/api/tally/vouchers/ingest'):
            assert (await client.post(path)).status_code in (404, 405)


@pytest.mark.asyncio
async def test_retired_extraction_cannot_be_admitted():
    pool = AsyncMock()
    for kind in ('invoice', 'legacy'):
        with pytest.raises(HTTPException) as error:
            await entitlements.admit(pool, 7, 11, 10, 'retired-job', 'fingerprint', kind)
        assert error.value.status_code == 409
    pool.acquire.assert_not_called()


@pytest.mark.asyncio
async def test_historical_invoice_job_is_not_exposed_or_released(billing_db, monkeypatch):
    import security
    main = importlib.import_module('main')
    monkeypatch.setenv('APP_SECRET_KEY', 'synthetic-bank-release-secret-' * 2)
    async with billing_db.pool.acquire() as conn:
        await conn.execute("""INSERT INTO billing_jobs(id,firm_id,company_id,user_id,request_key,fingerprint,kind,state,pages,reserved_bytes,payload)
            VALUES('retired',7,10,11,'retired-key','f','invoice','held',1,1,'{"private":"old invoice"}')""")
    headers = {'Authorization': 'Bearer ' + security.create_access_token(11, 'billing@example.test', session_id='00000000-0000-0000-0000-000000000011')}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
        assert (await client.get('/api/billing/jobs/retired', headers=headers)).status_code == 404
        assert (await client.post('/api/billing/jobs/retired/release', headers=headers)).status_code == 404
        status = await client.get('/api/billing/status', headers=headers)
        assert status.status_code == 200 and status.json()['held_jobs'] == []
    async with billing_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT state FROM billing_jobs WHERE id='retired'") == 'held'


@pytest.mark.asyncio
async def test_dashboard_needs_only_bank_tables_and_is_firm_scoped(billing_db):
    from test_secure_billing import statement
    from accounting import processing
    db = billing_db
    job, _ = await entitlements.admit(db.pool, 7, 11, 10, 'dashboard-bank', 'f', 'bank')
    await entitlements.finish(db.pool, job['id'], [statement()], processing.persist)
    own = await db.database.get_dashboard_stats(7)
    other = await db.database.get_dashboard_stats(8)
    assert own['statements_all_time'] == 1 and own['transactions_extracted'] == 1
    assert other['statements_all_time'] == 0 and other['recent_activity'] == []
    assert 'purchase' not in own and 'sales' not in own


@pytest.mark.asyncio
async def test_bank_export_is_authorized_complete_and_free_at_quota(billing_db, monkeypatch):
    import csv
    import io
    import security
    from test_secure_billing import statement, consume
    from accounting import processing
    db = billing_db
    main = importlib.import_module('main')
    monkeypatch.setenv('APP_SECRET_KEY', 'synthetic-bank-export-secret-' * 2)
    job, _ = await entitlements.admit(db.pool, 7, 11, 10, 'export-bank', 'f', 'bank')
    result = await entitlements.finish(db.pool, job['id'], [statement(' =1+1', amount=10.25)], processing.persist)
    identifier = result['result'][0]['id']
    await consume(db.pool, [str(i) for i in range(99)])
    async with db.pool.acquire() as conn:
        await conn.execute('UPDATE transactions SET balance=-12.34 WHERE statement_id=$1', identifier)
    headers = {'Authorization': 'Bearer ' + security.create_access_token(11, 'billing@example.test', session_id='00000000-0000-0000-0000-000000000011')}
    other = {'Authorization': 'Bearer ' + security.create_access_token(12, 'other@example.test',session_id='00000000-0000-0000-0000-000000000012')}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
        path = f'/api/bank-review/{identifier}/export'
        assert (await client.get(path)).status_code == 401
        assert (await client.get(path, headers=other)).status_code == 403
        response = await client.get(path, headers=headers)
        assert response.status_code == 200
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
        assert len(rows) == 2 and rows[1][1].startswith("'")
        assert rows[1][5:7] == ['10.25', '-12.34']
        assert response.headers['content-disposition'].endswith(f'bank-statement-{identifier}.csv"')
    async with db.pool.acquire() as conn:
        assert (await entitlements.status(conn, 7))['used_units'] == 100


@pytest.mark.asyncio
async def test_historical_usage_backfill_survives_bank_only_upgrade(billing_db):
    import hashlib
    import json
    db = billing_db
    legacy_identity = hashlib.sha256(json.dumps(['purchase', 'supplier', 'inv1', 2026]).encode()).hexdigest()
    async with db.pool.acquire() as conn:
        await conn.execute("""CREATE TABLE accounting_documents(firm_id INTEGER,company_id INTEGER,fingerprint TEXT,created_at TIMESTAMPTZ);
            CREATE TABLE purchase_imports(id INTEGER,firm_id INTEGER,company_id INTEGER);
            CREATE TABLE purchase_import_lines(import_id INTEGER,supplier_name TEXT,invoice_date TEXT,invoice_no TEXT);
            INSERT INTO purchase_imports VALUES(1,7,10);
            INSERT INTO purchase_import_lines VALUES(1,'Supplier','2026-04-01','INV-1');
            DELETE FROM billing_migrations WHERE version='002';""")
        await conn.execute('INSERT INTO accounting_documents VALUES(7,10,$1,NOW())', legacy_identity)
    await entitlements.backfill_documents(db.pool)
    await entitlements.backfill_documents(db.pool)
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_usage') == 1
        assert await conn.fetchval('SELECT fingerprint FROM billing_usage') == entitlements.digest(['invoice', 10, legacy_identity])
        assert await conn.fetchval('SELECT COUNT(*) FROM purchase_import_lines') == 1
