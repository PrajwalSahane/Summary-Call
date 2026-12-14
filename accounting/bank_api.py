"""Bank review contracts; authorization is supplied by the host application."""
from datetime import date
import csv
import io
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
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


class IssueResolution(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=1)
    issue_id: str = Field(min_length=1,max_length=64)
    resolution: Literal['confirm_blank','corrected','entries_supplied','not_transaction','source_reviewed','totals_unavailable']
    reason: str = Field(min_length=8,max_length=2000)
    transaction_ids: list[int] = Field(default_factory=list,max_length=10000)
    source_checked: bool


class SummaryRetry(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=1)


class BankDelete(BaseModel):
    revisions: dict[int, int] = Field(min_length=1, max_length=100)


class BankPrepare(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    revisions: dict[int, int] = Field(min_length=1, max_length=5000)
    company: str = Field(min_length=1, max_length=256)
    tally_url: str = Field(min_length=1, max_length=2048)
    bridge_id: str | None = None
    account_revision: int | None = None
    duplicate_approval: str | None = None
    include_sv_range: bool = True


class TallyXmlRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    revisions: dict[int, int] = Field(min_length=1, max_length=5000)
    parts: Literal['masters_only', 'vouchers_only'] = 'vouchers_only'
    party_ledger: str = Field(default='', max_length=256)
    party_parent: str = Field(default='Sundry Creditors', max_length=256)
    bank_parent: str = Field(default='Bank Accounts', max_length=256)
    auto_create: bool = False
    existing_ledgers: list[str] = Field(default_factory=list, max_length=5000)
    include_sv_range: bool = True


class FormatDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    note: str = Field(min_length=8, max_length=2000)


class BankPostingResult(BaseModel):
    result: dict


def create_router(get_caller, require_firm, require_statement, get_pool):
    router = APIRouter(prefix='/api/bank-review', tags=['Bank review'])

    @router.get('/{statement_id}/issues')
    async def issues(statement_id: int, authorization: str | None = Header(None), page:int=Query(1,ge=1), page_size:int=Query(50,ge=1,le=100), state:Literal["all","open"]="open", data_revision:int|None=Query(None,ge=1)):
        from accounting.extraction_review import read
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        if page>1 and data_revision is None:
            raise HTTPException(409,'Reload issues from page one')
        try:
            return await read(await get_pool(), require_firm(info), statement_id,page=page,page_size=page_size,state=state,data_revision=data_revision)
        except bank_review.ReviewConflict as exc:
            raise HTTPException(409,str(exc)) from exc

    @router.post('/{statement_id}/issues/resolve')
    async def resolve_issue(statement_id: int, request: IssueResolution, authorization: str | None = Header(None)):
        from accounting.extraction_review import resolve
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        try:
            review=await resolve(await get_pool(), require_firm(info), info['user_id'], statement_id,
                request.expected_revision, request.issue_id, request.resolution, request.reason,
                request.transaction_ids, request.source_checked)
            items=[i for i in review['issues'] if i['state'] not in ('resolved','superseded')]
            review.update(issues=items[:50],total=len(items),page=1,page_size=50)
            review.pop('posting_blockers',None)
            return review
        except bank_review.ReviewConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post('/{statement_id}/summary-retry')
    async def retry_summary(statement_id: int, request: SummaryRetry, authorization: str | None = Header(None)):
        from accounting.extraction_review import retry_summary
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        try:
            return await retry_summary(await get_pool(),require_firm(info),info['user_id'],statement_id,request.expected_revision)
        except bank_review.ReviewConflict as exc:
            raise HTTPException(409,str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc

    @router.get('/{statement_id}/issues/{issue_id}/region/{index}')
    async def region(statement_id: int, issue_id: str, index: int, authorization: str | None = Header(None)):
        import asyncio
        from pathlib import Path
        from settings import get_settings
        from accounting.extraction_review import read
        info = await get_caller(authorization)
        source = await require_statement(info,statement_id)
        pool = await get_pool()
        review = await read(pool,require_firm(info),statement_id)
        item = next((i for i in review['issues'] if i['id'] == issue_id),None)
        if not item or not 0 <= index < len(item['source_rects']):
            raise HTTPException(404,'Source region unavailable')
        async with pool.acquire() as conn:
            source = await conn.fetchval('SELECT file_name FROM statements WHERE id=$1',statement_id)
        root = Path(get_settings().DOCS_DIR).resolve()
        path = (root/source).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(404,'Source PDF unavailable')
        def render():
            import fitz
            box = item['source_rects'][index]
            with fitz.open(path) as doc:
                if not 1 <= box['page'] <= len(doc):
                    raise HTTPException(404,'Source page unavailable')
                page = doc[box['page']-1]
                width,height = page.rect.width,page.rect.height
                x,y,w,h = (float(box[key]) for key in ('x','y','w','h'))
                rect = fitz.Rect(x*width,y*height,(x+w)*width,(y+h)*height)
                page.draw_rect(rect * page.derotation_matrix,color=(1,0.2,0),width=2)
                import base64
                image = page.get_pixmap(matrix=fitz.Matrix(min(2,1400/width,1800/height),min(2,1400/width,1800/height)),alpha=False).tobytes('png')
                words = page.get_text('words',clip=rect * page.derotation_matrix)[:200]
                return {'image':base64.b64encode(image).decode(), 'engine':'pymupdf',
                        'words':[{'id':f'region-{index}-{n}', 'bbox':list(w[:4]), 'text':w[4]} for n,w in enumerate(words)],
                        'rotation':page.rotation, 'cropbox':list(page.cropbox), 'coordinate_system':'unrotated PDF points; image uses display coordinates'}
        from fastapi.responses import JSONResponse
        return JSONResponse(await asyncio.to_thread(render),headers={'Cache-Control':'private, no-store'})

    @router.get('/{statement_id}/export')
    async def export(statement_id: int, authorization: str | None = Header(None)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        pool = await get_pool()
        async def chunks():
            from accounting.extraction_review import refresh, object_value
            async with pool.acquire() as conn, conn.transaction(isolation='repeatable_read',readonly=True):
                statement=await conn.fetchrow("SELECT s.* FROM statements s JOIN companies c ON c.id=s.company_id WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL",statement_id,require_firm(info))
                if not statement:
                    return
                label=refresh(object_value(statement['validation_report_json']))['label']
                output=io.StringIO(newline='')
                writer=csv.writer(output)
                writer.writerow(['Date','Narration','Reference','Voucher type','Direction','Amount','Balance','Ledger','Verified','Posted','Review status'])
                yield '\ufeff'+output.getvalue()
                output.seek(0);output.truncate(0)
                async for row in conn.cursor('''SELECT tx_date,narration,cheque_no,tx_type,direction,amount,balance,ledger,is_saved,tally_synced,tally_pushed_at
                    FROM transactions WHERE statement_id=$1 ORDER BY line_sort,id''',statement_id,prefetch=100):
                    cells=[]
                    for value in (row['tx_date'],row['narration'],row['cheque_no'],row['tx_type'],bank_review.transaction_direction(row),
                                  row['amount'],row['balance'],row['ledger'],bool(row['is_saved']),bool(row['tally_synced'] or row['tally_pushed_at'])):
                        if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@','\t','\r','\n')):
                            value="'"+value
                        cells.append('' if value is None else value)
                    writer.writerow([*cells,label])
                    yield output.getvalue()
                    output.seek(0);output.truncate(0)
        return StreamingResponse(chunks(),media_type='text/csv; charset=utf-8',
            headers={'Content-Disposition':f'attachment; filename="bank-statement-{statement_id}.csv"'})

    @router.get('/{statement_id}')
    async def listing(statement_id: int, authorization: str | None = Header(None),
                      page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
                      search: str = Query('', max_length=200),
                      status: Literal['', 'pending', 'verified', 'posted', 'attention', 'missing_details'] = '',
                      ledger: str = Query('', max_length=256), voucher_type: str = Query('', max_length=120),
                      date_from: date | None = None, date_to: date | None = None,
                      amount_min: Decimal | None = Query(None, ge=0, le=10**16),
                      amount_max: Decimal | None = Query(None, ge=0, le=10**16), data_revision:int|None=Query(None,ge=1)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        if date_from and date_to and date_from > date_to:
            raise HTTPException(422, 'Start date must be on or before end date')
        if amount_min is not None and amount_max is not None and amount_min > amount_max:
            raise HTTPException(422, 'Minimum amount must not exceed maximum amount')
        if page>1 and data_revision is None:
            raise HTTPException(409,'Reload from page one')
        try:
            return await bank_review.listing(await get_pool(), require_firm(info), statement_id,
                page=page, page_size=page_size, search=search, status=status, ledger=ledger,
                voucher_type=voucher_type, date_from=date_from, date_to=date_to,
                amount_min=amount_min, amount_max=amount_max, data_revision=data_revision)
        except bank_review.ReviewConflict as exc:
            raise HTTPException(409,str(exc)) from exc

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
                statement_id, req.revisions, req.company, req.tally_url, bridge_id=req.bridge_id,
                account_revision=req.account_revision, duplicate_approval=req.duplicate_approval,
                include_sv_range=req.include_sv_range)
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

    @router.get('/{statement_id}/posting/{token}')
    async def posting_status(statement_id:int,token:str,authorization:str|None=Header(None)):
        info=await get_caller(authorization)
        await require_statement(info,statement_id)
        async with (await get_pool()).acquire() as conn:
            row=await conn.fetchrow('SELECT * FROM bank_posting_batches WHERE token=$1 AND statement_id=$2 AND firm_id=$3',token,statement_id,require_firm(info))
        if not row:
            raise HTTPException(404,'Batch not found')
        return bank_posting.payload(row,include_xml=False)

    @router.post('/{statement_id}/posting/{token}/result')
    async def result(statement_id: int, token: str, req: BankPostingResult, authorization: str | None = Header(None)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        raise HTTPException(410,'Posting results must be reported directly by the enrolled bridge')

    @router.post('/{statement_id}/tally-xml')
    async def tally_xml(statement_id: int, req: TallyXmlRequest, authorization: str | None = Header(None)):
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        pool = await get_pool()
        async with pool.acquire() as conn:
            linked = await conn.fetchrow('''SELECT s.from_date,s.to_date,c.tally_company_name
                FROM statements s JOIN companies c ON c.id=s.company_id
                WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL''', statement_id, require_firm(info))
            account_ledger = await conn.fetchval('''SELECT a.tally_ledger FROM company_bank_accounts a
                JOIN statements s ON s.bank_account_id=a.id WHERE s.id=$1''', statement_id)
            rows = [dict(row) for row in await conn.fetch('''SELECT * FROM transactions
                WHERE id=ANY($1::int[]) AND statement_id=$2 ORDER BY id''', list(req.revisions), statement_id)]
        if not linked or len(rows) != len(req.revisions):
            raise HTTPException(422, 'Use transactions from this statement')
        from accounting.tally_xml import build_tally_xml
        try:
            return build_tally_xml(rows, parts=req.parts, tally_company=linked['tally_company_name'] or '',
                include_sv_range=req.include_sv_range, party_ledger=req.party_ledger,
                bank_ledger=account_ledger or '', party_parent=req.party_parent, bank_parent=req.bank_parent,
                auto_create=req.auto_create and req.parts == 'masters_only',
                existing_ledgers=req.existing_ledgers, statement_from=linked['from_date'],
                statement_to=linked['to_date'])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post('/{statement_id}/format/confirm')
    async def confirm_format(statement_id: int, req: FormatDecision, authorization: str | None = Header(None)):
        from accounting.format_promotion import confirm_format as promote
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        try:
            return await promote(await get_pool(), require_firm(info), info['user_id'], statement_id, req.note)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post('/{statement_id}/format/revoke')
    async def revoke_format(statement_id: int, req: FormatDecision, authorization: str | None = Header(None)):
        from accounting.format_promotion import revoke_format as revoke
        info = await get_caller(authorization)
        await require_statement(info, statement_id)
        try:
            return await revoke(await get_pool(), require_firm(info), info['user_id'], statement_id, req.note)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    return router
