"""Recovery selects complete, independently checked candidates, never merged rows."""
import asyncio
from copy import deepcopy
from decimal import Decimal
import json
from unittest.mock import AsyncMock

import pytest

from accounting import local_recovery as recovery


def candidate():
    return {'accepted': True, 'reasons': [], 'page_count': 1, 'ocr_page_count': 0,
            'pages': [{'page': 1, 'method': 'text', 'rows': 1, 'issues': []}],
            'meta': {'account_number': '00123', 'bank_name': 'Example Bank'},
            'summary': {'opening_balance': Decimal('100'), 'closing_balance': Decimal('90'),
                        'total_debits': Decimal('10'), 'total_credits': Decimal('0')},
            'transactions': [{'date': '01/04/2026', 'description': 'Merchant / 123',
                              'reference_number': 'REF-001', 'amount': Decimal('10'),
                              'direction': 'Withdrawal', 'balance': Decimal('90'), 'page_number': 1,
                              'source_rects': [{'page': 1, 'x': .1, 'y': .2, 'w': .8, 'h': .1}]}]}


FAILURE = {'accepted': False, 'reasons': ['unresolved_table_content']}


@pytest.mark.asyncio
async def test_existing_success_skips_recovery_and_records_skips(monkeypatch):
    attempt = AsyncMock(return_value=candidate())
    monkeypatch.setattr(recovery, '_run_attempt', attempt)
    result = await recovery.extract_local_candidates('source.pdf')
    assert result['accepted'] and result['selected_strategy'] == 'existing'
    attempt.assert_awaited_once()
    assert [a['status'] for a in result['attempts']] == ['accepted', 'skipped', 'skipped', 'skipped']


def unreconciled():
    value = candidate()
    value.update(accepted=False, strategy='existing', reasons=['printed_summary_mismatch', 'running_balance_mismatch'])
    value['transactions'][0]['balance'] = Decimal('80')
    value['summary']['closing_balance'] = Decimal('80')
    return value


@pytest.mark.asyncio
async def test_complete_arithmetic_conflict_reaches_review_without_more_extraction(monkeypatch):
    from accounting.statement_guidance import eligible
    attempt = AsyncMock(return_value=unreconciled())
    monkeypatch.setattr(recovery, '_run_attempt', attempt)
    result = await recovery.extract_local_candidates('source.pdf')
    assert result['review_required'] and not result['accepted']
    assert not eligible(result)
    assert result['reasons'] == unreconciled()['reasons']
    assert [a['status'] for a in result['attempts']] == ['rejected', 'skipped', 'skipped', 'skipped']
    attempt.assert_awaited_once()


@pytest.mark.parametrize('defect', ['missing_row', 'unknown_column', 'ocr', 'unsupported', 'source_rect',
                                   'wrong_reasons', 'untrusted_strategy', 'missing_balance', 'metadata'])
def test_review_cannot_hide_geometry_scope_or_evidence_defects(defect):
    value = unreconciled()
    if defect == 'missing_row':
        value['pages'][0]['rows'] = 2
    elif defect == 'unknown_column':
        value['reasons'].append('unassigned_financial_value')
    elif defect == 'ocr':
        value['ocr_page_count'] = 1
        value['pages'][0]['method'] = 'ocr'
    elif defect == 'unsupported':
        value['unsupported'] = True
    elif defect == 'source_rect':
        value['transactions'][0]['source_rects'] = []
    elif defect == 'wrong_reasons':
        value['reasons'] = ['printed_summary_mismatch']
    elif defect == 'untrusted_strategy':
        value['strategy'] = 'ai'
    elif defect == 'missing_balance':
        value['transactions'][0]['balance'] = None
    else:
        value['reasons'].append('conflicting_statement_metadata')
    assert not recovery._valid_local_candidate(value, for_review=True)


@pytest.mark.asyncio
async def test_recovery_compares_all_valid_candidates_and_preserves_duplicates(monkeypatch):
    first = candidate()
    second = deepcopy(first)
    second['transactions'][0]['description'] = ' Merchant  /   123\n'
    monkeypatch.setattr(recovery, '_run_attempt', AsyncMock(side_effect=[FAILURE, first, FAILURE, second]))
    result = await recovery.extract_local_candidates('source.pdf')
    assert result['accepted'] and result['selected_strategy'] == 'text-tables'
    assert len(result['attempts']) == 4
    duplicate = deepcopy(first)
    duplicate['transactions'] *= 2
    assert recovery.candidate_identity(first) != recovery.candidate_identity(duplicate)


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [('description', 'Merchant 123'), ('reference_number', 'REF-002'),
                                      ('date', '02/04/2026'), ('amount', Decimal('11'))])
async def test_disagreement_never_selects_or_combines_candidates(monkeypatch, field, value):
    first, second = candidate(), candidate()
    second['transactions'][0][field] = value
    monkeypatch.setattr(recovery, '_run_attempt', AsyncMock(side_effect=[FAILURE, first, FAILURE, second]))
    result = await recovery.extract_local_candidates('source.pdf')
    assert not result['accepted']
    assert result['reasons'] == ['conflicting_local_candidates']
    assert not result.get('transactions')


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [
    {'accepted': False, 'unsupported': True, 'reasons': ['unsupported_multiple_accounts']},
    {'accepted': False, 'reasons': ['needs_ocr']},
])
async def test_terminal_source_routes_do_not_waste_recovery_attempts(monkeypatch, failure):
    attempt = AsyncMock(return_value=deepcopy(failure))
    monkeypatch.setattr(recovery, '_run_attempt', attempt)
    result = await recovery.extract_local_candidates('source.pdf')
    assert not result['accepted']
    attempt.assert_awaited_once()


@pytest.mark.asyncio
async def test_aggregate_budget_and_rendering_time_are_separate(monkeypatch):
    async def attempt(*args, **kwargs):
        await asyncio.sleep(.02)
        return dict(FAILURE)
    async def render(*args):
        await asyncio.sleep(.05)
    monkeypatch.setattr(recovery, '_run_attempt', attempt)
    result = await recovery.extract_local_candidates('source.pdf', timeout=.035, on_attempt=render)
    assert len([a for a in result['attempts'] if a['status'] != 'skipped']) == 2
    assert result['attempts'][-1]['reasons'] == ['local_budget_exhausted']


def test_worker_contract_rechecks_money_even_when_worker_claims_acceptance():
    valid = candidate()
    assert recovery.decode_candidate(json.dumps(valid, default=str))['accepted']
    valid['transactions'][0]['amount'] = Decimal('11')
    with pytest.raises(ValueError, match='Invalid accepted'):
        recovery.decode_candidate(json.dumps(valid, default=str))


@pytest.mark.asyncio
async def test_worker_does_not_inherit_provider_or_database_credentials(monkeypatch):
    class Worker:
        returncode = 0
        async def communicate(self):
            return json.dumps(candidate(), default=str).encode(), b''
        async def wait(self):
            return 0
    launch = AsyncMock(return_value=Worker())
    monkeypatch.setattr(recovery.asyncio, 'create_subprocess_exec', launch)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'should-not-be-inherited')
    monkeypatch.setenv('DATABASE_URL', 'should-not-be-inherited')
    result = await recovery._run_attempt('source.pdf', 'pymupdf', 1)
    assert result['accepted']
    environment = launch.call_args.kwargs['env']
    assert 'OPENROUTER_API_KEY' not in environment and 'DATABASE_URL' not in environment
    assert environment['PYTHON_DOTENV_DISABLED'] == '1'
