"""Disposable-only integration database fixture. Never reads production .env."""
import importlib
import ipaddress
import os
import socket
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

# Set before test collection imports application modules. Individual fixtures
# still supply synthetic credentials and an explicit disposable database URL.
os.environ['PYTHON_DOTENV_DISABLED'] = '1'

import asyncpg
import pytest
import pytest_asyncio


@pytest.fixture(autouse=True)
def block_external_connections(monkeypatch):
    """Provider calls fail closed; disposable local PostgreSQL remains available."""
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def check_address(sock, address):
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return
        host = address[0]
        try:
            allowed = ipaddress.ip_address(host).is_loopback
        except ValueError:
            allowed = host == 'localhost'
        if not allowed:
            raise AssertionError('Automated tests cannot connect to external services')

    def guarded_connect(sock, address):
        check_address(sock, address)
        return connect(sock, address)

    def guarded_connect_ex(sock, address):
        check_address(sock, address)
        return connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, 'connect', guarded_connect)
    monkeypatch.setattr(socket.socket, 'connect_ex', guarded_connect_ex)


@pytest_asyncio.fixture
async def billing_db(monkeypatch):
    uri = os.environ.get('ACCOUNTING_TEST_DATABASE_URL')
    if not uri:
        pytest.skip('Disposable PostgreSQL URL not supplied')
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', '1')
    monkeypatch.setenv('DATABASE_URL', uri)
    schema = 'billing_qa_' + uuid.uuid4().hex
    admin = await asyncpg.connect(uri)
    await admin.execute(f'CREATE SCHEMA {schema}')
    pool = await asyncpg.create_pool(uri, min_size=1, max_size=8, server_settings={'search_path': schema})
    database = importlib.import_module('Database.supabasedb')
    monkeypatch.setattr(database, '_pool', pool)
    service = importlib.import_module('billing_service')
    monkeypatch.setattr(service, 'pool', AsyncMock(return_value=pool))
    monkeypatch.setattr(service, '_razorpay_client', Mock(side_effect=AssertionError('Unexpected provider call')))
    try:
        await database.init_db()
        async with pool.acquire() as conn:
            await conn.execute("INSERT INTO firms(id,name,invite_code) VALUES(7,'Billing QA','BILLINGQA'),(8,'Other','OTHERQA')")
            await conn.execute("INSERT INTO users(id,first_name,last_name,email,password,role,firm_id) VALUES(11,'QA','Owner','billing@example.test','','admin',7),(12,'QA','Other','other@example.test','','admin',8)")
            await conn.execute("UPDATE users SET email_verified_at=NOW()")
            await conn.execute("INSERT INTO auth_sessions(id,user_id,version,expires_at) VALUES('00000000-0000-0000-0000-000000000011',11,0,NOW()+INTERVAL '1 day'),('00000000-0000-0000-0000-000000000012',12,0,NOW()+INTERVAL '1 day')")
            await conn.execute("INSERT INTO companies(id,name,firm_id) VALUES(10,'QA',7),(20,'Other',8)")
        yield SimpleNamespace(pool=pool, database=database, service=service)
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA {schema} CASCADE')
        await admin.close()
