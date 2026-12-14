"""Printed signed totals must never be presented as identical to entry totals."""
from copy import deepcopy
from decimal import Decimal
import json
from unittest.mock import AsyncMock

import pytest

from accounting.bank_review import printed_statement_summary, revalidate_transactions


@pytest.fixture
def reversal_statement():
    original = [
        {'Date': '27/07/2026', 'Amount': '200.00', 'Balance': '800.00',
         'Type': 'Withdrawal', 'pdf_page': 53},
        {'Date': '28/07/2026', 'Amount': '94.93', 'Balance': '894.93',
         'Type': 'Deposit', 'pdf_page': 54,
         'source_reversal': {'column': 'debit', 'text': '-94.93', 'amount': '-94.93'}},
    ]
    printed = {'opening_balance': '1000.00', 'closing_balance': '894.93',
               'total_debits': '105.07', 'total_credits': '0.00', 'transaction_count': 2}
    legacy = {'status': 'PASSED OK',
              'extracted_summary': {**printed, 'total_debits': '200.00', 'total_credits': '94.93'},
              'extraction': {'method': 'local', 'summary_evidence': {
                  'normalization': 'signed_column_reversals', 'printed_summary': printed}}}
    current = [{key: value for key, value in row.items() if key != 'source_reversal'} for row in original]
    return current, original, printed, legacy


def test_repeated_review_checks_keep_printed_and_normalized_totals_separate(reversal_statement):
    current, original, printed, report = reversal_statement
    before = deepcopy(original)
    for _ in range(3):
        assert printed_statement_summary(report) == printed
        result = revalidate_transactions(current, printed_statement_summary(report), original, report)
        report = result['report']
        assert report['status'] == 'RECONCILED'
        assert report['extracted_summary'] == printed
        assert report['normalized_summary']['total_debits'] == '200.00'
        assert report['normalized_summary']['total_credits'] == '94.93'
        assert report['checks']['source_reversals']['ok'] is True
        assert report['extraction']['summary_evidence']['printed_summary'] == printed
        assert not any(row['Math_Mismatch_Flag'] for row in result['transactions'])
    assert original == before


def test_wrong_printed_total_cannot_pass_as_a_reversal_adjustment(reversal_statement):
    current, original, printed, previous = reversal_statement
    edited = {**printed, 'total_debits': '105.08'}
    report = revalidate_transactions(current, edited, original, previous)['report']
    assert report['status'] == 'FAILED'
    assert report['checks']['total_debits']['ok'] is False
    assert report['extracted_summary']['total_debits'] == '105.08'
    assert report['normalized_summary']['total_debits'] == '200.01'
    assert printed_statement_summary(report) == edited


def test_matching_opening_and_closing_errors_still_fail_against_printed_row_balances(reversal_statement):
    current, original, printed, previous = reversal_statement
    edited = {**printed, 'opening_balance': '1000.01', 'closing_balance': '894.94'}
    result = revalidate_transactions(current, edited, original, previous)
    assert result['report']['status'] == 'FAILED'
    assert result['report']['unresolved_mismatch_count'] == 1
    assert result['transactions'][0]['Math_Mismatch_Flag'] == 1


@pytest.mark.parametrize('mutation', ['amount', 'direction', 'balance', 'date', 'page', 'missing', 'duplicate', 'order'])
def test_edited_financial_sequence_cannot_reuse_reversal_proof(reversal_statement, mutation):
    current, original, printed, previous = reversal_statement
    patches = {'amount': {'Amount': '94.94'}, 'direction': {'Type': 'Withdrawal'},
               'balance': {'Balance': '894.94'}, 'date': {'Date': '29/07/2026'}, 'page': {'pdf_page': 55}}
    if mutation in patches:
        current[1].update(patches[mutation])
    elif mutation == 'missing':
        current.pop()
    elif mutation == 'duplicate':
        current.append(dict(current[1]))
    else:
        current.reverse()
    result = revalidate_transactions(current, printed, original, previous)
    assert result['report']['status'] == 'FAILED'
    assert result['report']['checks']['source_reversals']['ok'] is False
    from AI.statement_math_validator import validate_and_autocorrect
    math_only = validate_and_autocorrect(current, printed)
    assert [row['Math_Mismatch_Flag'] for row in result['transactions']] == [
        row['Math_Mismatch_Flag'] for row in math_only['transactions']]
    assert 'normalized_summary' not in result['report']


def test_ledger_narration_and_date_format_edits_keep_financial_evidence(reversal_statement):
    current, original, printed, previous = reversal_statement
    current[1].update(Date='2026-07-28', Description='Clarified narration', Suggested_VoucherType='Journal')
    result = revalidate_transactions(current, printed, original, previous)
    assert result['report']['status'] == 'RECONCILED'


@pytest.mark.parametrize('original', [None, [], [None], [{'Amount': 'NaN'}]])
def test_missing_or_invalid_source_evidence_does_not_pass(reversal_statement, original):
    current, _, printed, previous = reversal_statement
    assert revalidate_transactions(current, printed, original, previous)['report']['status'] == 'FAILED'


def test_normal_statements_keep_unqualified_validation():
    result = revalidate_transactions(
        [{'Date': '2026-04-01', 'Amount': '10.00', 'Balance': '90.00', 'Type': 'Withdrawal'}],
        {'opening_balance': '100.00', 'closing_balance': '90.00', 'total_debits': '10.00'}, [], {},
    )
    assert result['report']['status'] == 'PASSED OK'
    assert 'normalized_summary' not in result['report']


