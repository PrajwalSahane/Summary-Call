"""Document boundary tests: labels and amounts are fixed before drawing PDFs."""
from decimal import Decimal

import fitz
import pytest

from accounting.local_statement import extract_local_statement


def draw_statement(path, *, mode='split', balances=('900.00', '950.00'), reverse=False,
                   summary=True, rotate=0, currency='INR', credit_card=False, continuation=False):
    source = [
        ('01/04/2026', 'Invoice payment', '100.00', 'DR', balances[0], 'UTR01'),
        ('02/04/2026', 'Refund received', '50.00', 'CR', balances[1], 'UTR02'),
    ]
    if reverse:
        source.reverse()
    columns = [20, 105, 290, 365, 435, 505, 595]
    with fitz.open() as doc:
        for index in range(2 if continuation else 1):
            page = doc.new_page(width=620, height=800)
            page.insert_text((25, 30), 'Example Bank Credit Card Statement' if credit_card else 'Example Bank')
            page.insert_text((25, 48), f'Account Number: 12345678   Currency: {currency}')
            if summary:
                page.insert_text((25, 66), 'Opening Balance: 1000.00   Closing Balance: 950.00', fontsize=9)
            labels = ['Date', 'Narration', 'Reference', 'Debit', 'Credit', 'Balance']
            if mode != 'split':
                labels[3:5] = ['Signed Amount' if mode == 'signed' else 'Amount', '' if mode == 'signed' else 'Dr/Cr']
            for x, text in zip(columns, labels):
                page.insert_text((x + 3, 105), text, fontsize=8)
            for x in columns:
                page.draw_line((x, 90), (x, 225))
            for y in (90, 115, 170, 225):
                page.draw_line((20, y), (595, y))
            for row_index, (date, description, amount, direction, balance, ref) in enumerate(source):
                y = 140 + 55 * row_index
                if continuation and index == 0 and row_index == 1:
                    continue
                if continuation and index == 1 and row_index == 0:
                    page.insert_text((108, 128), 'continued narration', fontsize=8)
                    page.insert_text((368, 128), '100.00', fontsize=8)
                    page.insert_text((508, 128), '900.00', fontsize=8)
                    continue
                values = [date, description, ref, amount if direction == 'DR' else '', amount if direction == 'CR' else '', balance or '']
                if mode != 'split':
                    values[3:5] = [('+' if direction == 'CR' else '-') + amount, ''] if mode == 'signed' else [amount, direction]
                if continuation and index == 0:
                    values[3:] = ['', '', '']
                for x, value in zip(columns, values):
                    page.insert_text((x + 3, y), value, fontsize=8)
            if rotate:
                page.set_rotation(rotate)
        doc.save(path)
    return path


@pytest.mark.parametrize('mode', ['split', 'direction', 'signed'])
def test_financial_column_layouts_preserve_directions(tmp_path, mode):
    result = extract_local_statement(draw_statement(tmp_path / 'source.pdf', mode=mode))
    assert result['accepted'], result['reasons']
    assert [(r['amount'], r['direction']) for r in result['transactions']] == [
        (Decimal('100'), 'Withdrawal'), (Decimal('50'), 'Deposit')]


@pytest.mark.parametrize('balances', [(None, None), (None, '950.00'), ('900.00', None)])
def test_missing_balances_remain_null_with_printed_check(tmp_path, balances):
    result = extract_local_statement(draw_statement(tmp_path / 'source.pdf', balances=balances))
    assert result['accepted'], result['reasons']
    assert [r['balance'] for r in result['transactions']] == [Decimal(b) if b is not None else None for b in balances]


def test_absent_balances_without_monetary_check_fall_back(tmp_path):
    result = extract_local_statement(draw_statement(tmp_path / 'source.pdf', balances=(None, None), summary=False))
    assert not result['accepted']
    assert 'missing_independent_monetary_check' in result['reasons']


