"""Configuration reuse across new documents, with durable isolated storage and no live LLM."""
from contextlib import asynccontextmanager
from copy import deepcopy
from decimal import Decimal
import json
from unittest.mock import AsyncMock

import fitz
import pytest

from accounting import config_extraction, bank_extraction, layout_guidance
from accounting.local_contract import _valid_local_candidate
from accounting.local_statement import extract_local_statement
from accounting.statement_config import (CONFIG_ENGINE, LibraryConfig, bind_config_recipe, default_config,
    inspect_document, make_config_recipe)
from accounting.statement_recipes import RecipeStore, recipe_id


def statement(path, pages=1, *, account='00112233', opening=10000, ruled=True, shifted=False, grid_gap=0, blank_last=False):
    with fitz.open() as doc:
        for n in range(pages):
            page=doc.new_page(width=620,height=800)
            page.insert_text((25,30),'Example Bank')
            page.insert_text((25,50),'Account Number: '+account)
            if n == 0:page.insert_text((25,70),f'Opening Balance: {opening:.2f}',fontsize=9)
            xs=[20,115,335 if shifted else 300,400,485,595]
            if ruled:
                for x in xs:page.draw_line((x,90),(x,245))
                for y in [90,115,155,195,245]:page.draw_line((20+grid_gap,y),(595-grid_gap,y))
            for x,value in zip(xs,['Date','Narration','Debit','Credit','Balance']):
                page.insert_text((x+3,105),value,fontsize=8)
            for row,y in enumerate([140,180,220]):
                serial=n*3+row+1
                values=[f'{serial%28+1:02}/04/2026',f'Payment {serial}','10.00','',f'{opening-serial*10:.2f}']
                if blank_last and serial == pages*3:values[1]=''
                for x,value in zip(xs,values):
                    if value:page.insert_text((x+3,y),value,fontsize=8)
        for i,text in enumerate([f'Closing Balance: {opening-pages*30:.2f}',
                                  f'Total Debit Amount: {pages*30:.2f}','Total Credit Amount: 0.00']):
            doc[-1].insert_text((25,310+i*20),text,fontsize=9)
        doc.save(path)
    return path


@pytest.fixture
def summary_provider(monkeypatch):
    calls=[]
    mapping={'Account Number':'account_number','Opening Balance':'opening_balance','Closing Balance':'closing_balance',
             'Total Debit Amount':'total_debits','Total Credit Amount':'total_credits'}
    async def generate(packet,contract,record):
        calls.append(packet)
        assert packet['phase']=='summary' and not packet['layouts']
        documents={}
        for key,pairs in packet['documents'].items():
            pair=pairs[0]
            documents[key]=({'title_roles':{f'v{i}':'bank_name' for i in range(len(pair['value_ids']))}}
                if pair.get('kind')=='title' else {'field':mapping[pair['label'].strip(' :')],'scope':'document','value_pieces':None})
        record['attempts'].append({'status':'response_received','http_status':200,'usage':{'prompt_tokens':100,'completion_tokens':20}})
        return contract.model_validate({'layouts':{},'documents':documents}).model_dump()
    monkeypatch.setattr(layout_guidance,'generate_structure',generate)
    return calls


class MemoryStore:
    def __init__(self):self.recipes=[];self.calls={}
    async def find(self,evidence):
        for saved in self.recipes:
            try:bind_config_recipe(evidence,saved['recipe']);return saved
            except ValueError:pass
        return None
    async def save(self,recipe):
        saved={'id':recipe_id(recipe),'recipe':recipe,'status':'candidate'}
        self.recipes.append(saved);return saved
    @asynccontextmanager
    async def learning(self,evidence):yield
    async def call(self,sha,stage,generate,record):
        key=(sha,stage)
        if key in self.calls:record['cached']=True;return self.calls[key]
        result=await generate();self.calls[key]=result;return result


