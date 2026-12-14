"""Explicit bank context and audited duplicate exceptions at posting admission."""
import json
from collections import defaultdict
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field, field_validator

from accounting.extraction_review import digest, object_value
from accounting.imports import iso_date


class AccountRequest(BaseModel):
    label: str = Field(min_length=1,max_length=100)
    account_identifier: str = Field(min_length=1,max_length=128)
    currency: str = Field(pattern='^INR$')
    tally_ledger: str = Field(min_length=1,max_length=256)
    revision: int | None = Field(default=None,ge=1)


    @field_validator('label','account_identifier','tally_ledger')
    @classmethod
    def nonblank(cls,value):
        if not value.strip():
            raise ValueError('A nonblank value is required')
        return value.strip()


class Binding(BaseModel):
    account_id: int = Field(gt=0)
    account_revision: int = Field(gt=0)
    expected_revision: int = Field(gt=0)


class Approval(BaseModel):
    revisions: dict[int,int] = Field(min_length=1,max_length=5000)
    reason: str = Field(min_length=8,max_length=2000)

    @field_validator('reason')
    @classmethod
    def meaningful_reason(cls,value):
        if len(value.strip())<8:
            raise ValueError('Explain the duplicate exception in at least eight characters')
        return value.strip()


async def require_account(conn,statement,revision=None):
    from accounting.bank_posting import PostingConflict
    row=await conn.fetchrow('''SELECT a.* FROM statements s JOIN company_bank_accounts a ON a.id=s.bank_account_id AND a.company_id=s.company_id
        WHERE s.id=$1 AND s.deleted_at IS NULL AND s.bank_account_revision=a.revision FOR SHARE OF a''',statement)
    if not row or (revision is not None and row['revision']!=revision):
        raise PostingConflict('Confirm the bank account, INR currency and Tally bank ledger before verifying or posting')
    return dict(row)


def row_identity(row, *, possible=False):
    original=object_value(row.get('imported_identity'))
    value=original or {'date':row.get('tx_date'),'narration':row.get('narration'),'reference':row.get('cheque_no'),
        'direction':row.get('direction'),'amount':row.get('amount'),'balance':row.get('balance')}
    try:
        date=iso_date(value.get('date'))
    except ValueError:
        date=str(value.get('date') or '')
    def money(key):
        return str(Decimal(str(value[key])).normalize()) if value.get(key) is not None else ''
    if possible:
        return digest([date,value.get('direction'),money('amount')])
    return digest([date,' '.join((value.get('narration') or '').split()).lower(),value.get('reference') or '',value.get('direction'),money('amount'),money('balance')])


async def duplicate_matches(conn,statement,account,rows):
    existing=await conn.fetch('''SELECT t.*,s.validation_report_json FROM transactions t JOIN statements s ON s.id=t.statement_id
        WHERE s.bank_account_id=$1 AND s.id<>$2 AND (t.posting_batch_id IS NOT NULL OR t.tally_synced=1 OR t.tally_pushed_at IS NOT NULL) ORDER BY t.id''',account['id'],statement)
    source_hash=object_value(await conn.fetchval('SELECT validation_report_json FROM statements WHERE id=$1',statement)).get('review',{}).get('source_sha256')
    previous=defaultdict(list)
    for row in existing:
        previous[row_identity(row,possible=True)].append({'identity':row_identity(row),'statement_id':row['statement_id'],'transaction_id':row['id'],'pending':bool(row['posting_batch_id']),'kind':'exact_source' if source_hash and source_hash==object_value(row['validation_report_json']).get('review',{}).get('source_sha256') else 'transaction_overlap'})
    result=[]
    for row in rows:
        matches=[]
        for candidate in previous[row_identity(row,possible=True)]:
            match={key:value for key,value in candidate.items() if key!='identity'}
            if match['kind']=='exact_source' and candidate['identity']!=row_identity(row):
                match['kind']='transaction_overlap'
            matches.append(match)
        if matches:result.append({'transaction_id':row['id'],'matches':matches})
    return result


