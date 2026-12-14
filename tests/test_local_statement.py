"""Real PDF and damaged-source regressions; no customer documents or providers."""
from decimal import Decimal
from types import SimpleNamespace

import fitz
import pytest

from accounting import local_statement as local
from accounting.statement_fields import parse_date, parse_money


def statement_pdf(tmp_path, *, second_page=False, orphan=False, wrong_balance=False, conflict=False):
    path = tmp_path / 'synthetic.pdf'
    with fitz.open() as doc:
        for number in range(2 if second_page else 1):
            page = doc.new_page(width=600, height=800)
            page.insert_text((25, 30), 'Bank Name: Synthetic Bank')
            account = '654321' if conflict and number else '123456'
            page.insert_text((25, 50), f'Account Number: {account}')
            columns = [20, 105, 280, 355, 420, 490, 580]
            for x in columns:
                page.draw_line((x, 90), (x, 260))
            for y in (90, 115, 190, 260):
                page.draw_line((20, y), (580, y))
            # Second page deliberately has no column headings.
            if not number:
                for x, text in zip(columns, ['Date', 'Narration', 'Reference', 'Debit', 'Credit', 'Balance']):
                    page.insert_text((x + 3, 106), text, fontsize=9)
            balance = '850.00' if number else ('999.00' if wrong_balance else '900.00')
            amount = '50.00' if number else '100.00'
            for x, text in ((23, '02/04/2026' if number else '01/04/2026'), (108, 'Invoice settlement'),
                            (283, 'UTR42'), (358, amount), (493, balance)):
                page.insert_text((x, 140), text, fontsize=9)
            page.insert_text((108, 155), 'Second narration line', fontsize=9)
            if orphan:
                page.insert_text((108, 215), 'Date was lost', fontsize=9)
                page.insert_text((358, 215), '100', fontsize=9)
                page.insert_text((493, 215), '800', fontsize=9)
            if number == 0:
                page.insert_text((25, 300), 'Opening Balance: 1000.00')
        doc.save(path)
    return path


def test_pdf_table_preserves_exact_values_wrapped_narration_and_source(tmp_path):
    result = local.extract_local_statement(statement_pdf(tmp_path), allow_ocr=False)
    assert result['accepted'], result['reasons']
    row = result['transactions'][0]
    assert row['amount'] == Decimal('100.00')
    assert row['balance'] == Decimal('900.00')
    assert row['description'] == 'Invoice settlement\nSecond narration line'
    assert row['reference_number'] == 'UTR42'
    assert row['page_number'] == 1
    assert row['source_rects'][0]['page'] == 1
    assert all(0 <= row['source_rects'][0][field] <= 1 for field in ('x', 'y', 'w', 'h'))


def test_matching_grid_on_continuation_page_keeps_all_rows(tmp_path):
    result = local.extract_local_statement(statement_pdf(tmp_path, second_page=True), allow_ocr=False)
    assert result['accepted'], result['reasons']
    assert [row['page_number'] for row in result['transactions']] == [1, 2]
    assert result['page_count'] == len(result['pages']) == 2


@pytest.mark.parametrize(('options', 'reason'), [
    ({'orphan': True}, 'unassigned_financial_value'),
    ({'wrong_balance': True}, 'running_balance_mismatch'),
    ({'second_page': True, 'conflict': True}, 'conflicting_statement_metadata'),
])
def test_uncertain_financial_evidence_rejects_whole_document(tmp_path, options, reason):
    result = local.extract_local_statement(statement_pdf(tmp_path, **options), allow_ocr=False)
    assert not result['accepted']
    assert reason in result['reasons']


def test_unrecognized_continuation_page_cannot_be_silently_dropped(tmp_path):
    path = statement_pdf(tmp_path)
    with fitz.open(path) as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((25, 100), '01/04/2026 Unrecognized transaction layout 100 800')
        doc.saveIncr()
    result = local.extract_local_statement(path, allow_ocr=False)
    assert not result['accepted']
    assert result['pages'][-1]['issues'] == ['unrecognized_page']


def test_disclaimer_with_transaction_values_cannot_hide_a_lost_page(tmp_path):
    path = statement_pdf(tmp_path)
    with fitz.open(path) as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((25, 80), 'Important information')
        page.insert_text((25, 100), '01/04/2026 Unrecognized transaction 100 800')
        doc.saveIncr()
    assert not local.extract_local_statement(path, allow_ocr=False)['accepted']


