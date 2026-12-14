"""Whole-document AI stays off without a key, and over the page or cost cap."""
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import pytest

from accounting import bank_extraction, config_extraction, document_ai, processing_errors
from accounting.imports import ImportProblem
from settings import get_settings


def test_document_ai_defaults_allow_the_fallback_only_when_a_key_exists():
    assert get_settings().BANK_DOCUMENT_AI_ENABLED is True
    assert get_settings().BANK_DOCUMENT_AI_MAX_PAGES == 8
    assert document_ai.enabled() is False


@pytest.mark.asyncio
async def test_failed_config_does_not_call_a_provider_without_a_key(monkeypatch):
    monkeypatch.setattr(bank_extraction, 'accounting_pool', AsyncMock(return_value=object()))
    monkeypatch.setattr(config_extraction, 'extract', AsyncMock(return_value={
        'accepted': False, 'reasons': ['no_transactions'],
        'recipe_extraction': {'tokens': {'prompt': 1, 'output': 1, 'thinking': 0}, 'blockers': []},
    }))
    provider = Mock(side_effect=AssertionError('No provider call without an API key'))
    monkeypatch.setattr(document_ai.openrouter, 'request_json', provider)
    with pytest.raises(processing_errors.FullAIExtractionDisabled) as error:
        await bank_extraction._extract_pdf('unused.pdf', '', 10, 'test')
    provider.assert_not_called()
    assert processing_errors.describe_failure(error.value)['error_code'] == 'full_ai_extraction_disabled'


@pytest.mark.asyncio
async def test_long_statement_is_chunked_and_local_ocr_is_not_skipped_for_length(monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-test-key')
    monkeypatch.setenv('OPENROUTER_MODEL', 'google/gemma-4-31b-it')
    monkeypatch.setattr(document_ai, 'page_count', lambda path: 11)
    monkeypatch.setattr(document_ai, '_split_pages', lambda path: ([b'p'] * 11, ['t'] * 11))
    calls = []

    async def complete(pages, markdowns, numbers, *, summary, cap, spent):
        calls.append((summary, list(numbers)))
        usage = {'prompt': 1, 'output': 1, 'thinking': 0}
        if summary:
            return {}, usage, spent
        return {'transactions': [{
            'page_number': numbers[0], 'date': '01/04/2026', 'description': 'Rent',
            'amount': Decimal('1.00'), 'direction': 'Withdrawal', 'voucher_type': 'Payment',
            'balance': Decimal('1.00')}]}, usage, spent

    monkeypatch.setattr(document_ai, '_complete', complete)
    monkeypatch.setattr('accounting.bank_extraction.apply_saved_ledger_mappings', AsyncMock())
    result = await document_ai.try_extract('unused.pdf', 'Synthetic Bank', 10)
    assert [pages for summary, pages in calls if not summary] == [list(range(1, 9)), [9, 10, 11]]
    assert result['validation_report']['extraction']['page_count'] == 11


def test_cost_cap_rejects_a_response_without_saving_it():
    with pytest.raises(ImportProblem, match='cost limit'):
        document_ai._charge({'prompt': 1, 'output': 1, 'thinking': 0}, 1.0, Decimal('0'), Decimal('0.25'))
    with pytest.raises(ImportProblem, match='did not report'):
        document_ai._charge({'prompt': None, 'output': 1, 'thinking': 0}, None, Decimal('0'), Decimal('0.25'))


@pytest.mark.asyncio
async def test_within_cap_fallback_uses_one_document_call_and_the_exact_validator(monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-test-key')
    monkeypatch.setenv('OPENROUTER_MODEL', 'google/gemma-4-31b-it')
    monkeypatch.setattr(document_ai, 'page_count', lambda path: 1)
    monkeypatch.setattr(document_ai, '_split_pages', lambda path: ([b'%PDF-1.4'], ['01/04/2026 rent 10.00']))
    calls = []

    async def complete(pages, markdowns, numbers, *, summary, cap, spent):
        calls.append(summary)
        if summary:
            return ({'opening_balance': Decimal('100.00'), 'closing_balance': Decimal('90.00'),
                     'total_debits': Decimal('10.00'), 'total_credits': Decimal('0.00')},
                    {'prompt': 2, 'output': 2, 'thinking': 0}, spent + Decimal('0.01'))
        return ({'transactions': [{
            'page_number': 1, 'date': '01/04/2026', 'description': 'Rent',
            'amount': Decimal('10.00'), 'direction': 'Withdrawal', 'voucher_type': 'Payment',
            'balance': Decimal('90.00')}]},
            {'prompt': 3, 'output': 3, 'thinking': 0}, spent + Decimal('0.02'))

    monkeypatch.setattr(document_ai, '_complete', complete)
    monkeypatch.setattr('accounting.bank_extraction.apply_saved_ledger_mappings', AsyncMock())
    result = await document_ai.try_extract('unused.pdf', 'Synthetic Bank', 10)
    assert calls == [False, True]
    assert result['_extraction_route'] == 'document_ai'
    assert result['validation_report']['validator_version'] == 2
    assert result['validation_report']['status'] == 'PASSED OK'
    assert result['transactions'][0]['Description'] == 'Rent'
    assert 'account_number' not in result['validation_report']['extraction']
