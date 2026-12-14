"""Financial status, posting permission and terminal usage are independent."""
from copy import deepcopy
import logging
from unittest.mock import AsyncMock

import pytest

from AI.statement_math_validator import validate_and_autocorrect
from accounting import bank_extraction, bank_review, layout_guidance


ROWS = [{'Amount': '10', 'Type': 'Withdrawal', 'Balance': '90'}]
SUMMARY = {'opening_balance': '100', 'closing_balance': '90', 'total_debits': '10', 'total_credits': '0'}
EXTRACTION = {'recipe': {'engine': 'pdfplumber-1', 'blockers': ['recipe_verification_required'],
    'summary_fields': {key: {'status': 'found'} for key in ('closing_balance', 'total_debits', 'total_credits')}}}


def test_matching_summary_passes_financial_validation_but_preserves_source_review():
    report = validate_and_autocorrect(ROWS, SUMMARY)['report']
    bank_review.apply_extraction_checks(report, deepcopy(EXTRACTION))
    assert report['status'] == 'PASSED OK'
    assert report['checks']['summary_totals']['ok'] is True
    with pytest.raises(bank_review.ValidationConflict):
        bank_review.require_current_validation({'validation_status': report['status'], 'validation_report_json': report})


@pytest.mark.parametrize('field', ['closing_balance', 'total_debits', 'total_credits'])
def test_one_missing_printed_total_does_not_demote_a_reconciled_statement(field):
    extraction = deepcopy(EXTRACTION)
    extraction['recipe']['summary_fields'][field]['status'] = 'not_found'
    report = validate_and_autocorrect(ROWS, {key: value for key, value in SUMMARY.items() if key != field})['report']
    bank_review.apply_extraction_checks(report, extraction)
    assert report['status'] == 'PASSED OK'
    assert report['checks']['summary_totals']['ok'] is True


@pytest.mark.parametrize('summary', [{**SUMMARY, 'total_debits': '10.01'}, {**SUMMARY, 'transaction_count': 2}])
def test_summary_or_count_mismatch_still_fails(summary):
    report = validate_and_autocorrect(ROWS, summary)['report']
    bank_review.apply_extraction_checks(report, deepcopy(EXTRACTION))
    assert report['status'] == 'FAILED'


def test_equal_aggregate_totals_cannot_hide_offsetting_row_errors():
    rows = [{'Amount': '5', 'Type': 'Withdrawal', 'Balance': '96'},
            {'Amount': '5', 'Type': 'Withdrawal', 'Balance': '90'}]
    report = validate_and_autocorrect(rows, SUMMARY)['report']
    bank_review.apply_extraction_checks(report, deepcopy(EXTRACTION))
    assert report['checks']['summary_totals']['ok'] is True
    assert report['status'] == 'FAILED'
    assert report['unresolved_mismatch_count'] == 2


@pytest.mark.parametrize('blocker', ['model_uncertain', 'guidance_document_budget', 'summary_request_failed'])
def test_model_warning_does_not_override_matching_native_totals(blocker):
    extraction = deepcopy(EXTRACTION)
    extraction['recipe']['blockers'] = [blocker]
    extraction['recipe']['summary_fields'] = {}
    report = validate_and_autocorrect(ROWS, SUMMARY)['report']
    bank_review.apply_extraction_checks(report, extraction)
    assert report['status'] == 'PASSED OK'
    assert report['checks']['summary_totals']['ok'] is True
    with pytest.raises(bank_review.ValidationConflict):
        bank_review.require_current_validation({'validation_status': 'PASSED OK', 'validation_report_json': report})


@pytest.mark.parametrize('attempts,expected', [
    ([{'http_status': 200, 'usage': {'prompt_tokens': 123, 'completion_tokens': 40,
       'completion_tokens_details': {'reasoning_tokens': 10}, 'cost': 0.002}}],
     'prompt_tokens=123 output_tokens=30 thinking_tokens=10 cost_usd=0.002'),
    ([], 'prompt_tokens=0 output_tokens=0 thinking_tokens=0 cost_usd=0'),
    ([{'status': 'transport_error'}], 'prompt_tokens=unknown output_tokens=unknown thinking_tokens=0 cost_usd=unknown'),
])
def test_terminal_usage_retains_reasoning_cached_and_unknown_accounting(caplog, attempts, expected):
    with caplog.at_level(logging.INFO, logger='AI.openrouter'):
        layout_guidance.log_record({'provider': 'openrouter', 'model': 'test-model', 'phase': 'summary',
            'attempts': attempts, 'cached': not attempts, 'status': 'complete' if not attempts else 'failed'})
    assert expected in caplog.text
    assert 'phase=summary' in caplog.text and 'model=test-model' in caplog.text


