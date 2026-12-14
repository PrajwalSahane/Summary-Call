"""Statement-level operations must preserve pending and posted voucher evidence."""
import pytest

from accounting.bank_review import statement_snapshot
from test_bank_review import bank_db as bank_db


@pytest.mark.asyncio
async def test_pending_posting_blocks_statement_delete_revalidation_and_insertion(bank_db):
    pool, module = bank_db
    async with pool.acquire() as conn:
        await conn.execute("UPDATE transactions SET posting_batch_id='pending-test' WHERE id=1")
    with pytest.raises(ValueError, match='awaiting confirmation'):
        await module.delete_statement(1)
    with pytest.raises(ValueError, match='pending posting'):
        await module.insert_manual_transaction(1)
    with pytest.raises(ValueError, match='pending posting'):
        await module.apply_statement_revalidation(1, bank_name='Changed', account_no='',
            from_date='', to_date='', raw_json={}, validation_report={}, tx_updates=[], expected_snapshot=statement_snapshot(await module.get_statement_by_id_with_company(1, 1)))
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM transactions WHERE statement_id=1') == 120
        assert await conn.fetchval('SELECT COUNT(*) FROM statements WHERE id=1') == 1


@pytest.mark.asyncio
async def test_posted_statement_keeps_its_source_but_unposted_statement_can_be_deleted(bank_db):
    pool, module = bank_db
    async with pool.acquire() as conn:
        await conn.execute('UPDATE transactions SET tally_synced=1 WHERE id=1')
    with pytest.raises(ValueError, match='posted entries'):
        await module.delete_statement(1)
    await module.delete_statement(2)
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM statements WHERE id=1') == 1
        assert await conn.fetchval('SELECT COUNT(*) FROM statements WHERE id=2 AND deleted_at IS NULL') == 0


@pytest.mark.asyncio
async def test_company_deletion_cannot_bypass_accounting_history_guards(bank_db):
    pool, module = bank_db
    with pytest.raises(ValueError, match='accounting records'):
        await module.delete_company(1)
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO companies(id,name,firm_id) VALUES(3,'Unused company',1)")
    await module.delete_company(3)
    async with pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM companies WHERE id=1') == 1
        assert await conn.fetchval('SELECT COUNT(*) FROM transactions WHERE statement_id=1') == 120
        assert await conn.fetchval('SELECT COUNT(*) FROM companies WHERE id=3 AND deleted_at IS NULL') == 0
