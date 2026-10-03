"""Reuse must preserve source rows, pagination, summaries and provider budgets."""
from contextlib import asynccontextmanager
from copy import deepcopy
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fitz
import pytest

from accounting import recipe_extraction, layout_guidance, bank_extraction, bank_review
from accounting.local_contract import _valid_local_candidate
from accounting.local_statement import extract_local_statement
from accounting.statement_guidance import bind_compact, compact_packet
from accounting.statement_hints import read_evidence, currency_word, summary_context
from accounting.statement_recipes import bind_recipe, make_recipe, recipe_id, RecipeStore

COLUMNS = ['Booked on', 'Transaction explanation', 'Transaction ID', 'Cheque No.',
           'Funds withdrawn', 'Funds received', 'Running position']
ROLES = ['date', 'description', 'transaction_id', 'cheque_number', 'debit', 'credit', 'balance']
FIELDS = {'Account Number': 'account_number', 'Opening Balance': 'opening_balance',
          'Closing Balance': 'closing_balance', 'Total Debit Amount': 'total_debits',
          'Total Credit Amount': 'total_credits', 'Transaction Count': 'transaction_count',
          'Account Holder': 'account_holder', 'Currency': 'currency'}


def statement(path, pages=1, *, opening=Decimal('100000'), failed=False, summary_middle=False):
    gold = []
    with fitz.open() as doc:
        for number in range(pages):
            page = doc.new_page(width=820, height=650)
            for y, text in [(25, 'Example Bank'), (45, 'Account Number: 001122334455'),
                            (63, 'Account Holder: EXAMPLE PRIVATE LTD'), (81, 'Currency: INR')]:
                page.insert_text((20, y), text, fontsize=9)
            edges = [20, 105, 310, 405, 485, 585, 685, 790]
            for x in edges:
                page.draw_line((x, 100), (x, 268))
            for y in [100, 124, 172, 220, 268]:
                page.draw_line((20, y), (790, y))
            for x, label in zip(edges, COLUMNS):
                page.insert_text((x + 3, 115), label, fontsize=7)
            for index in range(3):
                serial = len(gold) + 1
                is_failed = failed and number == 0 and index == 1
                date = f'{serial % 28 + 1:02}/04/2026'
                description = 'Withdrawal failed insufficient funds' if is_failed else f'Supplier invoice {serial}'
                amount = None if is_failed else Decimal('10')
                balance = opening - sum((row['amount'] or 0 for row in gold), Decimal(0)) - (amount or 0)
                values = [date, description, f'TXN-{serial:04}', f'CHQ-{serial:04}',
                          '' if is_failed else '10.00', '', f'{balance:.2f}']
                for x, value in zip(edges, values):
                    page.insert_text((x + 3, 155 + index * 48), value, fontsize=7)
                gold.append({'date': date, 'description': description, 'amount': amount, 'balance': balance,
                             'transaction_id': values[2], 'cheque_number': values[3], 'page': number + 1})
        target = doc[pages // 2] if summary_middle else doc[-1]
        total = sum((row['amount'] or 0 for row in gold), Decimal(0))
        for index, text in enumerate([f'Opening Balance: {opening:.2f}', f'Closing Balance: {opening-total:.2f}',
                                     f'Total Debit Amount: {total:.2f}', 'Total Credit Amount: 0.00',
                                     f'Transaction Count: {len(gold)}']):
            target.insert_text((20, 330 + index * 20), text, fontsize=9)
        doc.save(path)
    return gold


def classification(packet):
    result = {'layouts': {}, 'documents': {}}
    for key, value in packet['layouts'].items():
        result['layouts'][key] = {'columns': {cell['id']: dict(zip(COLUMNS, ROLES))[cell['heading']] for cell in value['cells']},
                                 'groups': None, 'convention': 'split', 'date_order': 'day_first', 'number_format': 'decimal_dot'}
    for key, pairs in packet['documents'].items():
        pair = pairs[0]
        if pair.get('kind') == 'title':
            result['documents'][key] = {'title_roles': {f'v{i}': 'bank_name' for i in range(len(pair['value_ids']))}}
        else:
            result['documents'][key] = {'field': FIELDS[pair['label'].strip(' :')], 'scope': 'document', 'value_pieces': None}
    return result


def hints(path):
    evidence = read_evidence(path)
    packet, contract = compact_packet(evidence)
    return evidence, bind_compact(evidence, packet, contract.model_validate(classification(packet)).model_dump())


def test_reuse_preserves_values_and_ignores_page_count(tmp_path):
    first = tmp_path / 'first.pdf'
    statement(first)
    evidence, bound = hints(first)
    recipe = make_recipe(evidence, bound)
    raw = json.dumps(recipe)
    assert all(value not in raw for value in ('001122334455', 'PRIVATE', '100000', 'source_sha256', 'page_count', 'p1w'))
    for count in (2, 10):
        other = tmp_path / f'{count}.pdf'
        gold = statement(other, count, opening=Decimal('200000'), summary_middle=True)
        fresh, summary = hints(other)
        rebound = {**summary, **bind_recipe(fresh, recipe), 'summaries': summary['summaries']}
        result = extract_local_statement(other, strategy='pymupdf', hints=rebound)
        assert _valid_local_candidate(result), result['reasons']
        assert len(result['transactions']) == len(gold)
        for row, expected in zip(result['transactions'], gold, strict=True):
            assert (row['date'], row['description'], row['amount'], row['balance']) == (
                expected['date'], expected['description'], expected['amount'], expected['balance'])
            assert row['references']['transaction_id'] == expected['transaction_id']
            assert row['references']['cheque_number'] == expected['cheque_number']
            assert row['page_number'] == expected['page'] and row['source_rects']
        assert recipe_id(make_recipe(fresh, rebound)) == recipe_id(recipe)


def test_changed_geometry_and_engine_reject(tmp_path):
    path = tmp_path / 'original.pdf'
    statement(path)
    evidence, bound = hints(path)
    recipe = make_recipe(evidence, bound)
    bad = deepcopy(recipe)
    next(iter(bad['geometry'].values()))['centers'][2] += .1
    with pytest.raises(ValueError, match='changed_recipe_geometry'):
        bind_recipe(evidence, bad)
    bad['engine'] = 'future'
    with pytest.raises(ValueError):
        bind_recipe(evidence, bad)


def test_failed_activity_is_not_a_fabricated_transaction(tmp_path):
    path = tmp_path / 'failed.pdf'
    gold = statement(path, failed=True)
    _, bound = hints(path)
    result = extract_local_statement(path, strategy='pymupdf', hints=bound)
    assert _valid_local_candidate(result), result['reasons']
    assert len(result['transactions']) == 2 and len(result['source_activities']) == 1
    activity = result['source_activities'][0]
    assert activity['amount'] is None and activity['direction'] is None
    assert activity['raw_amounts'] == {'debit': '', 'credit': ''}
    assert activity['description'] == gold[1]['description'] and activity['source_rects']
    activity['raw_amounts']['debit'] = '12.00'
    assert not _valid_local_candidate(result)


class MemoryStore:
    def __init__(self):
        self.recipes, self.calls = [], {}

    async def find(self, evidence):
        for saved in self.recipes:
            try:
                bind_recipe(evidence, saved['recipe'])
                return saved
            except ValueError:
                pass
        return None

    async def save(self, recipe):
        saved = {'id': recipe_id(recipe), 'recipe': recipe, 'status': 'candidate'}
        self.recipes.append(saved)
        return saved

    @asynccontextmanager
    async def learning(self, evidence):
        yield

    async def call(self, sha, stage, generate, record):
        key = sha, stage
        if key in self.calls:
            record['cached'] = True
            return self.calls[key]
        response = await generate()
        self.calls[key] = response
        return response


@pytest.fixture
def provider(monkeypatch):
    calls = []
    async def generate(packet, contract, record):
        calls.append(deepcopy(packet))
        record['attempts'].append({'status': 'response_received', 'http_status': 200,
                                  'usage': {'prompt_tokens': 100, 'completion_tokens': 20}})
        return contract.model_validate(classification(packet)).model_dump()
    monkeypatch.setattr(layout_guidance, 'generate_structure', generate)
    return calls


@pytest.mark.asyncio
async def test_first_document_learns_then_different_length_only_calls_summary(tmp_path, monkeypatch, provider):
    store = MemoryStore()
    monkeypatch.setattr(recipe_extraction, 'RecipeStore', lambda pool, company: store)
    first, second = tmp_path / 'first.pdf', tmp_path / 'second.pdf'
    statement(first)
    gold = statement(second, 3, opening=Decimal('200000'), summary_middle=True)
    result = await recipe_extraction.extract(first, 10, pool=object())
    assert result['recipe_extraction']['blockers'] == ['recipe_verification_required']
    assert [p['phase'] for p in provider] == ['summary', 'recipe']
    store.recipes[0]['status'] = 'verified'
    result = await recipe_extraction.extract(second, 10, pool=object())
    assert not result['recipe_extraction']['blockers']
    assert [p['phase'] for p in provider] == ['summary', 'recipe', 'summary']
    assert result['summary']['closing_balance'] == gold[-1]['balance']
    assert result['meta']['account_holder'] == 'EXAMPLE PRIVATE LTD'
    assert len(result['transactions']) == 9
    assert provider[-1]['layouts'] == {} and len(provider[-1]['documents']) < 15
    before = len(provider)
    replay = await recipe_extraction.extract(second, 10, pool=object())
    assert len(provider) == before and replay['recipe_extraction']['tokens'] == {'prompt': 0, 'output': 0, 'thinking': 0}


@pytest.mark.asyncio
async def test_upload_never_calls_full_ai_and_revalidation_keeps_recipe_block(tmp_path, monkeypatch, provider):
    from settings import get_settings
    config = get_settings().model_copy(update={'BANK_EXTRACTION_STRATEGY': 'recipe_first'})
    monkeypatch.setattr(bank_extraction, 'get_settings', lambda: config)
    monkeypatch.setattr(bank_extraction, 'accounting_pool', AsyncMock(return_value=object()))
    monkeypatch.setattr(bank_extraction, 'apply_saved_ledger_mappings', AsyncMock())
    fallback = AsyncMock(side_effect=AssertionError('No transaction LLM fallback'))
    monkeypatch.setattr(bank_extraction, '_extract_from_ai', fallback)
    store = MemoryStore()
    monkeypatch.setattr(recipe_extraction, 'RecipeStore', lambda pool, company: store)
    path = tmp_path / 'new.pdf'
    statement(path)
    result = await bank_extraction._extract_pdf(path, '', 10, 'new')
    report = result['validation_report']
    assert report['status'] == 'FAILED' and result['_extraction_route'] == 'recipe_first'
    checked = bank_review.revalidate_transactions(result['transactions'], report['extracted_summary'], result['transactions'], report)
    assert checked['report']['status'] == 'FAILED'
    with pytest.raises(bank_review.ValidationConflict):
        bank_review.require_current_validation({'validation_status': 'FAILED', 'validation_report_json': checked['report']})
    fallback.assert_not_awaited()


@pytest.mark.asyncio
async def test_promotion_requires_review_before_touching_database():
    pool = SimpleNamespace(acquire=lambda: pytest.fail('Invalid promotion must not touch the DB'))
    with pytest.raises(ValueError, match='three source-reviewed'):
        await RecipeStore(pool, 10).change_status('id', 'verified', 'reviewer', [])


def test_ltd_is_not_a_currency_candidate():
    assert not currency_word('LTD') and currency_word('INR') and currency_word('USD')


@pytest.mark.asyncio
async def test_registry_scope_promotion_disable_and_durable_calls(billing_db, tmp_path):
    path = tmp_path / 'registry.pdf'
    statement(path)
    evidence, bound = hints(path)
    own, other = RecipeStore(billing_db.pool, 10), RecipeStore(billing_db.pool, 20)
    saved = await own.save(make_recipe(evidence, bound))
    assert (await own.find(evidence))['id'] == saved['id']
    assert await other.find(evidence) is None
    async with own.learning(evidence):
        with pytest.raises(ValueError, match='format_learning_in_progress'):
            async with RecipeStore(billing_db.pool, 10).learning(evidence):
                pytest.fail('Two uploads acquired the same learning lock')
        generate = AsyncMock(return_value={'fields': 'source-bound'})
        await own.call(evidence['source_sha256'], 'summary', generate, {'attempts': []})
    cached = {}
    assert await own.call(evidence['source_sha256'], 'summary', generate, cached) == {'fields': 'source-bound'}
    assert cached['cached'] and generate.await_count == 1
    await other.call(evidence['source_sha256'], 'summary', generate, {})
    assert generate.await_count == 2
    failed_record = {'attempts': []}
    async def timeout():
        failed_record['attempts'].append({'status': 'transport_error'})
        raise TimeoutError()
    failed = AsyncMock(side_effect=timeout)
    with pytest.raises(TimeoutError):
        await own.call(evidence['source_sha256'], 'uncertain', failed, failed_record)
    with pytest.raises(ValueError, match='previous_provider_attempt_unresolved'):
        await own.call(evidence['source_sha256'], 'uncertain', failed, {})
    assert failed.await_count == 1
    fresh = RecipeStore(billing_db.pool, 10, run_id='explicit-new-job')
    await fresh.call(evidence['source_sha256'], 'uncertain', generate, {})
    assert generate.await_count == 3
    reviews = [{'source_hash': f'{i:064x}', 'pages': i, 'source_checked': True, 'notes': 'Manually compared all source fields'}
               for i in (1, 2, 3)]
    await own.change_status(saved['id'], 'verified', 'Synthetic reviewer', reviews)
    assert (await other.find(evidence))['status'] == 'verified'
    assert (await own.save(saved['recipe']))['status'] == 'verified'
    await own.change_status(saved['id'], 'disabled', 'Synthetic reviewer', [])
    assert await own.find(evidence) is None and await other.find(evidence) is None
    with pytest.raises(ValueError, match='recipe_disabled'):
        await own.save(saved['recipe'])
    async with billing_db.pool.acquire() as conn:
        assert await conn.fetchval('SELECT count(*) FROM statement_recipe_events WHERE company_id=10') == 2


@pytest.mark.asyncio
async def test_summary_failure_keeps_known_rows_and_blocks_posting(tmp_path, monkeypatch, provider):
    store = MemoryStore()
    monkeypatch.setattr(recipe_extraction, 'RecipeStore', lambda pool, company: store)
    path = tmp_path / 'known.pdf'
    statement(path)
    evidence, bound = hints(path)
    await store.save(make_recipe(evidence, bound))
    store.recipes[0]['status'] = 'verified'
    monkeypatch.setattr(layout_guidance, 'generate_structure', AsyncMock(side_effect=TimeoutError()))
    result = await recipe_extraction.extract(path, 10, pool=object())
    assert len(result['transactions']) == 3
    assert result['recipe_extraction']['blockers'] == ['summary_request_failed']
    assert len(result['recipe_extraction']['stages']) == 1


def test_activity_balance_and_revalidation_keep_source_checks(tmp_path):
    from AI.statement_math_validator import validate_and_autocorrect
    path = tmp_path / 'activity.pdf'
    statement(path, failed=True)
    _, bound = hints(path)
    candidate = extract_local_statement(path, strategy='pymupdf', hints=bound)
    txns = [bank_extraction._adapt_transaction(row) for row in candidate['transactions']]
    result = validate_and_autocorrect(txns, candidate['summary'], source_activities=candidate['source_activities'])
    assert result['report']['status'] == 'PASSED OK'
    assert result['report']['checks']['transaction_count']['actual'] == 3
    result['report']['extraction'] = {'method': 'local', 'source_activities': candidate['source_activities']}
    checked = bank_review.revalidate_transactions(txns, candidate['summary'], txns, result['report'])
    assert checked['report']['status'] == 'PASSED OK'
    changed = deepcopy(txns)
    changed[0]['Amount'] = Decimal('11')
    checked = bank_review.revalidate_transactions(changed, candidate['summary'], txns, result['report'])
    assert checked['report']['status'] == 'FAILED'
    assert checked['report']['checks']['source_activities']['ok'] is False


def test_repeated_page_totals_do_not_expand_summary_request(tmp_path):
    from settings import get_settings
    sizes, fields = [], []
    for pages in (1, 10):
        source = tmp_path / f'original-{pages}.pdf'
        output = tmp_path / f'page-totals-{pages}.pdf'
        statement(source, pages)
        with fitz.open(source) as doc:
            for index, page in enumerate(doc):
                page.insert_text((20, 510), f'Page Total Debit: {(index + 1) * 30}.00', fontsize=9)
                page.insert_text((20, 535), f'Balance carried forward: {100000 - (index + 1) * 30}.00', fontsize=9)
            doc.save(output)
        evidence = summary_context(read_evidence(output))
        packet, contract = compact_packet(evidence, include_layouts=False)
        packet['phase'] = 'summary'
        _, size = layout_guidance.request_body(packet, contract, get_settings())
        sizes.append(size)
        fields.append(len(packet['documents']))
        assert not any('Page Total' in p['label'] or 'carried forward' in p['label']
                       for pairs in packet['documents'].values() for p in pairs)
        bound = bind_compact(evidence, packet, contract.model_validate(classification(packet)).model_dump())
        assert {item['field'] for item in bound['summaries']} >= {'opening_balance', 'closing_balance', 'total_debits'}
    assert fields[0] == fields[1] and abs(sizes[1] - sizes[0]) < 100


def test_summary_values_below_labels_preserve_dr_cr(tmp_path):
    original, output = tmp_path / 'original.pdf', tmp_path / 'below.pdf'
    statement(original)
    with fitz.open(original) as doc:
        page = doc[0]
        page.add_redact_annot(fitz.Rect(0, 305, 820, 450))
        page.apply_redactions()
        for x, label, value in [(20, 'Opening Balance', '100000.00 CR'),
                                 (260, 'Closing Balance', '99970.00 DR'),
                                 (510, 'Total Debit Amount', '30.00')]:
            page.insert_text((x, 330), label, fontsize=9)
            page.insert_text((x, 350), value, fontsize=9)
        doc.save(output)
    evidence = summary_context(read_evidence(output))
    packet, contract = compact_packet(evidence, include_layouts=False)
    bound = bind_compact(evidence, packet, contract.model_validate(classification(packet)).model_dump())
    values = {item['field']: item['value'] for item in bound['summaries']}
    assert Decimal(str(values['opening_balance'])) == Decimal('100000')
    assert Decimal(str(values['closing_balance'])) == Decimal('-99970')
    assert Decimal(str(values['total_debits'])) == Decimal('30')


@pytest.mark.asyncio
async def test_unreviewed_single_page_does_not_satisfy_promotion_gate():
    pool = SimpleNamespace(acquire=lambda: pytest.fail('Invalid promotion must not touch the DB'))
    reviews = [{'source_hash': f'{i:064x}', 'pages': i + 1, 'source_checked': True, 'notes': 'Compared'}
               for i in (1, 2, 3)]
    reviews.append({'source_hash': '4' * 64, 'pages': 1, 'source_checked': False, 'notes': ''})
    with pytest.raises(ValueError, match='three source-reviewed'):
        await RecipeStore(pool, 10).change_status('id', 'verified', 'reviewer', reviews)
