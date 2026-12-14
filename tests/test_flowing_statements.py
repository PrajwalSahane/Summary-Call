from decimal import Decimal
import json
from pathlib import Path

import fitz
import pytest

from accounting.local_statement import extract_local_statement


def flowing_pdf(path, rows, *, header=True):
    """Draw a source-first statement whose suffix columns have no fixed x."""
    with fitz.open() as document:
        page = document.new_page(width=1100, height=max(500, 150 + len(rows) * 32))
        page.insert_text((20, 35), 'Account Number: 123456789')
        if header:
            for x, text in ((20, 'Date'), (180, 'Description'),
                            (560, 'Amount(Dr/Cr)'), (760, 'Balance')):
                page.insert_text((x, 105), text, fontsize=9)
        for row_index, values in enumerate(rows):
            x = 20
            y = 145 + row_index * 32
            for value in values:
                page.insert_text((x, y), str(value), fontsize=9)
                x += max(26, len(str(value)) * 6.2 + 12)
        document.save(path)
    return path


def test_flowing_rows_keep_variable_narration_and_number_text(tmp_path):
    path = flowing_pdf(tmp_path / 'flowing.pdf', [
        ('01/04/2026', 'Invoice', '2026', 'batch', '1,000.00', 'Dr', '99,000.00'),
        ('02/04/2026', 'Salary', '2,500.00', 'INR', 'Cr', '101,500.00'),
        ('03/04/2026', 'Short', '250.00', 'INR', 'Dr', '101,250.00'),
    ])

    result = extract_local_statement(path, allow_ocr=False)

    assert result['accepted'], result['reasons']
    assert [(row['description'], row['amount'], row['direction']) for row in result['transactions']] == [
        ('Invoice 2026 batch', Decimal('1000.00'), 'Withdrawal'),
        ('Salary', Decimal('2500.00'), 'Deposit'),
        ('Short', Decimal('250.00'), 'Withdrawal'),
    ]
    assert [row['balance'] for row in result['transactions']] == [
        Decimal('99000.00'), Decimal('101500.00'), Decimal('101250.00')]


def test_flowing_rows_accept_signed_amount_variants_and_debit_balance(tmp_path):
    path = flowing_pdf(tmp_path / 'signed.pdf', [
        ('01/04/2026', 'Opening', '-100.00', '-100.00'),
        ('02/04/2026', 'Refund', '+25.00', '-75.00'),
        ('03/04/2026', 'Fee', '(100.00)', '-175.00'),
    ])

    result = extract_local_statement(path, allow_ocr=False)

    assert result['accepted'], result['reasons']
    assert [(row['amount'], row['direction'], row['balance']) for row in result['transactions']] == [
        (Decimal('100.00'), 'Withdrawal', Decimal('-100.00')),
        (Decimal('25.00'), 'Deposit', Decimal('-75.00')),
        (Decimal('100.00'), 'Withdrawal', Decimal('-175.00')),
    ]


def test_unsigned_amount_is_rejected_as_unproven_direction(tmp_path):
    path = flowing_pdf(tmp_path / 'unsigned.pdf', [
        ('01/04/2026', 'Unmarked', '100.00', '900.00'),
    ])

    result = extract_local_statement(path, allow_ocr=False)

    assert not result['accepted']
    assert 'ambiguous_inline_row' in result['reasons']


def test_extra_monetary_suffix_is_rejected(tmp_path):
    path = flowing_pdf(tmp_path / 'extra-money.pdf', [
        ('01/04/2026', 'Payment', '100.00', 'Dr', '50.00', '900.00'),
    ])

    result = extract_local_statement(path, allow_ocr=False)

    assert not result['accepted']
    assert 'ambiguous_inline_row' in result['reasons']


@pytest.mark.parametrize('values', [
    ('01/04/2026', 'Conflicting sign', '-100.00', 'Cr', '900.00'),
    ('01/04/2026', 'Malformed precision', '100.000', 'Dr', '900.00'),
])
def test_malformed_or_conflicting_suffix_is_rejected(tmp_path, values):
    result = extract_local_statement(
        flowing_pdf(tmp_path / 'invalid.pdf', [values]), allow_ocr=False)

    assert not result['accepted']
    assert 'ambiguous_inline_row' in result['reasons']


def test_public_line_statement_has_all_twenty_two_rows():
    root = Path(__file__).resolve().parents[1]
    path = root / 'Docs/public-bank-statements/03-independent-indian-samples/dhrumil-sample_bank_b_lines.pdf'
    if not path.exists():
        pytest.skip('Optional public PDF corpus has not been downloaded')
    gold = json.loads((root / 'scripts/fixtures/flowing_statement_labels.json').read_text())
    result = extract_local_statement(path, allow_ocr=False)

    assert result['accepted'], result['reasons']
    assert result['meta']['account_number'] == '998877665544'
    assert result['summary']['statement_start_date'] == '01/03/2026'
    assert result['summary']['statement_end_date'] == '31/03/2026'
    assert len(result['transactions']) == len(gold['transactions']) == 22
    for actual, expected in zip(result['transactions'], gold['transactions']):
        for field in ('date', 'description', 'direction'):
            assert actual[field] == expected[field]
        for field in ('amount', 'balance'):
            assert actual[field] == Decimal(expected[field])
