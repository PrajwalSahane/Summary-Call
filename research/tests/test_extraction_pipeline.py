"""Synthetic page bytes and mocked models only; no provider credentials."""
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from accounting import bank_extraction as extraction
from accounting.imports import ImportProblem


@pytest.fixture
def pipeline(monkeypatch):
    monkeypatch.setenv('BANK_EXTRACTION_STRATEGY', 'ai_only')
    monkeypatch.setenv('BANK_FULL_AI_ENABLED', 'true')
    monkeypatch.setenv('BANK_AI_PROVIDER', 'gemini')
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-never-use')
    monkeypatch.setenv('OPENROUTER_MODEL', 'synthetic-model')
    monkeypatch.setattr(extraction, 'resolve_extraction_mode_for_pdf', lambda _: 'library')
    monkeypatch.setattr(extraction, 'extract_markdown_and_layout_via_library', lambda _: (['one', 'two', 'three'], None))
    monkeypatch.setattr(extraction, '_split_pdf_into_page_bytes', lambda _: [b'one', b'two', b'three'])
    monkeypatch.setattr(extraction, '_GEMINI_BATCH_SIZE', 2)
    monkeypatch.setattr(extraction, '_GEMINI_STRIDE', 1)
    monkeypatch.setattr(extraction.database, 'get_company_display_name', AsyncMock(return_value='Synthetic'))
    monkeypatch.setattr(extraction.database, 'list_entity_ledger_mappings', AsyncMock(return_value=[]))
    monkeypatch.setattr(extraction, 'gemini_summary_extract', AsyncMock(return_value=({}, {})))
    monkeypatch.setattr(extraction.openrouter, 'generate_summary', AsyncMock(return_value=({}, {})))


async def model(**kwargs):
    return {'transactions': [dict(page_number=page, date='01/04/2026', description=f'Entry {page}',
        amount=Decimal('10.01'), direction='Withdrawal', voucher_type='Payment') for page in kwargs['page_numbers']]}, {}


@pytest.mark.parametrize('ordered', ['true', 'false'])
@pytest.mark.parametrize('provider_name', ['gemini', 'openrouter'])
async def test_overlap_owns_every_page_once_and_does_not_repeat_final_batch(pipeline, monkeypatch, ordered, provider_name):
    monkeypatch.setenv('GEMINI_ORDERED_BATCHES', ordered)
    monkeypatch.setenv('BANK_AI_PROVIDER', provider_name)
    provider = AsyncMock(side_effect=model)
    if provider_name == 'openrouter':
        monkeypatch.setattr(extraction.openrouter, 'generate_response', provider)
        monkeypatch.setattr(extraction, 'gemini_extract', AsyncMock(side_effect=AssertionError('Unexpected backup call')))
    else:
        monkeypatch.setattr(extraction, 'gemini_extract', provider)
    result = await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')
    assert [row['pdf_page'] for row in result['transactions']] == [1, 2, 3]
    assert [call.kwargs['page_numbers'] for call in provider.await_args_list] == [[1, 2], [2, 3]]
    assert all(row['Amount'] == Decimal('10.01') for row in result['transactions'])


@pytest.mark.parametrize('page', [None, 0, 100])
async def test_ambiguous_or_invalid_page_fails_whole_result(pipeline, monkeypatch, page):
    monkeypatch.setattr(extraction, 'gemini_extract', AsyncMock(return_value=({'transactions': [dict(page_number=page)]}, {})))
    with pytest.raises(ImportProblem, match='valid source page'):
        await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')


async def test_page_count_mismatch_stops_before_any_model_request(pipeline, monkeypatch):
    monkeypatch.setattr(extraction, '_split_pdf_into_page_bytes', lambda _: [b'one'])
    provider = AsyncMock()
    monkeypatch.setattr(extraction, 'gemini_extract', provider)
    with pytest.raises(ImportProblem, match='match the source'):
        await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')
    provider.assert_not_called()


