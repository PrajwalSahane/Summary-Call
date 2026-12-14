"""The temporary freeze stops whole-document requests before any provider work."""
from unittest.mock import AsyncMock, Mock

import pytest

from accounting import bank_extraction, config_extraction, processing_errors
from settings import _defaults, get_settings
from test_digital_routing import _accepted_candidate


def test_full_ai_is_frozen_by_default():
    assert _defaults()['BANK_FULL_AI_ENABLED'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('strategy', ['config_first', 'library_first', 'ai_only'])
async def test_failed_local_or_ai_only_route_never_dispatches_full_ai(monkeypatch, strategy):
    monkeypatch.setenv('BANK_FULL_AI_ENABLED', 'false')
    monkeypatch.setenv('BANK_EXTRACTION_STRATEGY', strategy)
    candidate = {'accepted': False, 'reasons': ['missing_or_invalid_narration'],
                 'recipe_extraction': {'tokens': {'prompt': 1, 'output': 1, 'thinking': 0}, 'blockers': []}}
    monkeypatch.setattr(bank_extraction, '_try_local_statement', AsyncMock(return_value=candidate))
    monkeypatch.setattr(config_extraction, 'extract', AsyncMock(return_value=candidate))
    monkeypatch.setattr(bank_extraction, 'accounting_pool', AsyncMock(return_value=object()))
    fallback = AsyncMock(side_effect=AssertionError('Full AI must stay frozen'))
    monkeypatch.setattr(bank_extraction, '_extract_from_ai', fallback)
    with pytest.raises(processing_errors.FullAIExtractionDisabled) as error:
        await bank_extraction._extract_pdf('unused.pdf', '', 10, 'test')
    fallback.assert_not_awaited()
    assert processing_errors.describe_failure(error.value)['error_code'] == 'full_ai_extraction_disabled'
    assert processing_errors.public_failure(processing_errors.describe_failure(error.value))['error'].startswith('Local extraction needs review')


@pytest.mark.asyncio
async def test_direct_full_ai_entry_is_also_frozen_before_pdf_or_provider_access(monkeypatch):
    monkeypatch.setenv('BANK_FULL_AI_ENABLED', 'false')
    read_pdf = Mock(side_effect=AssertionError('Full AI must not read PDF or contact OCR'))
    monkeypatch.setattr(bank_extraction, 'resolve_extraction_mode_for_pdf', read_pdf)
    provider = Mock(side_effect=AssertionError('Full AI must not configure a provider'))
    monkeypatch.setattr(bank_extraction.openrouter, 'validate_configuration', provider)
    with pytest.raises(processing_errors.FullAIExtractionDisabled):
        await bank_extraction._extract_from_ai('unused.pdf', '', 10, 'test')
    read_pdf.assert_not_called()
    provider.assert_not_called()


@pytest.mark.asyncio
async def test_accepted_config_and_its_summary_still_return_during_freeze(monkeypatch):
    monkeypatch.setenv('BANK_FULL_AI_ENABLED', 'false')
    monkeypatch.setenv('BANK_EXTRACTION_STRATEGY', 'config_first')
    candidate = _accepted_candidate('Synthetic Bank')
    candidate['recipe_extraction'] = {'engine': 'pdfplumber-1', 'tokens': {'prompt': 10, 'output': 5, 'thinking': 0}, 'blockers': []}
    configured = AsyncMock(return_value=candidate)
    monkeypatch.setattr(config_extraction, 'extract', configured)
    monkeypatch.setattr(bank_extraction, 'accounting_pool', AsyncMock(return_value=object()))
    monkeypatch.setattr(bank_extraction, 'apply_saved_ledger_mappings', AsyncMock())
    monkeypatch.setattr(bank_extraction,'source_digest',lambda path:'e'*64)
    result = await bank_extraction._extract_pdf('unused.pdf', '', 10, 'test')
    configured.assert_awaited_once()
    assert result['genai_usage'] == candidate['recipe_extraction']['tokens']
    assert len(result['transactions']) == 1
    assert not get_settings().BANK_FULL_AI_ENABLED
