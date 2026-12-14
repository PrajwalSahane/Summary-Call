"""Budget and release gates must include failures, unknown usage and unverified labels."""
from decimal import Decimal
import hashlib
import json
import os
from unittest.mock import AsyncMock

import fitz
import pytest

from scripts.benchmark_layout_guidance import SpendBudget, SpendLimit, summarize, token_total, checked_records, independent, evaluate


@pytest.mark.asyncio
async def test_budget_is_reserved_before_each_attempt_and_not_refunded_without_cost():
    budget = SpendBudget('.006', 1000)
    body = {'provider': {'max_price': {'prompt': 1, 'completion': 2, 'request': 0, 'image': 0}}}
    calls = []
    async def send(_, *, before_attempt, attempts):
        for _ in range(3):
            before_attempt()
            calls.append(True)
            attempts.append({'http_status': 200})
    with pytest.raises(SpendLimit):
        await budget.request(send, body)
    assert len(calls) == 2
    assert budget.used == Decimal('.006')
    assert token_total(budget.records) is None


@pytest.mark.asyncio
async def test_measured_cost_releases_unused_reservation():
    budget = SpendBudget('.01', 1000)
    body = {'provider': {'max_price': {'prompt': 1, 'completion': 2, 'request': 0, 'image': 0}}}
    async def send(_, *, before_attempt, attempts):
        before_attempt()
        attempts.append({'usage': {'prompt_tokens': 100, 'completion_tokens': 10, 'cost': .00012}})
        return {}
    await budget.request(send, body)
    assert budget.used == budget.measured == Decimal('.00012')
    assert token_total(budget.records) == 110


@pytest.mark.asyncio
async def test_unknown_usage_reserves_full_input_and_explicit_output_limit():
    budget = SpendBudget('.003', 1000)
    body = {'max_tokens': 100, 'provider': {'max_price': {
        'prompt': 1, 'completion': 2, 'request': 0, 'image': 0}}}
    async def send(_, *, before_attempt, attempts):
        before_attempt()
        attempts.append({'status': 'transport_error'})
    await budget.request(send, body)
    await budget.request(send, body)
    assert budget.used == Decimal('.0024')
    assert budget.measured == 0
    with pytest.raises(SpendLimit):
        await budget.request(send, body)
    assert token_total(budget.records) is None


def test_missing_labels_and_synthetic_data_cannot_pass_independent_gate():
    item = {'split': 'independent', 'synthetic': True, 'previously_used': False,
            'source_url': 'https://example.test', 'family': 'example', 'gold': {'transactions': []}}
    assert independent(item) is False
    result = summarize([], False)
    assert not result['release_ready']
    assert result['baseline_tokens'] is None
    assert result['independent_valid_documents'] == 0


def test_savings_include_failed_guidance_and_full_fallback():
    results = [{'id': 'recovered', 'independent': False, 'pages': 10,
                'baseline': {'tokens': 10000}, 'guided': {'tokens': 1000, 'recovered': True, 'exact': True}},
               {'id': 'fallback', 'independent': False, 'pages': 10,
                'baseline': {'tokens': 1000}, 'guided': {'tokens': 12000, 'recovered': False}}]
    result = summarize(results, True)
    assert result['long_document_median_reduction'] == .9
    assert result['guided_tokens'] == 13000
    assert not result['gates']['aggregate_tokens']
    assert not result['release_ready']
    results[1]['guided']['tokens'] = None
    assert summarize(results, True)['guided_tokens'] is None


def test_source_hash_is_required_before_benchmark(tmp_path):
    path = tmp_path / 'input.pdf'
    path.write_bytes(b'synthetic')
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps([{'id': 'bad', 'path': str(path), 'sha256': 'wrong'}]))
    with pytest.raises(ValueError, match='PDF checksum'):
        checked_records([manifest])


