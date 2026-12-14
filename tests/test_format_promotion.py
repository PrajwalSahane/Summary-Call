"""One confirmed, exactly balanced statement promotes that company's format."""
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
import httpx

from AI.statement_math_validator import validate_and_autocorrect
from accounting.bank_api import create_router
from accounting.format_promotion import confirm_format, revoke_format


def _statement(amount='10.00', status='candidate'):
    rows = [{
        'id': 1, 'tx_date': '01/04/2026', 'narration': 'Rent', 'amount': Decimal(amount),
        'balance': Decimal('90.00'), 'direction': 'Withdrawal', 'tx_type': 'Payment',
        'pdf_page': 1, 'posting_batch_id': None, 'tally_synced': 0, 'tally_pushed_at': None, 'line_sort': 1,
    }]
    report = validate_and_autocorrect(
        [{'Date': '01/04/2026', 'Description': 'Rent', 'Amount': Decimal(amount), 'Balance': Decimal('90.00'),
          'Type': 'Withdrawal', 'Suggested_VoucherType': 'Payment'}],
        {'opening_balance': Decimal('100.00'), 'closing_balance': Decimal('90.00'),
         'total_debits': Decimal('10.00'), 'total_credits': Decimal('0.00')})['report']
    report['extraction'] = {'method': 'local', 'page_count': 1, 'recipe': {
        'recipe_id': 'a' * 64, 'engine': 'pdfplumber-1', 'blockers': ['recipe_verification_required'],
        'recipe_status': status}}
    report['review'] = {'version': 1, 'revision': 1, 'source_sha256': 'ab' * 32, 'issues': [{
        'id': 'issue', 'reason': 'recipe_verification_required', 'state': 'open', 'category': 'format', 'fields': [],
        'permitted_resolutions': ['source_reviewed']}], 'summary_fields': {}}
    statement = {'company_id': 1, 'validation_report_json': report, 'raw_json': {}}
    return statement, rows


class Conn:
    def __init__(self, statement, rows, recipe_status='candidate'):
        self.statement = statement
        self.rows = rows
        self.recipe_status = recipe_status
        self.executed = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def transaction(self):
        return self

    async def fetchrow(self, sql, *args):
        if 'FROM statements' in sql:
            return self.statement
        if 'FROM statement_recipes' in sql:
            return {'id': 'a' * 64, 'status': self.recipe_status, 'company_id': 1}
        return None

    async def fetch(self, sql, *args):
        return self.rows

    async def execute(self, sql, *args):
        self.executed.append(sql)


class Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        return self.conn


@pytest.mark.asyncio
async def test_confirm_promotes_one_balanced_statement_and_records_the_reviewer():
    statement, rows = _statement()
    conn = Conn(statement, rows)
    result = await confirm_format(Pool(conn), 1, 7, 11, 'Checked the printed rows and balances')
    assert result['status'] == 'promoted' and result['confirmed_by'] == 7 and result['statement_id'] == 11
    assert any("status='promoted'" in sql for sql in conn.executed)
    assert any('format_confirmed' in sql for sql in conn.executed)
    assert any('validation_report_json' in sql for sql in conn.executed)


@pytest.mark.asyncio
async def test_confirm_refuses_an_unbalanced_statement_without_writing():
    statement, rows = _statement(amount='11.00')
    conn = Conn(statement, rows)
    with pytest.raises(ValueError, match='balances exactly'):
        await confirm_format(Pool(conn), 1, 7, 11, 'Checked the printed rows and balances')
    assert conn.executed == []


@pytest.mark.asyncio
async def test_revoke_disables_only_a_promoted_company_format():
    statement, rows = _statement()
    conn = Conn(statement, rows, recipe_status='promoted')
    result = await revoke_format(Pool(conn), 1, 7, 11, 'Layout changed on the next file')
    assert result['status'] == 'disabled' and result['revoked_by'] == 7
    assert any("status='disabled'" in sql for sql in conn.executed)
    refused = Conn(statement, rows, recipe_status='candidate')
    with pytest.raises(ValueError, match='confirmed for this company'):
        await revoke_format(Pool(refused), 1, 7, 11, 'Layout changed on the next file')


@pytest.mark.asyncio
async def test_confirm_endpoint_requires_the_statement_owner():
    statement, rows = _statement()
    pool = Pool(Conn(statement, rows))

    async def caller(token):
        if token != 'Bearer test':
            raise HTTPException(401, 'Authentication required')
        return {'firm_id': 1, 'user_id': 7}

    async def owned(info, statement_id):
        if statement_id != 11:
            raise HTTPException(403, 'Statement belongs to another firm')

    app = FastAPI()
    app.include_router(create_router(caller, lambda info: info['firm_id'], owned, AsyncMock(return_value=pool)))
    body = {'note': 'Checked the printed rows and balances'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.post('/api/bank-review/11/format/confirm', json=body)).status_code == 401
        assert (await client.post('/api/bank-review/12/format/confirm', headers={'Authorization': 'Bearer test'}, json=body)).status_code == 403
        response = await client.post('/api/bank-review/11/format/confirm', headers={'Authorization': 'Bearer test'}, json=body)
    assert response.status_code == 200
    assert response.json()['status'] == 'promoted'