async def check_duplicates(conn,firm,user,statement,account,rows,approval=None):
    from accounting.bank_posting import PostingConflict
    matches=await duplicate_matches(conn,statement,account,rows)
    if not matches:
        return
    fingerprint=digest([account['id'],account['revision'],{str(r['id']):r['revision'] for r in rows},matches])
    if any(match['pending'] for entry in matches for match in entry['matches']):
        raise PostingConflict('Matching transactions have unresolved posting batches; reconcile them first')
    if approval:
        try:
            identifier=UUID(str(approval))
        except ValueError:
            raise PostingConflict('Invalid duplicate approval') from None
        accepted=await conn.fetchval('''UPDATE posting_duplicate_approvals SET consumed_at=NOW()
            WHERE id=$1 AND firm_id=$2 AND statement_id=$3 AND fingerprint=$4 AND consumed_at IS NULL
            AND EXISTS(SELECT 1 FROM users u WHERE u.id=approved_by AND u.role='admin' AND u.is_active=1 AND u.deleted_at IS NULL) RETURNING id''',identifier,firm,statement,fingerprint)
        if accepted:
            return
    raise HTTPException(409,detail={'code':'duplicate_posting_review','message':'Previously posted transactions match. An administrator must approve these specific repeated rows.','matches':matches})