def test_profiles_ignore_values_page_count_but_reject_new_geometry(tmp_path):
    first=statement(tmp_path/'one.pdf')
    evidence=inspect_document(first)
    recipe=make_config_recipe(evidence,default_config())
    serialized=json.dumps(recipe)
    for forbidden in ['00112233','10000','Payment','source_sha256','page_count','p1w']:
        assert forbidden not in serialized
    second=statement(tmp_path/'ten.pdf',10,account='88776655',opening=50000)
    fresh=inspect_document(second)
    config=bind_config_recipe(fresh,recipe)
    result=extract_local_statement(second,library_config=config)
    assert _valid_local_candidate(result),result['reasons']
    assert len(result['transactions'])==30 and result['page_count']==10
    assert result['transactions'][-1]['balance']==Decimal('49700')
    changed=inspect_document(statement(tmp_path/'changed.pdf',shifted=True))
    with pytest.raises(ValueError,match='unrecognized_config_layout'):bind_config_recipe(changed,recipe)
    foreign=deepcopy(fresh);foreign['format_profiles'][-1]['fonts']=['DifferentFont']
    with pytest.raises(ValueError,match='unrecognized_config_layout'):bind_config_recipe(foreign,recipe)


@pytest.mark.asyncio
async def test_first_saved_then_new_document_only_calls_summary(tmp_path,monkeypatch,summary_provider):
    store=MemoryStore();monkeypatch.setattr(config_extraction,'RecipeStore',lambda *a,**k:store)
    learn=AsyncMock(side_effect=AssertionError('Defaults work: do not pay to rediscover them'))
    monkeypatch.setattr(config_extraction,'generate_config',learn)
    first=await config_extraction.extract(statement(tmp_path/'one.pdf'),10,pool=object())
    assert first['recipe_extraction']['cache_state']=='saved'
    assert len(store.recipes)==1 and _valid_local_candidate(first)
    assert first['recipe_extraction']['blockers']==['recipe_verification_required']
    store.recipes[0]['status']='verified'
    second=await config_extraction.extract(statement(tmp_path/'three.pdf',3,opening=50000,account='99992222'),10,pool=object())
    assert second['recipe_extraction']['cache_state']=='hit'
    assert second['recipe_extraction']['blockers']==[]
    assert len(second['transactions'])==9 and second['meta']['account_number']=='99992222'
    assert len(summary_provider)==2 and len(store.recipes)==1
    learn.assert_not_awaited()


@pytest.mark.asyncio
async def test_nondefault_config_learns_and_then_is_reused(tmp_path,monkeypatch,summary_provider):
    store=MemoryStore();monkeypatch.setattr(config_extraction,'RecipeStore',lambda *a,**k:store)
    config=default_config()
    config['table_settings']['intersection_tolerance']=8.0
    first=statement(tmp_path/'one.pdf',grid_gap=6)
    assert not extract_local_statement(first,library_config=default_config())['accepted']
    assert _valid_local_candidate(extract_local_statement(first,library_config=config))
    learn=AsyncMock(return_value=config);monkeypatch.setattr(config_extraction,'generate_config',learn)
    result=await config_extraction.extract(first,10,pool=object())
    assert result['recipe_extraction']['cache_state']=='saved'
    assert learn.await_count==1 and store.recipes[0]['recipe']['config']==config
    second=await config_extraction.extract(statement(tmp_path/'two.pdf',2,grid_gap=6,opening=20000),10,pool=object())
    assert second['recipe_extraction']['cache_state']=='hit'
    assert _valid_local_candidate(second) and learn.await_count==1 and len(summary_provider)==2


@pytest.mark.asyncio
async def test_failed_configuration_never_saved(tmp_path,monkeypatch,summary_provider):
    store=MemoryStore();monkeypatch.setattr(config_extraction,'RecipeStore',lambda *a,**k:store)
    # Two distinct (never-before-tried) failing proposals: both attempts run, neither is saved.
    # Repeating an already-tried config is deduplicated (see test_config_learn_dedupes_already_tried_configs).
    strict=default_config();strict['table_settings'].update(vertical_strategy='lines_strict',horizontal_strategy='lines_strict')
    looser=default_config();looser['table_settings'].update(vertical_strategy='lines_strict',horizontal_strategy='lines_strict',snap_tolerance=5.0)
    learn=AsyncMock(side_effect=[strict,looser]);monkeypatch.setattr(config_extraction,'generate_config',learn)
    candidate=await config_extraction.extract(statement(tmp_path/'bad.pdf',ruled=False),10,pool=object())
    assert not _valid_local_candidate(candidate) and not store.recipes and learn.await_count==2


