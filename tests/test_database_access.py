import asyncio

import asyncpg
import pytest
from Database import access


async def test_concurrent_startup_is_repeatable_and_keeps_private_tables_private(billing_db):
    db = billing_db
    await asyncio.gather(*(db.database.init_db() for _ in range(3)))
    async with db.pool.acquire() as conn:
        private = await conn.fetch("SELECT relname,relrowsecurity FROM pg_class WHERE relnamespace=current_schema()::regnamespace AND relname=ANY($1)", list(access.APP_TABLES))
        assert len(private) == len(access.APP_TABLES)
        assert all(row['relrowsecurity'] for row in private)
        assert await conn.fetchval('SELECT COUNT(*) FROM bank_migrations') == 2
        assert await conn.fetchval('SELECT COUNT(*) FROM firms') == 2


async def test_browser_role_cannot_bypass_api_authorization(billing_db):
    db = billing_db
    async with db.pool.acquire() as conn:
        schema = await conn.fetchval('SELECT current_schema()')
        created = not await conn.fetchval("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='anon')")
        if created:
            await conn.execute('CREATE ROLE anon NOLOGIN')
        try:
            await conn.execute('GRANT SELECT ON transactions TO anon')
            await conn.execute(f'GRANT USAGE ON SCHEMA {schema} TO anon')
            await conn.execute("DELETE FROM bank_migrations WHERE version='002'")
            await access.initialize(db.pool)
            assert not await conn.fetchval("SELECT has_table_privilege('anon','transactions','SELECT')")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with conn.transaction():
                    await conn.execute('SET LOCAL ROLE anon')
                    await conn.fetch('SELECT amount FROM transactions')
        finally:
            await conn.execute('REVOKE SELECT ON transactions FROM anon')
            await conn.execute(f'REVOKE USAGE ON SCHEMA {schema} FROM anon')
            if created:
                await conn.execute('DROP ROLE anon')