def test_labels_are_required_before_benchmark(tmp_path):
    path = tmp_path / 'input.pdf'
    path.write_bytes(b'synthetic')
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps([{'id': 'unlabelled', 'path': str(path),
                                     'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}]))
    with pytest.raises(ValueError, match='checksum-bound labels'):
        checked_records([manifest])


@pytest.mark.asyncio
async def test_live_benchmark_exercises_full_fallback_without_database_or_network(tmp_path, monkeypatch):
    from AI import openrouter
    from accounting import bank_extraction

    path = tmp_path / 'synthetic.pdf'
    with fitz.open() as document:
        document.new_page().insert_text((30, 30), 'Synthetic benchmark')
        document.save(path)
    for name, value in {'BANK_AI_PROVIDER': 'openrouter', 'OPENROUTER_API_KEY': 'synthetic-test-key',
                        'OPENROUTER_MODEL': 'google/gemma-4-31b-it',
                        'BANK_EXTRACTION_STRATEGY': 'library_first', 'BANK_LAYOUT_GUIDANCE_ENABLED': 'false',
                        'BANK_FULL_AI_ENABLED': 'true',
                        'PDF_TEXT_EXTRACTION': 'library'}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(bank_extraction, '_try_local_statement', AsyncMock(return_value={'accepted': False, 'reasons': ['no_layout']}))
    monkeypatch.setattr(bank_extraction, 'extract_markdown_and_layout_via_library', lambda _: (['Synthetic'], None))
    database_call = AsyncMock(side_effect=AssertionError('Benchmark must not use a database'))
    monkeypatch.setattr(bank_extraction.database, 'get_company_display_name', database_call)
    monkeypatch.setattr(bank_extraction, 'apply_saved_ledger_mappings', database_call)
    async def send(body, *, summary=False, attempts, before_attempt, **_):
        before_attempt()
        usage = {'prompt_tokens': 100, 'completion_tokens': 10, 'cost': .00012}
        attempts.append({'usage': usage, 'http_status': 200})
        value = {'opening_balance': 1000, 'closing_balance': 900, 'total_debits': 100, 'total_credits': 0}
        if not summary:
            value = {'account_number': '0011223344', 'bank_name': 'Synthetic Bank', 'transactions': [
                {'page_number': 1, 'date': '01/04/2026', 'description': 'Synthetic payment', 'amount': 100,
                 'balance': 900, 'direction': 'Withdrawal', 'voucher_type': 'Payment'}]}
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(value)}}], 'usage': usage}
    monkeypatch.setattr(openrouter, 'request_json', send)
    budget = SpendBudget('.1', 1000)
    result = (await evaluate([{'id': 'synthetic', 'path': str(path), 'sha256': 'test', 'family': 'test'}],
                             live=True, budget=budget))[0]
    assert result['baseline']['accepted'] and result['guided']['accepted'], json.dumps(result)
    assert result['baseline']['tokens'] == result['guided']['tokens'] == 220
    assert len(budget.records) == 4
    database_call.assert_not_called()
    assert bank_extraction.database.get_company_display_name is database_call
    assert bank_extraction.apply_saved_ledger_mappings is database_call
    assert openrouter.request_json is send
    assert os.environ['BANK_LAYOUT_GUIDANCE_ENABLED'] == 'false'


def test_explicit_routing_cases_do_not_invent_transaction_labels(tmp_path):
    pdf = tmp_path / 'unsupported.pdf'
    pdf.write_bytes(b'fixture')
    manifest = tmp_path / 'routing.json'
    manifest.write_text(json.dumps([{'id': 'routing', 'path': str(pdf), 'purpose': 'routing',
                                     'sha256': hashlib.sha256(pdf.read_bytes()).hexdigest()}]))
    item = checked_records([manifest])[0]
    assert item['gold'] is None
    assert not independent(item)


def test_stage_scores_do_not_claim_full_label_coverage_or_fallback_savings():
    from scripts.benchmark_layout_guidance import stage_summary
    results = [{'id': 'valid', 'expected_route': 'local', 'guided': {
                    'labelled_exact': True, 'exact': False, 'accepted': True, 'route': 'local',
                    'tokens': 100, 'elapsed_seconds': 2, 'guidance': {'status': 'accepted'},
                    'calls': [{'attempts': 1}]}},
               {'id': 'damaged', 'expected_route': 'ai', 'guided': {
                    'accepted': False, 'route': 'review', 'tokens': 150, 'elapsed_seconds': 3,
                    'calls': [{'attempts': 1}]}},
               {'id': 'unsupported', 'expected_route': 'reject', 'guided': {
                    'accepted': False, 'route': 'reject', 'tokens': 0, 'calls': []}}]
    value = stage_summary(results)
    assert value['labelled_exact_rate'] == 1
    assert value['fully_labelled_exact_documents'] == 0
    assert value['guidance_requests'] == 2 and value['guidance_tokens'] == 250
    assert value['correct_negative_routes'] == 2
    assert not value['full_document_fallback_executed'] and not value['release_ready']


@pytest.mark.asyncio
async def test_guidance_stage_never_executes_full_ai_and_retains_native_baseline(tmp_path, monkeypatch):
    from accounting import bank_extraction, layout_guidance, local_recovery
    path = tmp_path / 'synthetic.pdf'
    with fitz.open() as doc:
        doc.new_page().insert_text((30, 30), 'Synthetic benchmark')
        doc.save(path)
    native = {'accepted': False, 'reasons': ['missing_account_number']}
    assist = AsyncMock(return_value={'accepted': False, 'reasons': ['model_uncertain']})
    monkeypatch.setattr(local_recovery, 'extract_local_candidates', AsyncMock(return_value=native))
    monkeypatch.setattr(layout_guidance, 'assist_candidate', assist)
    fallback = AsyncMock(side_effect=AssertionError('Only record the fallback decision'))
    monkeypatch.setattr(bank_extraction, '_extract_from_ai', fallback)
    result = (await evaluate([{'id': 'synthetic', 'path': str(path), 'sha256': 'fixture'}],
                             live=True, guidance_only=True, budget=SpendBudget('.01', 1000)))[0]
    assert assist.await_args.args[1] is native
    assert result['baseline']['accepted'] is False and result['baseline']['tokens'] == 0
    assert result['guided']['route'] == 'ai'
    fallback.assert_not_called()