@pytest.mark.asyncio
async def test_saved_config_survives_restart_is_tenant_scoped_and_audited(billing_db,tmp_path,monkeypatch,summary_provider):
    path=statement(tmp_path/'one.pdf')
    first=await config_extraction.extract(path,10,pool=billing_db.pool,job_id='job-config-1')
    info=first['recipe_extraction'];assert info['cache_state']=='saved'
    saved=await RecipeStore(billing_db.pool,10,engine=CONFIG_ENGINE).find(inspect_document(path))
    assert saved['id']==info['recipe_id']
    assert await RecipeStore(billing_db.pool,20,engine=CONFIG_ENGINE).find(inspect_document(path)) is None
    second=await config_extraction.extract(statement(tmp_path/'new.pdf',2,opening=20000),10,pool=billing_db.pool)
    assert second['recipe_extraction']['cache_state']=='hit' and len(second['transactions'])==6
    async with billing_db.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM statement_recipe_events WHERE action='config_saved'")==1
        assert await conn.fetchval("SELECT count(*) FROM statement_recipes WHERE engine='pdfplumber-1'")==1


@pytest.mark.asyncio
async def test_upload_uses_config_route_and_preserves_fallback_usage(monkeypatch):
    from settings import get_settings
    cfg=get_settings().model_copy(update={'BANK_EXTRACTION_STRATEGY':'config_first','BANK_FULL_AI_ENABLED':True})
    monkeypatch.setattr(bank_extraction,'get_settings',lambda:cfg)
    monkeypatch.setattr(bank_extraction,'accounting_pool',AsyncMock(return_value=object()))
    info={'tokens':{'prompt':5,'output':2,'thinking':0},'blockers':['config_workflow_failed']}
    monkeypatch.setattr(config_extraction,'extract',AsyncMock(return_value={'accepted':False,'reasons':['no_transactions'],'recipe_extraction':info}))
    fallback=AsyncMock(return_value={'genai_usage':{'prompt':100,'output':20,'thinking':0},'validation_report':{}})
    monkeypatch.setattr(bank_extraction,'_extract_from_ai',fallback)
    result=await bank_extraction._extract_pdf('unused','',10,'test')
    fallback.assert_awaited_once()
    assert result['genai_usage']['prompt']==105 and result['validation_report']['extraction']['config_attempt']==info


@pytest.mark.asyncio
async def test_provider_receives_actual_schema_and_images(tmp_path,monkeypatch):
    from settings import get_settings
    cfg=get_settings().model_copy(update={'BANK_AI_PROVIDER':'openrouter','OPENROUTER_MODEL':'google/gemma-4-31b-it'})
    monkeypatch.setattr(config_extraction,'get_settings',lambda:cfg)
    request=AsyncMock(return_value={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(default_config())}}]})
    monkeypatch.setattr(config_extraction.openrouter,'request_json',request)
    evidence=inspect_document(statement(tmp_path/'one.pdf'))
    assert await config_extraction.generate_config(MemoryStore(),evidence,[],'learn',[])==default_config()
    body=request.await_args.args[0]
    assert body['response_format']['json_schema']['schema']==config_extraction.openrouter.strict_schema(LibraryConfig)
    assert any(p['type']=='image_url' for p in body['messages'][1]['content'])
    assert body['reasoning']=={'enabled':False} and body['max_tokens']==1024


@pytest.mark.asyncio
async def test_summary_failure_keeps_rows_but_cannot_save_or_accept_for_posting(tmp_path,monkeypatch):
    store=MemoryStore();monkeypatch.setattr(config_extraction,'RecipeStore',lambda *a,**k:store)
    monkeypatch.setattr(layout_guidance,'generate_structure',AsyncMock(side_effect=ValueError('summary_request_failed')))
    learn=AsyncMock();monkeypatch.setattr(config_extraction,'generate_config',learn)
    result=await config_extraction.extract(statement(tmp_path/'one.pdf'),10,pool=object())
    assert len(result['transactions'])==3 and not store.recipes
    assert result['recipe_extraction']['blockers']==['summary_request_failed']
    learn.assert_not_awaited()