def test_legacy_recheck_that_lost_source_summary_cannot_claim_a_match(reversal_statement):
    current, original, _, previous = reversal_statement
    previous.pop('extraction')
    result = revalidate_transactions(current, previous['extracted_summary'], original, previous)
    assert result['report']['status'] == 'FAILED'
    assert result['report']['checks']['source_reversals']['ok'] is False


@pytest.mark.asyncio
async def test_review_endpoint_preserves_reversal_proof_and_signed_summary(monkeypatch, reversal_statement):
    import main
    current, original, printed, previous = reversal_statement
    stmt = {'raw_json': json.dumps({'statement': original}), 'validation_report_json': json.dumps(previous)}
    rows = [
        {'id': index + 1, 'revision': 1, 'tx_date': row['Date'], 'amount': row['Amount'],
         'balance': row['Balance'], 'direction': row['Type'], 'pdf_page': row['pdf_page'],
         'tx_type': 'Payment' if row['Type'] == 'Withdrawal' else 'Receipt',
         'math_corrected': 0, 'original_amount': None}
        for index, row in enumerate(current)
    ]
    monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'user_id': 11, 'firm_id': 7}))
    ownership = AsyncMock(return_value=stmt)
    monkeypatch.setattr(main.database, 'get_statement_by_id_for_firm', ownership)
    monkeypatch.setattr(main.database, 'get_transactions', AsyncMock(return_value=rows))
    save = AsyncMock(return_value={'revisions': {1: 2, 2: 2}, 'review_revision':2})
    monkeypatch.setattr(main.database, 'apply_statement_revalidation', save)
    response = await main.revalidate_statement(9, main.StatementRevalidateRequest())
    payload = json.loads(response.body)
    ownership.assert_awaited_once_with(9, 7)
    assert payload['validation']['status'] == 'RECONCILED'
    assert payload['validation']['extracted_summary'] == printed
    assert save.call_args.kwargs['raw_json']['statement'] == original
    assert save.call_args.kwargs['validation_report']['extraction'] == previous['extraction']
    assert [(row['amount'], row['direction'], row['revision']) for row in payload['tx_updates']] == [
        ('200.00', 'Withdrawal', 2), ('94.93', 'Deposit', 2)]
    # A statement consisting only of signed reversals can print negative column totals.
    assert main.StatementRevalidateRequest(total_debits='-94.93').total_debits == Decimal('-94.93')


@pytest.mark.asyncio
async def test_saved_legacy_report_recheck_updates_printed_totals_without_changing_entries(
    billing_db, monkeypatch, reversal_statement,
):
    import main
    from accounting import bank_review

    _, original, printed, previous = reversal_statement
    db = billing_db.database
    await bank_review.initialize(billing_db.pool)
    statement = await db.create_statement(
        10, 'Synthetic Bank', 'synthetic-account', '2026-07-27', '2026-07-28',
        'reversal-review-test.pdf', {'statement': original}, original, validation_report=previous,
    )
    statement_id = statement['id']
    before = await db.get_transactions(statement_id)
    await bank_review.mutate(billing_db.pool, 7, 11, {before[0]['id']: before[0]['revision']}, {'ledger': 'Supplier'})
    monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'user_id': 11, 'firm_id': 7}))
    response = await main.revalidate_statement(statement_id, main.StatementRevalidateRequest())
    assert json.loads(response.body)['validation']['status'] == 'RECONCILED'
    stored = await db.get_statement_by_id_for_firm(statement_id, 7)
    assert stored['validation_status'] == 'RECONCILED'
    assert Decimal(stored['extracted_total_debits']) == Decimal(printed['total_debits'])
    assert Decimal(stored['computed_total_debits']) == Decimal('200.00')
    assert json.loads(stored['raw_json'])['statement'] == original
    after = await db.get_transactions(statement_id)
    assert [(row['amount'], row['balance'], row['direction']) for row in after] == [
        (row['amount'], row['balance'], row['direction']) for row in before]
    assert after[0]['ledger'] == 'Supplier'


def test_one_swapped_row_does_not_mark_all_rows_in_a_reversal_statement():
    original = []
    balance = Decimal('10000')
    for index in range(767):
        direction = 'Deposit' if index == 473 else 'Withdrawal'
        balance += 1 if direction == 'Deposit' else -1
        row = {'Date': '05/09/2026', 'Amount': '1.00', 'Balance': str(balance), 'Type': direction, 'pdf_page': 1}
        if index == 473:
            row['source_reversal'] = {'column': 'debit', 'text': '-1.00', 'amount': '-1.00'}
        original.append(row)
    printed = {'opening_balance': '10000', 'closing_balance': str(balance), 'total_debits': '765', 'total_credits': '0'}
    previous = {'extraction': {'method': 'local', 'summary_evidence': {
        'normalization': 'signed_column_reversals', 'printed_summary': printed}}}
    current = deepcopy(original)
    current[701]['Type'] = 'Deposit'
    result = revalidate_transactions(current, printed, original, previous)
    assert result['report']['status'] == 'FAILED'
    assert result['report']['checks']['source_reversals']['ok'] is False
    assert [i+1 for i, row in enumerate(result['transactions']) if row['Math_Mismatch_Flag']] == [702]
    assert [issue['index']+1 for issue in result['report']['unresolved_rows']] == [702]
    current[701]['Type'] = 'Withdrawal'
    restored = revalidate_transactions(current, printed, original, result['report'])
    assert restored['report']['status'] == 'RECONCILED'
    assert restored['report']['checks']['source_reversals']['ok'] is True
    assert not any(row['Math_Mismatch_Flag'] for row in restored['transactions'])