def test_reverse_order_is_resolved_by_balances(tmp_path):
    result = extract_local_statement(draw_statement(tmp_path / 'source.pdf', reverse=True))
    assert result['accepted'], result['reasons']
    assert result['diagnostics']['transaction_order'] == 'reversed_physical'
    assert [r['reference_number'] for r in result['transactions']] == ['UTR01', 'UTR02']


@pytest.mark.parametrize('rotation', [90, 180, 270])
def test_rotated_page_keeps_source_in_original_display_coordinates(tmp_path, rotation):
    plain = extract_local_statement(draw_statement(tmp_path / 'plain.pdf'))
    result = extract_local_statement(draw_statement(tmp_path / 'rotated.pdf', rotate=rotation))
    assert result['accepted'], result['reasons']
    assert result['transactions'][0]['amount'] == plain['transactions'][0]['amount']
    a, b = plain['transactions'][0]['source_rects'][0], result['transactions'][0]['source_rects'][0]
    if rotation == 90:
        assert b['x'] == pytest.approx(1 - a['y'] - a['h'])
        assert b['y'] == pytest.approx(a['x'])
    assert all(0 <= b[k] <= 1 for k in ('x', 'y', 'w', 'h'))


def test_incomplete_transaction_can_finish_on_next_page(tmp_path):
    result = extract_local_statement(draw_statement(tmp_path / 'source.pdf', continuation=True), debug=True)
    assert result['accepted'], result['reasons']
    assert len(result['transactions']) == 2
    assert result['transactions'][0]['description'] == 'Invoice payment\ncontinued narration'
    assert [r['page'] for r in result['transactions'][0]['source_rects']] == [1, 2]


@pytest.mark.parametrize('options,reason', [({'currency': 'USD'}, 'unsupported_currency'),
                                           ({'credit_card': True}, 'unsupported_credit_card')])
def test_unsupported_documents_receive_terminal_scope_result(tmp_path, options, reason):
    result = extract_local_statement(draw_statement(tmp_path / 'source.pdf', **options))
    assert not result['accepted']
    assert result['unsupported']
    assert reason in result['reasons']


@pytest.mark.parametrize('currency,accepted', [('INR', True), ('USD', False)])
def test_multiple_tables_keep_single_account_and_currency_scope(tmp_path, currency, accepted):
    path = draw_statement(tmp_path / 'tables.pdf', summary=False)
    columns = [20, 105, 290, 365, 435, 505, 595]
    with fitz.open(path) as document:
        page = document[0]
        page.insert_text((25, 280), f'Account Number: 12345678   Currency: {currency}', fontsize=9)
        for x in columns:
            page.draw_line((x, 310), (x, 390))
        for y in (310, 340, 390):
            page.draw_line((20, y), (595, y))
        for x, label in zip(columns, ('Date', 'Narration', 'Reference', 'Debit', 'Credit', 'Balance')):
            page.insert_text((x + 3, 330), label, fontsize=8)
        for x, value in zip(columns, ('03/04/2026', 'Additional receipt', 'UTR03', '', '50.00', '1000.00')):
            page.insert_text((x + 3, 362), value, fontsize=8)
        document.saveIncr()
    result = extract_local_statement(path)
    assert result['accepted'] is accepted, result['reasons']
    if accepted:
        assert len(result['transactions']) == 3
    else:
        assert result['unsupported']
        assert 'unsupported_currency' in result['reasons']


@pytest.mark.parametrize('position,accepted', [((25, 260), False), ((108, 152), True)])
def test_foreign_monetary_units_in_summary_do_not_confuse_merchant_narration(tmp_path, position, accepted):
    path = draw_statement(tmp_path / 'currency-unit.pdf')
    with fitz.open(path) as document:
        document[0].insert_text(position, 'Purchase $10', fontsize=8)
        document.saveIncr()
    result = extract_local_statement(path)
    assert result['accepted'] is accepted, result['reasons']
    if accepted:
        assert 'Purchase $10' in result['transactions'][0]['description']
    else:
        assert 'unsupported_currency' in result['reasons']