def test_truly_blank_page_does_not_require_ocr(tmp_path, monkeypatch):
    from accounting import local_ocr
    path = statement_pdf(tmp_path)
    with fitz.open(path) as doc:
        doc.new_page(width=600, height=800)
        doc.saveIncr()
    calls = []
    def ocr(_path, index):
        calls.append(index)
        return {'width': 600, 'height': 800, 'words': []}
    monkeypatch.setattr(local_ocr, 'ocr_words', ocr)
    result = local.extract_local_statement(path)
    assert calls == []
    assert result['accepted']
    assert result['ocr_page_count'] == 0


@pytest.mark.parametrize('blank_kind', ['drawing_stream', 'white_fill', 'white_image'])
@pytest.mark.parametrize('position', [0, 1, 2])
def test_visibly_blank_page_keeps_digital_rows_and_source_pages(tmp_path, monkeypatch, blank_kind, position):
    from accounting import local_ocr
    path = statement_pdf(tmp_path, second_page=True)
    with fitz.open(path) as doc:
        page = doc.new_page(pno=position, width=600, height=800)
        if blank_kind == 'drawing_stream':
            stream = doc.get_new_xref()
            doc.update_object(stream, '<<>>')
            doc.update_stream(stream, b'q 1 0 0 1 0 0 cm Q')
            page.set_contents(stream)
        elif blank_kind == 'white_fill':
            page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
        else:
            image = fitz.Pixmap(fitz.csGRAY, (0, 0, 8, 8), False)
            image.clear_with(255)
            page.insert_image(page.rect, pixmap=image)
        doc.saveIncr()
    def no_ocr(*args):
        pytest.fail('A visibly blank page must not invoke OCR')
    monkeypatch.setattr(local_ocr, 'ocr_words', no_ocr)
    result = local.extract_local_statement(path, allow_ocr=False)
    assert result['accepted'], result['reasons']
    assert result['page_count'] == len(result['pages']) == 3
    assert result['ocr_page_count'] == 0
    assert [(row['amount'], row['balance'], row['page_number']) for row in result['transactions']] == [
        (Decimal('100.00'), Decimal('900.00'), 1 + (position == 0)),
        (Decimal('50.00'), Decimal('850.00'), 2 + (position < 2)),
    ]
    assert all(rect['page'] == row['page_number'] for row in result['transactions'] for rect in row['source_rects'])


def test_unrecognized_vector_content_is_not_treated_as_a_blank_page(tmp_path):
    path = statement_pdf(tmp_path)
    with fitz.open(path) as doc:
        page = doc.new_page(width=600, height=800)
        page.draw_rect(fitz.Rect(20, 50, 500, 700))
        doc.saveIncr()
    result = local.extract_local_statement(path)
    assert not result['accepted']
    assert result['reasons'] == ['needs_ocr']


def word(text, x, y):
    return {'text': text, 'x0': x, 'x1': x + 30, 'top': y, 'bottom': y + 9, 'confidence': 1}


def test_scanned_continuation_rejects_misaligned_amounts():
    page = SimpleNamespace(width=600, height=800)
    previous = {'width': 600, 'top': 100, 'columns': {
        'date': (0, 100), 'description': (100, 350), 'debit': (350, 420),
        'credit': (420, 490), 'balance': (490, 600),
    }}
    words = [word('01/04/2026', 20, 140), word('Narration', 120, 140),
             word('100.00', 360, 180), word('900.00', 500, 180)]
    layout = local._continued_layout(previous, page, words, [], True)
    rows, reasons, _ = local._read_rows(page, words, layout, 2, True)
    assert not rows
    assert 'ambiguous_financial_row' in reasons
    assert 'unassigned_financial_value' in reasons


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '1e3', '12.345', '1,00,00,000.009', '1 000'])
def test_source_money_never_coerces_invalid_or_inexact_values(value):
    assert parse_money(value) is None


def test_invalid_calendar_date_is_not_a_transaction_anchor():
    assert parse_date('31/02/2026') is None
    assert parse_date('2026-04-01') == '01/04/2026'


