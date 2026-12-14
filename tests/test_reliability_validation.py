from decimal import Decimal

import pytest

from AI.statement_math_validator import validate_and_autocorrect


def validate(*, amount='10.00', balance='1010.00', **summary):
    rows = [{'Date': '2026-09-01', 'Type': 'Deposit', 'Amount': amount, 'Balance': balance}]
    return validate_and_autocorrect(rows, {'opening_balance': '1000.00', 'closing_balance': balance, **summary})


def test_printed_count_detects_net_zero_omissions():
    result = validate(transaction_count=3)
    assert result['report']['status'] == 'FAILED'
    assert result['report']['checks']['transaction_count'] == {'ok': False, 'expected': 3, 'actual': 1}


@pytest.mark.parametrize('delta', ['0.01', '0.40'])
def test_summary_must_match_exactly(delta):
    result = validate(total_credits=str(Decimal('10') + Decimal(delta)))
    assert result['report']['status'] == 'FAILED'


def test_validator_never_changes_money_or_direction_to_fit_balance():
    result = validate(balance='1100.00', total_credits='100.00')
    assert str(result['transactions'][0]['Amount']) == '10.00'
    assert result['transactions'][0]['Type'] == 'Deposit'
    assert result['report']['status'] == 'FAILED'


def test_unknown_count_stays_unknown_and_exact_success_is_versioned():
    report = validate()['report']
    assert report['extracted_summary']['transaction_count'] is None
    assert report['checks']['transaction_count']['ok'] is None
    assert report['validator_version'] == 2
