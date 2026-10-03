"""Bank review contracts; authorization is supplied by the host application."""
from datetime import date
import csv
import io
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from accounting import bank_posting, bank_review


def reject_unsafe_float(value):
    # JSON floats beyond 15 significant digits may have lost paise before Pydantic.
    if isinstance(value, float) and abs(value) >= 10**13:
        raise ValueError('Send large monetary values as decimal strings to preserve paise')
    return value


ExactMoney = Annotated[Decimal, BeforeValidator(reject_unsafe_float)]


class BankFields(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    tx_type: str | None = Field(default=None, min_length=1, max_length=120)
    direction: Literal['Withdrawal', 'Deposit'] | None = None
    ledger: str | None = Field(default=None, max_length=256)
    is_saved: Literal[0, 1] | None = None
    tx_date: date | None = None
    narration: str | None = Field(default=None, max_length=4000)
    amount: ExactMoney | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    balance: ExactMoney | None = Field(default=None, max_digits=18, decimal_places=2)
    cheque_no: str | None = Field(default=None, max_length=120)


class BankEdit(BaseModel):
    revisions: dict[int, int] = Field(min_length=1, max_length=100)
    changes: BankFields


class BankDelete(BaseModel):
    revisions: dict[int, int] = Field(min_length=1, max_length=100)


class BankPrepare(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    revisions: dict[int, int] = Field(min_length=1, max_length=5000)
    company: str = Field(min_length=1, max_length=256)
    tally_url: str = Field(min_length=1, max_length=2048)
    xml: str = Field(min_length=1, max_length=12 * 1024 * 1024)


class BankPostingResult(BaseModel):
    result: dict


def create_router(get_caller, require_firm, require_statement, get_pool):
    router = APIRouter(prefix='/api/bank-review', tags=['Bank review'])

    @router.get('/{statement_id}/export')
    async def export(statement_id: int, authorization: str | None = Header(None)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch('''SELECT t.tx_date,t.narration,t.cheque_no,t.tx_type,
                t.direction,t.amount,t.balance,t.ledger,t.is_saved,t.tally_synced,t.tally_pushed_at
                FROM transactions t JOIN statements s ON s.id=t.statement_id
                JOIN companies c ON c.id=s.company_id
                WHERE s.id=$1 AND c.firm_id=$2 ORDER BY t.line_sort,t.id''', statement_id, require_firm(info))
        output = io.StringIO(newline='')
        writer = csv.writer(output)
        writer.writerow(['Date', 'Narration', 'Reference', 'Voucher type', 'Direction', 'Amount', 'Balance', 'Ledger', 'Verified', 'Posted'])
        for row in rows:
            cells = []
            for value in (row['tx_date'], row['narration'], row['cheque_no'], row['tx_type'],
                          bank_review.transaction_direction(row), row['amount'], row['balance'], row['ledger'],
                          bool(row['is_saved']), bool(row['tally_synced'] or row['tally_pushed_at'])):
                # Preserve numeric decimals while preventing spreadsheet formulas in text.
                if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r', '\n')):
                    value = "'" + value
                cells.append('' if value is None else value)
            writer.writerow(cells)
        return Response('\ufeff' + output.getvalue(), media_type='text/csv; charset=utf-8',
                        headers={'Content-Disposition': f'attachment; filename="bank-statement-{statement_id}.csv"'})

    @router.get('/{statement_id}')
    async def listing(statement_id: int, authorization: str | None = Header(None),
                      page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
                      search: str = Query('', max_length=200),
                      status: Literal['', 'pending', 'verified', 'posted', 'attention'] = '',
                      ledger: str = Query('', max_length=256), voucher_type: str = Query('', max_length=120),
                      date_from: date | None = None, date_to: date | None = None,
                      amount_min: Decimal | None = Query(None, ge=0, le=10**16),
                      amount_max: Decimal | None = Query(None, ge=0, le=10**16)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        if date_from and date_to and date_from > date_to:
            raise HTTPException(422, 'Start date must be on or before end date')
        if amount_min is not None and amount_max is not None and amount_min > amount_max:
            raise HTTPException(422, 'Minimum amount must not exceed maximum amount')
        return await bank_review.listing(await get_pool(), require_firm(info), statement_id,
            page=page, page_size=page_size, search=search, status=status, ledger=ledger,
            voucher_type=voucher_type, date_from=date_from, date_to=date_to,
            amount_min=amount_min, amount_max=amount_max)

    async def change(req, authorization, delete=False):
        info = await get_caller(authorization)
        patch = {} if delete else req.changes.model_dump(exclude_unset=True, mode='json')
        # Only balance is nullable; blank required values should never erase extraction data accidentally.
        if any(value is None and key != 'balance' for key, value in patch.items()):
            raise HTTPException(422, 'Only the running balance can be cleared')
        if any(key < 1 or value < 1 for key, value in req.revisions.items()):
            raise HTTPException(422, 'Valid entry IDs and revisions are required')
        try:
            return await bank_review.mutate(await get_pool(), require_firm(info), info['user_id'],
                req.revisions, patch, delete=delete)
        except bank_review.ValidationConflict as exc:
            raise HTTPException(409, exc.detail) from exc
        except bank_review.ReviewConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.patch('/entries')
    async def update(req: BankEdit, authorization: str | None = Header(None)):
        return await change(req, authorization)

    @router.post('/delete')
    async def delete(req: BankDelete, authorization: str | None = Header(None)):
        return await change(req, authorization, delete=True)

    @router.post('/{statement_id}/posting/prepare')
    async def prepare(statement_id: int, req: BankPrepare, authorization: str | None = Header(None)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        try:
            return await bank_posting.prepare(await get_pool(), require_firm(info), info['user_id'],
                statement_id, req.revisions, req.company, req.tally_url, req.xml)
        except bank_review.ValidationConflict as exc:
            raise HTTPException(409, exc.detail) from exc
        except bank_posting.PostingConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get('/{statement_id}/posting/pending')
    async def pending(statement_id: int, authorization: str | None = Header(None)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        return {'items': await bank_posting.pending(await get_pool(), require_firm(info), statement_id)}

    @router.post('/{statement_id}/posting/{token}/result')
    async def result(statement_id: int, token: str, req: BankPostingResult, authorization: str | None = Header(None)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        try:
            return await bank_posting.finish(await get_pool(), require_firm(info), info['user_id'],
                statement_id, token, req.result)
        except bank_posting.PostingConflict as exc:
            raise HTTPException(409, str(exc)) from exc

    return router