async def test_batch_failure_settles_other_batches_and_summary(pipeline, monkeypatch):
    monkeypatch.setenv('GEMINI_ORDERED_BATCHES', 'false')
    monkeypatch.setenv('GEMINI_BATCH_CONCURRENCY', '3')
    started, stopped = set(), set()
    ready = asyncio.Event()

    async def wait(label):
        started.add(label)
        if len(started) == 2:
            ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.add(label)

    async def extract(**kwargs):
        if kwargs['page_numbers'][0] == 1:
            await ready.wait()
            raise RuntimeError('synthetic failure')
        return await wait('batch')

    monkeypatch.setattr(extraction, 'gemini_extract', extract)
    monkeypatch.setattr(extraction, 'gemini_summary_extract', lambda **_: wait('summary'))
    with pytest.raises(RuntimeError, match='synthetic failure'):
        await asyncio.wait_for(extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic'), 3)
    assert stopped == {'batch', 'summary'}


async def test_openrouter_configuration_fails_before_ocr(pipeline, monkeypatch):
    monkeypatch.setenv('BANK_AI_PROVIDER', 'openrouter')
    monkeypatch.delenv('OPENROUTER_API_KEY', raising=False)
    ocr = AsyncMock(side_effect=AssertionError('OCR must not start'))
    monkeypatch.setattr(extraction, 'ocr_pages', ocr)
    with pytest.raises(extraction.openrouter.OpenRouterError, match='OPENROUTER_API_KEY'):
        await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')
    ocr.assert_not_called()


async def test_openrouter_failure_does_not_automatically_send_to_gemini(pipeline, monkeypatch):
    monkeypatch.setenv('BANK_AI_PROVIDER', 'openrouter')
    backup = AsyncMock(side_effect=AssertionError('Unexpected backup request'))
    monkeypatch.setattr(extraction, 'gemini_extract', backup)
    monkeypatch.setattr(extraction.openrouter, 'generate_response', AsyncMock(side_effect=TimeoutError('uncertain')))
    with pytest.raises(TimeoutError, match='uncertain'):
        await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')
    backup.assert_not_called()


@pytest.mark.parametrize('provider', ['openrouter', 'gemini'])
async def test_five_parallel_requests_include_summary_even_for_free_models(pipeline, monkeypatch, provider):
    monkeypatch.setenv('BANK_AI_PROVIDER', provider)
    monkeypatch.setenv('GEMINI_MODEL', 'gemma-4-31b-it')
    monkeypatch.setenv('OPENROUTER_MODEL', extraction.openrouter.FREE_GEMMA_MODEL)
    monkeypatch.setenv('GEMINI_BATCH_CONCURRENCY', '5')
    monkeypatch.setenv('GEMINI_ORDERED_BATCHES', 'false')
    monkeypatch.setattr(extraction, '_GEMINI_BATCH_SIZE', 5)
    monkeypatch.setattr(extraction, '_GEMINI_STRIDE', 4)
    monkeypatch.setattr(extraction, 'extract_markdown_and_layout_via_library', lambda _: ([''] * 21, None))
    monkeypatch.setattr(extraction, '_split_pdf_into_page_bytes', lambda _: [b'page'] * 21)
    active, peak = 0, 0
    calls = []
    five_started = asyncio.Event()

    async def request(summary=False, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 5:
            five_started.set()
        calls.append('summary' if summary else kwargs['page_numbers'])
        if not summary:
            assert kwargs['prev_tail_transaction'] is None
        try:
            await asyncio.wait_for(five_started.wait(), 1)
            await asyncio.sleep(0.01)
            return ({}, {}) if summary else await model(**kwargs)
        finally:
            active -= 1

    monkeypatch.setattr(extraction.openrouter, 'generate_response', request)
    monkeypatch.setattr(extraction.openrouter, 'generate_summary', lambda **kwargs: request(summary=True, **kwargs))
    monkeypatch.setattr(extraction, 'gemini_extract', request)
    monkeypatch.setattr(extraction, 'gemini_summary_extract', lambda **kwargs: request(summary=True, **kwargs))
    result = await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')
    assert peak == 5 and active == 0
    assert calls.count('summary') == 1 and len(calls) == 6
    assert [row['pdf_page'] for row in result['transactions']] == list(range(1, 22))


async def test_parallel_summary_throttle_remains_a_visible_failure(pipeline, monkeypatch):
    monkeypatch.setenv('BANK_AI_PROVIDER', 'openrouter')
    monkeypatch.setenv('OPENROUTER_MODEL', extraction.openrouter.FREE_GEMMA_MODEL)
    monkeypatch.setenv('GEMINI_ORDERED_BATCHES', 'false')
    monkeypatch.setenv('GEMINI_BATCH_CONCURRENCY', '5')
    provider = AsyncMock(side_effect=model)
    monkeypatch.setattr(extraction.openrouter, 'generate_response', provider)
    monkeypatch.setattr(extraction.openrouter, 'generate_summary', AsyncMock(side_effect=
        extraction.openrouter.OpenRouterError('OpenRouter request rejected (HTTP 429)', status=429)))
    with pytest.raises(extraction.openrouter.OpenRouterError) as error:
        await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')
    assert error.value.status == 429
    assert provider.await_count == 2


@pytest.mark.parametrize('provider_name', ['gemini', 'openrouter'])
async def test_serial_provider_failure_never_starts_a_queued_batch(pipeline, monkeypatch, provider_name):
    monkeypatch.setenv('BANK_AI_PROVIDER', provider_name)
    monkeypatch.setenv('GEMINI_MODEL', 'gemma-4-31b-it')
    monkeypatch.setenv('OPENROUTER_MODEL', extraction.openrouter.FREE_GEMMA_MODEL)
    monkeypatch.setenv('GEMINI_ORDERED_BATCHES', 'true')
    failed = AsyncMock(side_effect=TimeoutError('synthetic timeout'))
    monkeypatch.setattr(extraction, 'gemini_extract', failed)
    monkeypatch.setattr(extraction.openrouter, 'generate_response', failed)
    with pytest.raises(TimeoutError):
        await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')
    assert failed.await_count == 1


@pytest.mark.parametrize('provider_name', ['gemini', 'openrouter'])
@pytest.mark.parametrize('page_count,expected', [
    (1, [[1]]),
    (5, [[1, 2, 3, 4, 5]]),
    (9, [[1, 2, 3, 4, 5], [5, 6, 7, 8, 9]]),
    (15, [[1, 2, 3, 4, 5], [5, 6, 7, 8, 9], [9, 10, 11, 12, 13], [13, 14, 15]]),
])
async def test_four_new_pages_plus_one_overlap_keeps_every_row_once(pipeline, monkeypatch, provider_name, page_count, expected):
    monkeypatch.setenv('BANK_AI_PROVIDER', provider_name)
    monkeypatch.setenv('GEMINI_MODEL', 'gemma-4-31b-it')
    monkeypatch.setenv('GEMINI_ORDERED_BATCHES', 'false')
    monkeypatch.setattr(extraction, '_GEMINI_BATCH_SIZE', 5)
    monkeypatch.setattr(extraction, '_GEMINI_STRIDE', 4)
    pages = [f'synthetic page {number}'.encode() for number in range(page_count)]
    monkeypatch.setattr(extraction, 'extract_markdown_and_layout_via_library', lambda _: ([''] * page_count, None))
    monkeypatch.setattr(extraction, '_split_pdf_into_page_bytes', lambda _: pages)
    provider = AsyncMock(side_effect=model)
    monkeypatch.setattr(extraction, 'gemini_extract', provider)
    monkeypatch.setattr(extraction.openrouter, 'generate_response', provider)
    result = await extraction.extract_from_saved_pdf('synthetic.pdf', '', 1, 'synthetic')
    assert [call.kwargs['page_numbers'] for call in provider.await_args_list] == expected
    assert [row['pdf_page'] for row in result['transactions']] == list(range(1, page_count + 1))