def test_header_only_grid_does_not_hide_body_or_include_bank_footer(tmp_path):
    path = tmp_path / 'header-only.pdf'
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((25, 30), 'Bank Name: Synthetic Bank')
        page.insert_text((25, 50), 'Account Number: 123456')
        columns = [20, 105, 350, 420, 490, 580]
        for x in columns:
            page.draw_line((x, 90), (x, 115))
        for y in (90, 115):
            page.draw_line((20, y), (580, y))
        for x, text in zip(columns, ['Date', 'Narration', 'Debit', 'Credit', 'Balance']):
            page.insert_text((x + 3, 106), text, fontsize=9)
        for x in (353, 423, 493):
            page.insert_text((x, 125), 'INR', fontsize=9)
        for x, text in ((23, '01/04/2026'), (108, 'Invoice settlement'), (353, '100.00'), (493, '900.00')):
            page.insert_text((x, 140), text, fontsize=9)
        page.insert_text((108, 170), 'Wrapped narration', fontsize=9)
        page.insert_text((108, 220), 'Dial your Bank 1800-0000', fontsize=9)
        page.insert_text((108, 240), 'Please call from your registered mobile number', fontsize=9)
        doc.save(path)
    result = local.extract_local_statement(path, allow_ocr=False)
    assert result['accepted'], result['reasons']
    assert result['transactions'][0]['description'] == 'Invoice settlement\nWrapped narration'


def test_unparseable_orphan_financial_ink_is_not_silently_dropped():
    page = SimpleNamespace(width=600, height=800)
    layout = {'top': 100, 'columns': {
        'date': (0, 100), 'description': (100, 350), 'debit': (350, 420),
        'credit': (420, 490), 'balance': (490, 600),
    }}
    words = [word('01/04/2026', 20, 140), word('Narration', 120, 140),
             word('100.00', 360, 140), word('900.00', 500, 140),
             word('1OO.OO', 360, 180), word('8OO.OO', 500, 180)]
    _, reasons, _ = local._read_rows(page, words, layout, 1, True)
    assert 'unassigned_financial_value' in reasons


@pytest.mark.parametrize('total,accepted', [('100.00', True), ('99.00', False)])
def test_final_total_is_classified_and_verified_even_if_glyph_extends_below_grid(tmp_path, total, accepted):
    path = statement_pdf(tmp_path)
    with fitz.open(path) as doc:
        page = doc[0]
        page.insert_text((23, 262), 'Total', fontsize=12)
        page.insert_text((358, 259), total, fontsize=9)
        page.insert_text((423, 259), '0.00', fontsize=9)
        doc.saveIncr()
    result = local.extract_local_statement(path)
    assert result['accepted'] is accepted, result['reasons']
    assert len(result['transactions']) == 1
    if not accepted:
        assert 'printed_summary_mismatch' in result['reasons']


@pytest.mark.parametrize('continuation', [None, 'repeated_header', 'no_header'])
def test_borderless_columns_can_be_found_from_header_text(tmp_path, continuation):
    path = tmp_path / 'borderless.pdf'
    with fitz.open() as doc:
        for index in range(2 if continuation else 1):
            page = doc.new_page(width=600, height=800)
            page.insert_text((25, 30), 'Bank Name: Synthetic Bank')
            page.insert_text((25, 50), 'Account Number: 123456')
            if not index or continuation == 'repeated_header':
                for x, text in ((25, 'Date'), (130, 'Narration'), (355, 'Debit'), (425, 'Credit'), (500, 'Balance')):
                    page.insert_text((x, 106), text, fontsize=9)
            for y, date, narration, debit, credit, balance in [
                (140, '01/04/2026', 'First entry', '100.00', '', '850.00' if index else '900.00'),
                (180, '02/04/2026', 'Second entry', '', '50.00', '900.00' if index else '950.00'),
            ]:
                for x, text in ((25, date), (130, narration), (355, debit), (425, credit), (500, balance)):
                    page.insert_text((x, y), text, fontsize=9)
        doc.save(path)
    result = local.extract_local_statement(path)
    assert result['accepted'], result['reasons']
    assert [r['amount'] for r in result['transactions']] == [Decimal('100.00'), Decimal('50.00')] * (2 if continuation else 1)


