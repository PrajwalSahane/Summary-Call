from unittest.mock import AsyncMock

import pytest

from accounting import entitlements


@pytest.mark.asyncio
async def test_worker_checks_teams_and_still_enforces_expired_free_seats(billing_db, monkeypatch):
    async with billing_db.pool.acquire() as conn:
        await conn.execute("""INSERT INTO firms(id,name,invite_code)
            SELECT n,'Synthetic','worker'||n FROM generate_series(100,199) n;
            INSERT INTO users(id,first_name,last_name,email,password,firm_id)
            SELECT n,'Synthetic','Owner','worker'||n||'@example.test','unused',n FROM generate_series(100,199) n;
            INSERT INTO users(id,first_name,last_name,email,password,firm_id)
            VALUES(200,'Synthetic','Extra','extra-worker@example.test','unused',7)""")
    enforce = AsyncMock(wraps=entitlements.enforce_seats)
    monkeypatch.setattr(entitlements, 'enforce_seats', enforce)
    await billing_db.service.worker_once()
    assert enforce.await_count == 1
    assert enforce.await_args.args[1] == 7
    async with billing_db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT is_active FROM users WHERE id=11') == 1
        assert dict(await conn.fetchrow('SELECT is_active,session_version FROM users WHERE id=200')) == {'is_active': 0, 'session_version': 1}
        assert await conn.fetchval('SELECT COUNT(*) FROM users WHERE id BETWEEN 100 AND 199 AND is_active=1') == 100


@pytest.mark.asyncio
async def test_cleanup_is_bounded_retryable_and_retains_completed_sources(billing_db, tmp_path, monkeypatch):
    import uuid
    from accounting import processing
    db = billing_db
    monkeypatch.setenv('DOCS_DIR', str(tmp_path))
    pending, expired, complete = [str(uuid.uuid4()) for _ in range(3)]
    for identifier in (pending, expired, complete):
        (tmp_path / f'billing-{identifier}-synthetic.csv').write_text('synthetic evidence')
    async with db.pool.acquire() as conn:
        for identifier, state, lease in [(pending, 'failed', "NOW()+INTERVAL '5 minutes'"),
                                         (expired, 'expired', 'NOW()'), (complete, 'complete', 'NOW()')]:
            await conn.execute(f"""INSERT INTO billing_jobs(id,firm_id,company_id,user_id,request_key,fingerprint,kind,state,pages,reserved_bytes,lease_until)
                VALUES($1,7,10,11,$1,'synthetic','bank',$2,0,0,{lease})""", identifier, state)
    original = processing.cleanup_bank_sources
    calls = []
    def fail_once(identifier):
        calls.append(identifier)
        if len(calls) == 1:
            raise OSError('synthetic failure')
        original(identifier)
    monkeypatch.setattr(processing, 'cleanup_bank_sources', fail_once)
    await entitlements.maintenance(db.pool)
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT cleaned_at FROM billing_jobs WHERE id=$1', expired) is None
    await entitlements.maintenance(db.pool)
    await entitlements.maintenance(db.pool)
    assert calls == [expired, expired]
    assert not (tmp_path / f'billing-{expired}-synthetic.csv').exists()
    assert (tmp_path / f'billing-{complete}-synthetic.csv').exists()
    assert (tmp_path / f'billing-{pending}-synthetic.csv').exists()
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM billing_jobs WHERE cleaned_at IS NOT NULL') == 1
