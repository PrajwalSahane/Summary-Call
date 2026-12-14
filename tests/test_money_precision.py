from decimal import Decimal

import pytest

from AI.gemini_json_response import parse_first_json_dict
from AI.statement_math_validator import validate_and_autocorrect
from accounting import bank_review, bank_schema, entitlements, processing
from structured_outputs.structured_output import BankStatement


def test_model_json_and_bank_math_preserve_large_paise_values():
    parsed = parse_first_json_dict('''{"transactions":[{"date":"01/04/2026","description":"Synthetic", 
        "amount":100.02,"balance":900719925474099.11,"direction":"Withdrawal","voucher_type":"Payment"}]}''')
    result = BankStatement.model_validate(parsed).model_dump()
    assert result['transactions'][0]['balance'] == Decimal('900719925474099.11')
    schema = BankStatement.model_json_schema()
    assert schema['$defs']['Transaction']['properties']['amount']['type'] == 'number'
    validation = validate_and_autocorrect([
        {'Date': '01/04/2026', 'Amount': Decimal('100.02'), 'Balance': Decimal('900719925474099.11'),
         'Type': 'Withdrawal', 'Suggested_VoucherType': 'Payment'}],
        {'opening_balance': '900719925474199.13', 'closing_balance': '900719925474099.11', 'total_debits': '100.02'})
    assert validation['report']['status'] == 'PASSED OK'
    assert validation['report']['computed_summary']['closing_balance'] == '900719925474099.11'
    assert validation['report']['unresolved_rows'] == []


def test_manual_updates_and_verification_do_not_round_money():
    from accounting.bank_api import BankFields
    from pydantic import ValidationError
    with pytest.raises(ValidationError, match='decimal strings'):
        BankFields(amount=900719925474099.11)
    assert BankFields(amount='900719925474099.11').amount == Decimal('900719925474099.11')
    patch = bank_review.normalize_changes({'amount': '900719925474099.11'})
    assert patch['amount'] == Decimal('900719925474099.11')
    row = dict(tx_date='2026-04-01', ledger='Supplier', tx_type='Payment', direction='Withdrawal', amount='1.001')
    with pytest.raises(ValueError, match='two decimal'):
        bank_review.verified_row(row)


@pytest.mark.asyncio
async def test_large_amount_import_edit_read_export_and_repeat_migration(billing_db, monkeypatch):
    import csv
    import io
    import httpx
    import main
    import security
    db = billing_db
    await bank_review.initialize(db.pool)
    monkeypatch.setenv('APP_SECRET_KEY', 'synthetic-precision-secret-' * 2)
    amount = Decimal('900719925474099.11')
    job, _ = await entitlements.admit(db.pool, 7, 11, 10, 'precision-import', 'synthetic', 'bank')
    item = {'bank_name': 'Synthetic', 'account_no': 'qa', 'from_date': '2026-04-01', 'to_date': '2026-04-01',
            'file_name': 'synthetic.csv', 'raw_json': {}, 'transactions': [
                {'Date': '01/04/2026', 'Description': 'Precision test', 'Amount': amount, 'Balance': amount,
                 'Type': 'Withdrawal', 'Suggested_VoucherType': 'Payment'}]}
    result = await entitlements.finish(db.pool, job['id'], [item], processing.persist)
    statement = result['result'][0]['id']
    rows = await db.database.get_transactions(statement)
    assert rows[0]['amount'] == str(amount) and rows[0]['balance'] == str(amount)
    await bank_review.mutate(db.pool, 7, 11, {rows[0]['id']: 1}, {'amount': '900719925474099.12'})
    await bank_schema.initialize(db.pool)
    await bank_schema.initialize(db.pool)
    page = await bank_review.listing(db.pool, 7, statement)
    assert page['items'][0]['amount'] == '900719925474099.12'
    headers = {'Authorization': 'Bearer ' + security.create_access_token(11, 'billing@example.test', session_id='00000000-0000-0000-0000-000000000011')}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
        response = await client.get(f'/api/bank-review/{statement}/export', headers=headers)
        assert response.status_code == 200
        exported = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
        assert exported[1][5:7] == ['900719925474099.12', '900719925474099.11']
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT amount FROM transactions WHERE id=$1', rows[0]['id']) == Decimal('900719925474099.12')
        assert await conn.fetchval("SELECT COUNT(*) FROM bank_migrations WHERE version='001'") == 1
        assert (await entitlements.status(conn, 7))['used_units'] == 1


@pytest.mark.asyncio
async def test_legacy_numeric_migration_is_atomic_repeatable_and_preserves_values(billing_db):
    import asyncpg
    db = billing_db
    async with db.pool.acquire() as conn:
        columns = await conn.fetch("""SELECT table_name,column_name FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name IN ('statements','transactions') AND data_type='numeric'""")
        await conn.execute('DELETE FROM bank_migrations')
        for row in columns:
            table, column = row['table_name'], row['column_name']
            await conn.execute(f'ALTER TABLE {table} DROP CONSTRAINT {table}_{column}_finite')
            await conn.execute(f'ALTER TABLE {table} ALTER COLUMN {column} TYPE DOUBLE PRECISION')
        await conn.execute("""INSERT INTO statements(id,company_id,file_name) VALUES(100,10,'legacy.csv');
            INSERT INTO transactions(statement_id,company_id,amount,balance)
            VALUES(100,10,123.456789,'Infinity'::float8)""")
    with pytest.raises(asyncpg.CheckViolationError):
        await bank_schema.initialize(db.pool)
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM bank_migrations') == 0
        assert await conn.fetchval("SELECT pg_typeof(amount)::text FROM transactions LIMIT 1") == 'double precision'
        await conn.execute('UPDATE transactions SET balance=-123.456789')
    await bank_schema.initialize(db.pool)
    await bank_schema.initialize(db.pool)
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT amount FROM transactions LIMIT 1') == Decimal('123.456789')
        assert await conn.fetchval('SELECT balance FROM transactions LIMIT 1') == Decimal('-123.456789')
        assert await conn.fetchval("SELECT COUNT(*) FROM bank_migrations WHERE version='001'") == 1


@pytest.mark.parametrize('text,expected', [('9,00,71,99,25,47,4099.11 Cr', '-900719925474099.11'),
    ('(-)1,234.56', '-1234.56'), ('-1234.56 Dr', '1234.56'), ('NaN', None)])
def test_bridge_amounts_use_decimal_strings(text, expected):
    from bridge_server import _parse_tally_amount
    assert _parse_tally_amount(text) == expected


async def test_tally_balance_does_not_substitute_another_ledger(monkeypatch):
    from unittest.mock import AsyncMock
    import bridge_server
    monkeypatch.setattr(bridge_server, '_post_to_tally', AsyncMock(return_value=(200, '<ENVELOPE/>')))
    monkeypatch.setattr(bridge_server, '_parse_collection_response', lambda *_: [{'name': 'Different bank', 'closingbalance': '100'}])
    # Call via HTTP to exercise the real request model and bridge token handling.
    import httpx
    monkeypatch.setattr(bridge_server, 'BRIDGE_TOKEN', 'synthetic-bridge-token')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge_server.app), base_url='http://test') as client:
        response = await client.post('/tally/ledger-balance', headers={'X-Tally-Bridge-Token': 'synthetic-bridge-token'},
                                     json={'ledger': 'Requested bank', 'tally_url': 'http://127.0.0.1:9000'})
    assert response.status_code == 200
    assert response.json()['found'] is False and response.json()['closing_balance'] is None