@pytest.mark.asyncio
async def test_cached_config_cannot_hide_bad_balances_or_overwrite_saved_rules(tmp_path,monkeypatch,summary_provider):
    store=MemoryStore();monkeypatch.setattr(config_extraction,'RecipeStore',lambda *a,**k:store)
    original=await config_extraction.extract(statement(tmp_path/'one.pdf'),10,pool=object())
    saved=deepcopy(store.recipes)
    path=statement(tmp_path/'wrong.pdf')
    with fitz.open(path) as doc:
        for rectangle in doc[0].search_for('9970.00'):
            if rectangle.y0 < 250:doc[0].add_redact_annot(rectangle)
        doc[0].apply_redactions()
        doc[0].insert_text((488,220),'1234.00',fontsize=8)
        doc.saveIncr()
    learn=AsyncMock(return_value=default_config());monkeypatch.setattr(config_extraction,'generate_config',learn)
    failed=await config_extraction.extract(path,10,pool=object())
    assert not _valid_local_candidate(failed) and 'running_balance_mismatch' in failed['reasons']
    assert failed['recipe_extraction']['recipe_id']==original['recipe_extraction']['recipe_id']
    assert store.recipes==saved and learn.await_count==0


def test_headerless_continuation_is_a_checked_distinct_profile(tmp_path):
    from tests.test_local_statement import statement_pdf
    evidence=inspect_document(statement_pdf(tmp_path,second_page=True))
    recipe=make_config_recipe(evidence,default_config())
    assert len(recipe['profiles'])==2 and any(not p['headers'] for p in recipe['profiles'])
    result=extract_local_statement(tmp_path/'synthetic.pdf',library_config=bind_config_recipe(evidence,recipe))
    assert _valid_local_candidate(result) and len(result['transactions'])==2
    assert result['transactions'][1]['description']=='Invoice settlement\nSecond narration line'
    assert result['transactions'][1]['source_rects'][0]['page']==2
    changed=deepcopy(evidence)
    changed['format_profiles'][1]['date_columns']=[50]
    with pytest.raises(ValueError,match='unrecognized_config_layout'):bind_config_recipe(changed,recipe)


@pytest.mark.asyncio
async def test_ambiguous_stored_configs_are_not_silently_selected(billing_db,tmp_path):
    evidence=inspect_document(statement(tmp_path/'one.pdf'))
    store=RecipeStore(billing_db.pool,10,engine=CONFIG_ENGINE)
    first=await store.save(make_config_recipe(evidence,default_config()))
    changed=default_config();changed['table_settings']['snap_tolerance']=4
    second=await store.save(make_config_recipe(evidence,changed))
    assert first['id']!=second['id'] and await store.find(evidence) is None
    await store.change_status(second['id'],'disabled','test-reviewer',[])
    assert (await store.find(evidence))['id']==first['id']


@pytest.mark.asyncio
@pytest.mark.parametrize('verified',[False,True])
async def test_upload_cache_hit_preserves_verification_and_posting_guards(tmp_path,monkeypatch,summary_provider,verified):
    from accounting import bank_review
    from settings import get_settings
    path=statement(tmp_path/'first.pdf')
    store=MemoryStore();monkeypatch.setattr(config_extraction,'RecipeStore',lambda *a,**k:store)
    await config_extraction.extract(path,10,pool=object())
    if verified:store.recipes[0]['status']='verified'
    cfg=get_settings().model_copy(update={'BANK_EXTRACTION_STRATEGY':'config_first'})
    monkeypatch.setattr(bank_extraction,'get_settings',lambda:cfg)
    monkeypatch.setattr(bank_extraction,'accounting_pool',AsyncMock(return_value=object()))
    monkeypatch.setattr(bank_extraction,'apply_saved_ledger_mappings',AsyncMock())
    fallback=AsyncMock(side_effect=AssertionError('A valid cache hit cannot call transaction AI'))
    monkeypatch.setattr(bank_extraction,'_extract_from_ai',fallback)
    result=await bank_extraction._extract_pdf(statement(tmp_path/'fresh.pdf',2,opening=50000),'',10,'test')
    report=result['validation_report']
    assert result['_extraction_route']=='config_first' and report['extraction']['recipe']['cache_state']=='hit'
    assert report['status']=='PASSED OK'
    assert report['checks']['summary_totals']['ok'] is True
    assert report['checks']['recipe_evidence']['ok'] is verified
    if not verified:
        checked=bank_review.revalidate_transactions(result['transactions'],report['extracted_summary'],result['transactions'],{**report, 'status':'FAILED'})
        assert checked['report']['status']=='PASSED OK'
        with pytest.raises(bank_review.ValidationConflict):
            bank_review.require_current_validation({'validation_status':'PASSED OK','validation_report_json':checked['report']})
    fallback.assert_not_awaited()


