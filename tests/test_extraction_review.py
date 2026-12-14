"""Source gaps cannot disappear behind balanced arithmetic or stale approvals."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from accounting import extraction_review as review, bank_review, bank_extraction
from accounting.local_contract import safe_draft
from accounting.local_statement import extract_local_statement
from tests.test_statement_config import statement
from tests.test_bank_review import bank_db as bank_db


def test_safe_draft_retains_valid_rows_but_not_placeholder_financials(tmp_path):
    candidate = extract_local_statement(statement(tmp_path/'source.pdf'))
    candidate.update(accepted=False, reasons=['unassigned_financial_text'])
    candidate['transactions'][1]['amount'] = None
    draft = safe_draft(candidate)
    assert len(draft['transactions']) == 2
    assert draft['unresolved_regions'][0]['reason'] == 'unsafe_transaction_fields'
    result = review.build(draft,'a'*64)
    report = {'status':'PASSED OK','checks':{},'review':result}
    assert not review.refresh(report)['permission_to_post']
    assert review.refresh(report)['completeness'] == 'incomplete'
    for bad in ('missing_account_number','unsupported_currency'):
        broken = deepcopy(candidate)
        if bad == 'missing_account_number': broken['meta']['account_number'] = ''
        else: broken['unsupported'] = True
        assert safe_draft(broken) is None


def test_balancing_omissions_do_not_resolve_coverage_and_ids_ignore_ui_order(tmp_path):
    candidate = extract_local_statement(statement(tmp_path/'source.pdf'))
    candidate.update(accepted=False,reasons=['unassigned_financial_text'])
    state = review.build(candidate,'b'*64)
    report = {'review':state,'checks':{'total_debits':{'ok':True},'total_credits':{'ok':True},'closing_balance':{'ok':True}},'status':'PASSED OK'}
    ids = [i['id'] for i in state['issues']]
    assert review.refresh(report,list(reversed([{'id':n,'source_evidence':{'source_id':r['source_id']}} for n,r in enumerate(candidate['transactions'],100)])))['posting_blockers']
    assert [i['id'] for i in state['issues']] == ids


@pytest.mark.asyncio
async def test_partial_upload_returns_blocked_draft_with_source_evidence(tmp_path,monkeypatch):
    path = statement(tmp_path/'source.pdf',blank_last=True)
    candidate = extract_local_statement(path)
    candidate.update(accepted=False,reasons=['unresolved_table_content'])
    monkeypatch.setattr(bank_extraction,'get_settings',lambda: SimpleNamespace(BANK_EXTRACTION_STRATEGY='library_first',BANK_FULL_AI_ENABLED=False))
    monkeypatch.setattr(bank_extraction,'_try_local_statement',AsyncMock(return_value=candidate))
    monkeypatch.setattr(bank_extraction,'apply_saved_ledger_mappings',AsyncMock())
    result = await bank_extraction._extract_pdf(path,'Example',1,'test')
    assert len(result['transactions']) == 3
    assert all(t['source_id'] and t['source_rects'] for t in result['transactions'])
    state = result['validation_report']['review']
    assert state['source_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert state['label'] == 'Blocked review draft'
    assert not state['permission_to_post']


@pytest.mark.asyncio
async def test_audited_resolution_scope_revision_and_edit_invalidation(bank_db,tmp_path,monkeypatch):
    pool,_ = bank_db
    path = statement(tmp_path/'qa.pdf',blank_last=True)
    candidate = extract_local_statement(path)
    state = review.build(candidate,hashlib.sha256(path.read_bytes()).hexdigest())
    optional = next(i for i in state['issues'] if i['fields'] == ['description'])
    optional['transaction_ids'] = [120]
    # Isolate the blank-field decision; all other fields in this fixture are printed.
    assert len(state['issues']) == 1
    monkeypatch.setattr('settings.get_settings',lambda:SimpleNamespace(DOCS_DIR=str(tmp_path)))
    async with pool.acquire() as conn:
        report = review.object_value(await conn.fetchval('SELECT validation_report_json FROM statements WHERE id=1'))
        report['review'] = state
        await conn.execute('UPDATE statements SET file_name=$1,validation_report_json=$2 WHERE id=1','qa.pdf',json.dumps(report,default=str))
        await conn.execute('UPDATE transactions SET narration=$1,source_evidence=$2 WHERE id=120','',json.dumps({'source_id':candidate['transactions'][-1]['source_id']}))
    for firm in (2,):
        with pytest.raises(bank_review.ReviewConflict):
            await review.resolve(pool,firm,1,1,1,optional['id'],'confirm_blank','Checked source field',[],True)
    with pytest.raises(ValueError,match='Confirm'):
        await review.resolve(pool,1,1,1,1,optional['id'],'confirm_blank','Checked source field',[],False)
    with pytest.raises(ValueError,match='cannot resolve'):
        await review.resolve(pool,1,1,1,1,optional['id'],'not_transaction','Checked source field',[],True)
    done = await review.resolve(pool,1,1,1,1,optional['id'],'confirm_blank','Narration is blank in the source',[],True)
    assert done['permission_to_post']
    assert (await review.read(pool,1,1))['issues'][0]['resolution']['user_id'] == 1
    with pytest.raises(bank_review.ReviewConflict):
        await review.resolve(pool,1,1,1,1,optional['id'],'confirm_blank','Checked source field',[],True)
    await bank_review.mutate(pool,1,1,{120:1},{'narration':'corrected narration'})
    changed = await review.read(pool,1,1)
    assert changed['revision'] == 3
    assert changed['issues'][0]['state'] == 'open'
    assert not changed['permission_to_post']
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM bank_review_events WHERE action='source_issue_resolved'") == 1


def test_legacy_unknown_and_failed_summary_are_never_absence():
    state = review.refresh({'status':'PASSED OK','checks':{}})
    assert state['completeness'] == 'unknown' and not state['permission_to_post']
    from accounting.recipe_extraction import summary_fields
    assert summary_fields({},failed=True)['closing_balance']['status'] == 'request_failed'
    assert summary_fields({'uncertain_fields':[{}]})['closing_balance']['status'] == 'ambiguous'


def test_null_balance_still_retained_in_blocked_draft(tmp_path):
    candidate = extract_local_statement(statement(tmp_path/'balance.pdf'))
    candidate['transactions'][0]['balance'] = None
    candidate.update(accepted=False,reasons=['unassigned_financial_text'])
    draft = safe_draft(candidate)
    assert len(draft['transactions']) == 3
    assert any(i['fields'] == ['balance'] for i in review.build(draft,'c'*64)['issues'])


def test_invalid_financial_fields_are_not_saved_even_when_balanced(tmp_path):
    candidate = extract_local_statement(statement(tmp_path/'invalid.pdf'))
    for field, value in [('date','bad'),('amount',Decimal('0')),('direction','unknown'),('source_rects',[])]:
        changed = deepcopy(candidate)
        changed['transactions'][0][field] = value
        changed['accepted'] = False
        assert len(safe_draft(changed)['transactions']) == 2


@pytest.mark.asyncio
async def test_absent_totals_need_each_audited_decision_and_never_become_passed(bank_db,tmp_path,monkeypatch):
    pool,_ = bank_db
    path = statement(tmp_path/'totals.pdf')
    candidate = extract_local_statement(path)
    candidate['summary'] = {}
    candidate['recipe_extraction'] = {'summary_fields':{k:{'status':'request_failed'} for k in review.TOTALS}}
    state = review.build(candidate,hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    async with pool.acquire() as conn:
        report = review.object_value(await conn.fetchval('SELECT validation_report_json FROM statements WHERE id=1'))
        report.update(review=state, status='PARTIAL', extracted_summary={})
        await conn.execute("UPDATE statements SET file_name='totals.pdf',validation_status='PARTIAL',validation_report_json=$1 WHERE id=1",json.dumps(report,default=str))
    for index,item in enumerate(state['issues']):
        result = await review.resolve(pool,1,1,1,index+1,item['id'],'totals_unavailable','Reviewed all pages; this total is not printed',[],True)
        assert result['permission_to_post'] == (index == len(state['issues'])-1)
    assert result['label'] == 'Reviewed — totals unavailable'
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT * FROM statements WHERE id=1')
        bank_review.require_current_validation(row)
        assert review.object_value(row['validation_report_json'])['extracted_summary'] == {}
        await review.verify_source(row)
        path.write_bytes(b'changed source')
        with pytest.raises(bank_review.ReviewConflict,match='changed'):
            await review.verify_source(row)


@pytest.mark.asyncio
async def test_summary_only_retry_retains_transactions_and_failed_field_outcome(bank_db,tmp_path,monkeypatch):
    from accounting import config_extraction
    pool,_ = bank_db
    path = statement(tmp_path/'retry.pdf')
    candidate = extract_local_statement(path)
    candidate['summary'] = {}
    state = review.build(candidate,hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    mock = AsyncMock(side_effect=TimeoutError('simulated provider timeout'))
    monkeypatch.setattr(config_extraction,'summary_only',mock)
    async with pool.acquire() as conn:
        report = review.object_value(await conn.fetchval('SELECT validation_report_json FROM statements WHERE id=1'))
        report.update(review=state,status='PARTIAL',extracted_summary={})
        await conn.execute("UPDATE statements SET file_name='retry.pdf',validation_status='PARTIAL',validation_report_json=$1 WHERE id=1",json.dumps(report,default=str))
        before = await conn.fetch('SELECT * FROM transactions WHERE statement_id=1 ORDER BY id')
    admitted = await review.retry_summary(pool,1,1,1,1)
    assert admitted['status']=='queued'
    from accounting.durable_jobs import worker_once
    await worker_once(pool)
    result=await review.read(pool,1,1)
    assert result['summary_fields']['total_debits']['status'] == 'request_failed'
    assert not result['permission_to_post']
    async with pool.acquire() as conn:
        assert before == await conn.fetch('SELECT * FROM transactions WHERE statement_id=1 ORDER BY id')
    with pytest.raises(bank_review.ReviewConflict):
        await review.retry_summary(pool,1,1,1,1)
    mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_reviewers_only_one_revision_wins(bank_db,tmp_path,monkeypatch):
    import asyncio
    pool,_ = bank_db
    path = statement(tmp_path/'concurrent.pdf',blank_last=True)
    candidate = extract_local_statement(path)
    state = review.build(candidate,hashlib.sha256(path.read_bytes()).hexdigest())
    state['issues'][0]['transaction_ids'] = [120]
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    async with pool.acquire() as conn:
        report = review.object_value(await conn.fetchval('SELECT validation_report_json FROM statements WHERE id=1'))
        report['review'] = state
        await conn.execute("UPDATE statements SET file_name='concurrent.pdf',validation_report_json=$1 WHERE id=1",json.dumps(report,default=str))
        await conn.execute("UPDATE transactions SET narration='',source_evidence=$1 WHERE id=120",json.dumps({'source_id':candidate['transactions'][-1]['source_id']}))
    results = await asyncio.gather(*(review.resolve(pool,1,1,1,1,state['issues'][0]['id'],'confirm_blank','Source checked: blank narration',[],True) for _ in range(2)),return_exceptions=True)
    assert sum(isinstance(r,dict) for r in results) == 1
    assert sum(isinstance(r,bank_review.ReviewConflict) for r in results) == 1


@pytest.mark.parametrize('pages',[1,2,10,100,500])
def test_page_count_mechanics_keep_all_rows_and_source_ids(tmp_path,pages):
    candidate = extract_local_statement(statement(tmp_path/'mechanics.pdf',pages))
    assert candidate['accepted'],candidate['reasons']
    assert len(candidate['transactions']) == pages*3
    assert candidate['transactions'][-1]['balance'] == Decimal(10000-pages*30)
    state = review.build(candidate,'d'*64)
    assert len({r['source_id'] for r in candidate['transactions']}) == pages*3
    assert state['completeness'] == 'complete'


@pytest.mark.asyncio
async def test_upload_draft_review_correction_revalidation_and_retry(billing_db,tmp_path,monkeypatch):
    from accounting import processing, entitlements
    import main
    db = billing_db
    path = statement(tmp_path/'upload.pdf',blank_last=True)
    raw = path.read_bytes()
    candidate = extract_local_statement(path)
    candidate.update(accepted=False,reasons=['unassigned_footer_text'],unresolved_regions=[{
        'reason':'unassigned_footer_text','source_rects':[{'page':1,'x':0,'y':.9,'w':1,'h':.05}]}])
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    monkeypatch.setenv('BANK_EXTRACTION_STRATEGY','library_first')
    monkeypatch.setenv('BANK_FULL_AI_ENABLED','false')
    monkeypatch.setattr(bank_extraction,'_try_local_statement',AsyncMock(return_value=candidate))
    monkeypatch.setattr(bank_extraction,'apply_saved_ledger_mappings',AsyncMock())
    async def extractor(path,bank,company,stored,**kwargs):
        return await bank_extraction._extract_pdf(path,bank,company,stored)
    job,_ = await entitlements.admit(db.pool,7,11,10,'hardening-upload','synthetic-source','bank')
    result = await processing.run(db.pool,job,lambda:processing.extract_bank([('upload.pdf',raw)],10,'Example',str(tmp_path),extractor,None,None,job['id']))
    assert result['status'] == 'complete' and result['result'][0]['review_required']
    sid = result['result'][0]['id']
    assert await entitlements.finish(db.pool,job['id'],None,processing.persist) == result
    async with db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT COUNT(*) FROM statements') == 1
    saved = await db.database.get_statement_by_id_for_firm(sid,7)
    source = tmp_path/saved['file_name']
    assert source.exists() and source.read_bytes() == raw
    original = review.object_value(saved['original_extraction_json'])
    state = await review.read(db.pool,7,sid)
    footer = next(i for i in state['issues'] if i['reason']=='unassigned_footer_text')
    state = await review.resolve(db.pool,7,11,sid,state['revision'],footer['id'],'not_transaction','Footer checked; no financial transaction in this region',[],True)
    blank = next(i for i in state['issues'] if i['fields']==['description'])
    txid = blank['transaction_ids'][0]
    async with db.pool.acquire() as conn:
        account=await conn.fetchval("INSERT INTO company_bank_accounts(company_id,label,account_identifier,currency,tally_ledger) VALUES(10,'Synthetic','123','INR','QA Bank') RETURNING id")
        await conn.execute('UPDATE statements SET bank_account_id=$2,bank_account_revision=1 WHERE id=$1',sid,account)
    with pytest.raises(bank_review.ValidationConflict):
        await bank_review.mutate(db.pool,7,11,{txid:1},{'is_saved':1})
    await bank_review.mutate(db.pool,7,11,{txid:1},{'narration':'User supplied narration','ledger':'Expenses'})
    state = await review.read(db.pool,7,sid)
    state = await review.resolve(db.pool,7,11,sid,state['revision'],blank['id'],'corrected','Source blank checked; reviewer supplied a narration',[],True)
    monkeypatch.setattr(main,'_get_caller_info',AsyncMock(return_value={'firm_id':7,'user_id':11}))
    response = await main.revalidate_statement(sid,main.StatementRevalidateRequest(),authorization='synthetic')
    assert json.loads(response.body)['validation']['review']['permission_to_post']
    rows = await db.database.get_transactions(sid)
    row = next(r for r in rows if r['id']==txid)
    await bank_review.mutate(db.pool,7,11,{txid:row['revision']},{'is_saved':1})
    saved = await db.database.get_statement_by_id_for_firm(sid,7)
    bank_review.require_current_validation(saved)
    await review.verify_source(saved)
    assert review.object_value(saved['original_extraction_json']) == original
    assert original['statement'][-1]['Description'] == ''
    assert source.exists()


def test_same_coverage_problem_on_different_pages_keeps_each_region(tmp_path):
    candidate = extract_local_statement(statement(tmp_path/'pages.pdf',3))
    candidate['unresolved_regions'] = [{'reason':'needs_ocr','source_rects':[{'page':2,'x':0,'y':0,'w':1,'h':1}]}]
    candidate['pages'][1]['issues'] = ['needs_ocr']
    candidate['pages'][2]['issues'] = ['needs_ocr']
    candidate['reasons'] = ['needs_ocr']
    issues = [i for i in review.build(candidate,'e'*64)['issues'] if i['reason']=='needs_ocr']
    assert len(issues) == 2
    assert {r['page'] for i in issues for r in i['source_rects']} == {2,3}


def test_uncertain_summary_cell_preserves_other_printed_fields(tmp_path):
    from tests.test_statement_recipes import statement as source,classification
    from accounting.statement_hints import read_evidence,summary_context
    from accounting.statement_guidance import compact_packet,bind_compact
    pdf = tmp_path/'summary-cells.pdf'
    source(pdf)
    evidence = summary_context(read_evidence(pdf))
    packet,contract = compact_packet(evidence,include_layouts=False)
    packet['phase'] = 'summary'
    classified = classification(packet)
    key = next(k for k,pairs in packet['documents'].items() if pairs[0]['label'].strip(' :')=='Closing Balance')
    classified['documents'][key].update(field='unknown',scope='unknown')
    result = bind_compact(evidence,packet,contract.model_validate(classified).model_dump())
    assert result['uncertain_fields']
    assert any(s['field']=='opening_balance' and s['value']=='100000.00' for s in result['summaries'])
    assert not any(s['field']=='closing_balance' for s in result['summaries'])


@pytest.mark.asyncio
async def test_source_region_uses_saved_decimal_rects_rotation_and_authorization(bank_db,tmp_path,monkeypatch):
    import fitz
    import httpx
    from fastapi import FastAPI,HTTPException
    from accounting.bank_api import create_router
    pool,_ = bank_db
    path=tmp_path/'rotated.pdf'
    with fitz.open() as doc:
        page=doc.new_page(width=300,height=400)
        page.insert_text((40,70),'Source evidence')
        page.set_cropbox(fitz.Rect(10,10,290,390))
        page.set_rotation(90)
        doc.save(path)
    item=review.issue('e'*64,'unassigned_financial_text',rects=[{'page':1,'x':'0','y':'0','w':'1','h':'1'}],actions=['not_transaction'])
    async with pool.acquire() as conn:
        report=review.object_value(await conn.fetchval('SELECT validation_report_json FROM statements WHERE id=1'))
        report['review']['issues']=[item]
        await conn.execute("UPDATE statements SET file_name='rotated.pdf',validation_report_json=$1 WHERE id=1",json.dumps(report))
    async def caller(authorization):
        if authorization!='Bearer synthetic':raise HTTPException(401)
        return {'firm_id':1,'user_id':1}
    async def owned(info,statement):
        if statement!=1:raise HTTPException(404)
    async def get_pool():return pool
    app=FastAPI();app.include_router(create_router(caller,lambda info:info['firm_id'],owned,get_pool))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        url=f'/api/bank-review/1/issues/{item["id"]}/region/0'
        assert (await client.get(url)).status_code==401
        client.headers['Authorization']='Bearer synthetic'
        assert (await client.get(url.replace('/1/','/2/'))).status_code==404
        response=await client.get(url)
        assert response.status_code==200,response.text
        assert response.headers['cache-control']=='private, no-store'
        data=response.json()
        assert data['rotation']==90 and data['cropbox']==[10,10,290,390]
        assert 'Source' in [w['text'] for w in data['words']]
        assert (await client.get(url[:-1]+'9')).status_code==404