def create_router(pool,caller,require_company,require_statement,admin):
    router=APIRouter(prefix='/api')

    @router.get('/companies/{company_id}/bank-accounts')
    async def listing(company_id:int,authorization:str|None=Header(None)):
        await require_company(await caller(authorization),company_id)
        async with (await pool()).acquire() as conn:
            return [dict(r) for r in await conn.fetch('SELECT * FROM company_bank_accounts WHERE company_id=$1 ORDER BY label,id',company_id)]

    @router.post('/companies/{company_id}/bank-accounts')
    async def create(company_id:int,body:AccountRequest,authorization:str|None=Header(None)):
        await require_company(await caller(authorization),company_id)
        async with (await pool()).acquire() as conn:
            row=await conn.fetchrow('''INSERT INTO company_bank_accounts(company_id,label,account_identifier,currency,tally_ledger)
                VALUES($1,$2,$3,$4,$5) ON CONFLICT(company_id,account_identifier) DO NOTHING RETURNING *''',company_id,body.label.strip(),body.account_identifier.strip(),body.currency,body.tally_ledger.strip())
        if not row:
            raise HTTPException(409,'Account already exists; select it or revise its mapping')
        return dict(row)

    @router.patch('/companies/{company_id}/bank-accounts/{account_id}')
    async def update(company_id:int,account_id:int,body:AccountRequest,authorization:str|None=Header(None)):
        info=await caller(authorization)
        await require_company(info,company_id)
        async with (await pool()).acquire() as conn, conn.transaction():
            await conn.fetch('SELECT id FROM statements WHERE bank_account_id=$1 ORDER BY id FOR UPDATE',account_id)
            if await conn.fetchval('SELECT 1 FROM transactions t JOIN statements s ON s.id=t.statement_id WHERE s.bank_account_id=$1 AND t.posting_batch_id IS NOT NULL LIMIT 1',account_id):
                raise HTTPException(409,'Resolve pending posting before changing this bank mapping')
            row=await conn.fetchrow('''UPDATE company_bank_accounts SET label=$3,tally_ledger=$4,revision=revision+1
                WHERE id=$1 AND company_id=$2 AND revision=$5 AND account_identifier=$6 RETURNING *''',account_id,company_id,body.label.strip(),body.tally_ledger.strip(),body.revision,body.account_identifier.strip())
            if not row:
                raise HTTPException(409,'Mapping changed or account identity differs. Reload; create a separate account for a different identity.')
            await conn.execute('INSERT INTO operation_audit(action,actor,details) VALUES($1,$2,$3::jsonb)','bank_mapping_changed',str(info['user_id']),json.dumps({'account_id':account_id,'revision':row['revision']}))
        return dict(row)

    @router.get('/bank-review/{statement_id}/account')
    async def current(statement_id:int,authorization:str|None=Header(None)):
        await require_statement(await caller(authorization),statement_id)
        async with (await pool()).acquire() as conn:
            row=await conn.fetchrow('''SELECT a.*,s.review_revision AS statement_revision,s.bank_account_revision FROM statements s
                LEFT JOIN company_bank_accounts a ON a.id=s.bank_account_id WHERE s.id=$1''',statement_id)
        return dict(row)

    @router.put('/bank-review/{statement_id}/account')
    async def bind(statement_id:int,body:Binding,authorization:str|None=Header(None)):
        info=await caller(authorization)
        await require_statement(info,statement_id)
        async with (await pool()).acquire() as conn, conn.transaction():
            statement=await conn.fetchrow('SELECT * FROM statements WHERE id=$1 FOR UPDATE',statement_id)
            if statement['review_revision']!=body.expected_revision:
                raise HTTPException(409,'Statement changed; reload before confirming its account')
            if await conn.fetchval('SELECT 1 FROM transactions WHERE statement_id=$1 AND (posting_batch_id IS NOT NULL OR tally_synced=1 OR tally_pushed_at IS NOT NULL) LIMIT 1',statement_id):
                raise HTTPException(409,'Posted or pending statements cannot change account')
            account=await conn.fetchrow('SELECT * FROM company_bank_accounts WHERE id=$1 AND company_id=$2 AND revision=$3 FOR SHARE',body.account_id,statement['company_id'],body.account_revision)
            if not account:
                raise HTTPException(409,'Account mapping changed; reload')
            printed=str(statement['account_no'] or '').replace(' ','').replace('-','')
            selected=account['account_identifier'].replace(' ','').replace('-','')
            if printed.isdigit() and len(printed)>4 and printed!=selected:
                raise HTTPException(409,'The printed account number differs from the selected account. Check the original source.')
            report=object_value(statement['validation_report_json'])
            report['tabular_context_required']=False
            await conn.execute('UPDATE statements SET bank_account_id=$2,bank_account_revision=$3,review_revision=review_revision+1,validation_report_json=$4 WHERE id=$1',statement_id,body.account_id,body.account_revision,json.dumps(report))
            await conn.execute('UPDATE transactions SET is_saved=0,revision=revision+1 WHERE statement_id=$1',statement_id)
            await conn.execute('INSERT INTO bank_review_events(firm_id,user_id,statement_id,action,details) VALUES($1,$2,$3,$4,$5::jsonb)',info['firm_id'],info['user_id'],statement_id,'bank_account_confirmed',json.dumps(dict(account)))
        return {'ok':True}

    @router.post('/bank-review/{statement_id}/duplicate-approval')
    async def approve(statement_id:int,body:Approval,authorization:str|None=Header(None)):
        info=await caller(authorization)
        firm,user=await admin(info)
        await require_statement(info,statement_id)
        async with (await pool()).acquire() as conn, conn.transaction():
            await conn.fetchrow('SELECT id FROM statements WHERE id=$1 FOR UPDATE',statement_id)
            account=await require_account(conn,statement_id)
            rows=await conn.fetch('SELECT * FROM transactions WHERE statement_id=$1 AND id=ANY($2::int[]) ORDER BY id FOR UPDATE',statement_id,sorted(body.revisions))
            if {r['id']:r['revision'] for r in rows}!=body.revisions or any(r['posting_batch_id'] or r['tally_synced'] or r['tally_pushed_at'] for r in rows):
                raise HTTPException(409,'Rows changed or are already locked')
            matches=await duplicate_matches(conn,statement_id,account,rows)
            if not matches or any(m['pending'] for item in matches for m in item['matches']):
                raise HTTPException(409,'No overridable posted match exists')
            fingerprint=digest([account['id'],account['revision'],{str(r['id']):r['revision'] for r in rows},matches])
            identifier=uuid4()
            await conn.execute('INSERT INTO posting_duplicate_approvals(id,firm_id,statement_id,approved_by,fingerprint,reason) VALUES($1,$2,$3,$4,$5,$6)',identifier,firm,statement_id,user['id'],fingerprint,body.reason.strip())
            await conn.execute('INSERT INTO bank_review_events(firm_id,user_id,statement_id,action,details) VALUES($1,$2,$3,$4,$5::jsonb)',firm,user['id'],statement_id,'duplicate_posting_approved',json.dumps({'approval':str(identifier),'matches':matches,'reason':body.reason.strip()}))
        return {'approval_id':str(identifier)}
    return router