@pytest.mark.asyncio
async def test_extraction_total_usage_is_logged_without_document_content(monkeypatch, caplog):
    monkeypatch.setattr(bank_extraction, '_diagnostic_call', AsyncMock(return_value=None))
    monkeypatch.setattr(bank_extraction, '_extract_pdf', AsyncMock(return_value={
        '_extraction_route': 'config_first', 'genai_usage': {'prompt': 100, 'output': 20, 'thinking': 0}}))
    with caplog.at_level(logging.INFO, logger='AI.openrouter'):
        await bank_extraction.extract_from_saved_pdf('/private/statement.pdf', '', 1, 'test')
    assert 'statement_extraction_usage route=config_first prompt_tokens=100 output_tokens=20 thinking_tokens=0' in caplog.text
    assert '/private/' not in caplog.text


@pytest.mark.asyncio
async def test_payment_receipt_wrong_then_right_rechecks_through_http(billing_db, monkeypatch):
    import json
    import httpx
    import main
    from fastapi import FastAPI
    from accounting.bank_api import create_router

    pool, db = billing_db.pool, billing_db.database
    await bank_review.initialize(pool)
    rows = [{'Date': '01/04/2026', 'Description': 'First', 'Amount': '1000.00', 'Type': 'Deposit', 'Balance': '5629.93'},
            {'Date': '01/04/2026', 'Description': 'Second', 'Amount': '80.00', 'Type': 'Withdrawal', 'Balance': '5549.93'},
            {'Date': '02/04/2026', 'Description': 'Third', 'Amount': '20.00', 'Type': 'Withdrawal', 'Balance': '5529.93'}]
    summary = {'opening_balance': '4629.93', 'closing_balance': '5529.93', 'total_debits': '100.00', 'total_credits': '1000.00', 'transaction_count': 3}
    previous = validate_and_autocorrect(rows, summary)['report']
    previous.update(status='FAILED', extraction={'recipe': {'engine': 'pdfplumber-1', 'blockers': ['model_uncertain'], 'summary_fields': {}}})
    created = await db.create_statement(10, 'Synthetic Bank', 'synthetic', '2026-04-01', '2026-04-02', 'review-edit.pdf', {'statement': rows}, rows, validation_report=previous)
    sid = created['id']
    caller = AsyncMock(return_value={'user_id': 11, 'firm_id': 7})
    monkeypatch.setattr(main, '_get_caller_info', caller)
    app = FastAPI()
    app.include_router(create_router(caller, lambda info: info['firm_id'], AsyncMock(), AsyncMock(return_value=pool)))
    app.add_api_route('/api/statements/{stmt_id}/revalidate', main.revalidate_statement, methods=['POST'])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        initial = await client.post(f'/api/statements/{sid}/revalidate', json={})
        assert initial.status_code == 200
        assert initial.json()['validation']['status'] == 'PASSED OK'
        for voucher, status, flags in [('Receipt', 'FAILED', [0, 1, 0]), ('Payment', 'PASSED OK', [0, 0, 0])]:
            current = (await bank_review.listing(pool, 7, sid))['items'][1]
            changed = await client.patch('/api/bank-review/entries', json={'revisions': {str(current['id']): current['revision']}, 'changes': {'tx_type': voucher, 'is_saved': 0}})
            assert changed.status_code == 200
            assert (await db.get_statement_by_id_for_firm(sid, 7))['validation_status'] == 'STALE'
            response = await client.post(f'/api/statements/{sid}/revalidate', json={})
            assert response.status_code == 200
            assert response.json()['statement_patch']['validation_status'] == status
            listed = (await client.get(f'/api/bank-review/{sid}')).json()
            assert [row['math_mismatch_flag'] for row in listed['items']] == flags
            assert [row['validation_index'] for row in listed['items']] == [0, 1, 2]
            stored = await db.get_statement_by_id_for_firm(sid, 7)
            assert stored['validation_status'] == status
            assert json.loads(stored['raw_json'])['statement'] == rows