def test_two_group_evidence_band_is_not_a_transaction_schema(tmp_path):
    from accounting.statement_config import profiles
    evidence=inspect_document(statement(tmp_path/'one.pdf'))
    band=deepcopy(evidence['headers'][0])
    band.pop('grid',None)
    band['header_ids']=band['header_ids'][:2]
    band['signature']='two-group-evidence-band'
    evidence['headers'].append(band)
    evidence['format_profiles']=profiles(evidence)
    recipe=make_config_recipe(evidence,default_config())
    assert recipe['layouts'][band['signature']]['centers']==[0.0,1.0]
    assert bind_config_recipe(evidence,recipe)==default_config()


@pytest.mark.asyncio
async def test_summary_uncertainty_does_not_skip_config_learning_or_save_unverified_recipe(tmp_path, monkeypatch):
    store = MemoryStore()
    monkeypatch.setattr(config_extraction, 'RecipeStore', lambda *a, **k: store)
    monkeypatch.setattr(layout_guidance, 'generate_structure', AsyncMock(side_effect=ValueError('model_uncertain')))
    config = default_config()
    config['table_settings']['intersection_tolerance'] = 8.0
    learn = AsyncMock(return_value=config)
    monkeypatch.setattr(config_extraction, 'generate_config', learn)
    result = await config_extraction.extract(statement(tmp_path / 'gap.pdf', grid_gap=6), 10, pool=object())
    learn.assert_awaited_once()
    assert _valid_local_candidate(result)
    assert len(result['transactions']) == 3
    assert result['recipe_extraction']['blockers'] == ['model_uncertain']
    assert not store.recipes and result['recipe_extraction']['recipe_id'] is None


@pytest.mark.asyncio
async def test_blank_last_narration_survives_config_reuse_import_and_review(billing_db, tmp_path, monkeypatch, summary_provider):
    from accounting import bank_review
    from settings import get_settings
    pool, db = billing_db.pool, billing_db.database
    cfg = get_settings().model_copy(update={'BANK_EXTRACTION_STRATEGY': 'config_first', 'BANK_FULL_AI_ENABLED': False})
    monkeypatch.setattr(bank_extraction, 'get_settings', lambda: cfg)
    monkeypatch.setattr(bank_extraction, 'accounting_pool', AsyncMock(return_value=pool))
    monkeypatch.setattr(bank_extraction, 'apply_saved_ledger_mappings', AsyncMock())
    fallback = AsyncMock(side_effect=AssertionError('Blank optional fields must not trigger full AI'))
    monkeypatch.setattr(bank_extraction, '_extract_from_ai', fallback)
    learn = AsyncMock(side_effect=AssertionError('Blank optional fields must not require learning'))
    monkeypatch.setattr(config_extraction, 'generate_config', learn)
    await bank_review.initialize(pool)
    for pages, cache_state in [(1, 'saved'), (2, 'hit')]:
        path = statement(tmp_path / f'blank-{pages}.pdf', pages, blank_last=True)
        result = await bank_extraction._extract_pdf(str(path), '', 10, 'blank-test')
        rows, report = result['transactions'], result['validation_report']
        assert len(rows) == pages*3 and report['status'] == 'PASSED OK'
        assert report['extraction']['recipe']['cache_state'] == cache_state
        assert rows[-1]['Description'] == '' and rows[-1]['Reference_Number'] == ''
        assert rows[-1]['source_blank_fields'] == ['description']
        assert rows[-1]['Amount'] == Decimal('10')
        assert rows[-1]['Balance'] == Decimal(10000-pages*30)
        assert rows[-1]['pdf_page'] == pages and rows[-1]['Math_Mismatch_Flag'] == 0
        created = await db.create_statement(10, 'Example Bank', '00112233', '2026-04-01', '2026-04-30',
            str(path), result['extracted'], rows, validation_report=report)
        stored = await db.get_statement_by_id_for_firm(created['id'], 7)
        original = json.loads(stored['raw_json'])['statement'][-1]
        assert original['Description'] == '' and original['source_blank_fields'] == ['description']
        listed = (await bank_review.listing(pool, 7, created['id']))['items']
        assert len(listed) == pages*3 and listed[-1]['narration'] == ''
        assert listed[-1]['math_mismatch_flag'] == 0
    assert len(summary_provider) == 2
    fallback.assert_not_awaited()
    learn.assert_not_awaited()