def test_disagreement_between_text_extractors_cannot_hide_page_contents(tmp_path, monkeypatch):
    import pdfplumber
    path = statement_pdf(tmp_path, second_page=True)
    extract_words = pdfplumber.page.Page.extract_words
    def words(page, **kwargs):
        return [] if page.page_number == 2 else extract_words(page, **kwargs)
    monkeypatch.setattr(pdfplumber.page.Page, 'extract_words', words)
    result = local.extract_local_statement(path)
    assert not result['accepted']
    assert 'unusable_text_layer' in result['reasons']


def test_repeated_header_can_precede_narration_continued_from_previous_page(tmp_path):
    path = statement_pdf(tmp_path, second_page=True)
    with fitz.open(path) as doc:
        page = doc[1]
        for x, text in zip([20, 105, 280, 355, 420, 490], ['Date', 'Narration', 'Reference', 'Debit', 'Credit', 'Balance']):
            page.insert_text((x + 3, 106), text, fontsize=9)
        page.insert_text((108, 126), 'Continued beneficiary', fontsize=9)
        page.draw_line((20, 130), (580, 130))
        doc.saveIncr()
    result = local.extract_local_statement(path)
    assert result['accepted'], result['reasons']
    assert result['transactions'][0]['description'].endswith('\nContinued beneficiary')
    assert [r['page'] for r in result['transactions'][0]['source_rects']] == [1, 2]
    assert 'Continued beneficiary' not in result['transactions'][1]['description']


def test_text_above_first_date_in_shared_cell_has_no_proven_continuation_owner(tmp_path):
    path = statement_pdf(tmp_path, second_page=True)
    with fitz.open(path) as doc:
        page = doc[1]
        for x, text in zip([20, 105, 280, 355, 420, 490], ['Date', 'Narration', 'Reference', 'Debit', 'Credit', 'Balance']):
            page.insert_text((x + 3, 106), text, fontsize=9)
        page.insert_text((108, 126), 'Possible beneficiary', fontsize=9)
        doc.saveIncr()
    result = local.extract_local_statement(path)
    assert not result['accepted']
    assert 'ambiguous_continuation_ownership' in result['reasons']


@pytest.mark.parametrize('debit_label,debit_value,closing,accepted,interpretation', [
    ('Total Debits', '1', '900.00', True, 'count'),
    ('Total Debits', '100', '900.00', True, 'amount'),
    ('Total Debits', '99', '900.00', False, None),
    ('Total Debits', '2', '900.00', False, None),
    ('Total Debits', '1', None, False, None),
    ('Total Debits', '1', '899.00', False, None),
    ('Total Debit Amount', '1', '900.00', False, None),
    ('Total Debits', '1.00', '900.00', False, None),
])
def test_unqualified_totals_require_a_verified_amount_or_count_interpretation(
    tmp_path, debit_label, debit_value, closing, accepted, interpretation
):
    path = statement_pdf(tmp_path)
    with fitz.open(path) as doc:
        page = doc[0]
        page.insert_text((25, 340), f'{debit_label}: {debit_value} Total Credits: 0', fontsize=9)
        if closing:
            page.insert_text((25, 360), f'Closing Balance: {closing}', fontsize=9)
        doc.saveIncr()
    result = local.extract_local_statement(path)
    assert result['accepted'] is accepted, result['reasons']
    if accepted:
        assert result['summary_evidence']['interpretation'] == interpretation
        assert result['summary_evidence']['candidates']['total_debits'][0]['raw'] == debit_value
        field = 'debit_count' if interpretation == 'count' else 'total_debits'
        assert result['summary'][field] == Decimal(debit_value)


def test_conflicting_unknown_totals_are_not_discarded_to_accept_a_statement(tmp_path):
    path = statement_pdf(tmp_path)
    with fitz.open(path) as doc:
        page = doc[0]
        page.insert_text((25, 340), 'Total Debits: 1 Total Credits: 0', fontsize=9)
        page.insert_text((25, 360), 'Total Debits: 2 Total Credits: 0', fontsize=9)
        page.insert_text((25, 380), 'Closing Balance: 900.00', fontsize=9)
        doc.saveIncr()
    result = local.extract_local_statement(path)
    assert not result['accepted']
    assert 'conflicting_statement_metadata' in result['reasons']
