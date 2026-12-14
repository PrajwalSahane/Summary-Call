"""Focused contract checks for the independent local PDF extraction strategies."""
import sys
import types
from decimal import Decimal

import fitz
import pytest

from accounting.local_statement import extract_local_statement
from accounting.statement_fields import parse_money


def _statement(path, *, rotation=0, ambiguous=False, decorative=False,
               description='Invoice payment', currency='INR'):
    with fitz.open() as document:
        page = document.new_page(width=620, height=800)
        page.insert_text((25, 30), 'Example Bank')
        page.insert_text((25, 48), f'Account Number: 12345678   Currency: {currency}')
        page.insert_text((25, 66), 'Opening Balance: 1000.00   Closing Balance: 950.00', fontsize=9)
        columns = [20, 105, 290, 365, 435, 505, 595]
        for x, label in zip(columns, ('Date', 'Narration', 'Reference', 'Debit', 'Credit', 'Balance')):
            page.insert_text((x + 3, 105), label, fontsize=8)
        for x in columns:
            page.draw_line((x, 90), (x, 225))
        for y in (90, 115, 170, 225):
            page.draw_line((20, y), (595, y))
        values = ('01/04/2026', description, 'UTR01', '100.00', '100.00' if ambiguous else '', '900.00')
        for x, value in zip(columns, values):
            if value:
                page.insert_text((x + 3, 140), value, fontsize=8)
        values = ('02/04/2026', 'Refund received', 'UTR02', '', '50.00', '950.00')
        for x, value in zip(columns, values):
            if value:
                page.insert_text((x + 3, 195), value, fontsize=8)
        if decorative:
            pixmap = fitz.Pixmap(fitz.csRGB, (0, 0, 8, 8), False)
            pixmap.clear_with(220)
            page.insert_image(fitz.Rect(0, 0, 620, 70), pixmap=pixmap)
        page.set_rotation(rotation)
        document.save(path)
    return path


def _misleading_footer_table(path, *, footer_row=False):
    """Real PDF fixture: a footer grid wins ruled auto-detection.

    The statement body is a clear borderless text table. The footer grid has a
    statement-table header, and the second variant also has an intentionally
    ambiguous decorative row. ``existing`` locks onto that grid; text-table
    discovery recovers the body and leaves the footer outside the body scope.
    """
    with fitz.open() as document:
        page = document.new_page(width=700, height=800)
        page.insert_text((20, 30), 'Example Bank')
        page.insert_text((20, 50), 'Account Number: 12345678 Currency: INR')
        page.insert_text((20, 68), 'Opening Balance: 1000.00 Closing Balance: 950.00', fontsize=8)
        columns = [30, 130, 230, 280, 330, 390]
        for x, label in zip(columns, ('Date', 'Narration', 'Reference', 'Debit', 'Credit', 'Balance')):
            page.insert_text((x, 110), label, fontsize=8)
        for y, row in zip((140, 180), (
            ('01/04/2026', 'Invoice', 'UTR01', '100.00', '', '900.00'),
            ('02/04/2026', 'Refund', 'UTR02', '', '50.00', '950.00'),
        )):
            for x, value in zip(columns, row):
                if value:
                    page.insert_text((x, y), value, fontsize=8)
        page.insert_text((20, 650), 'Statement Summary', fontsize=8)
        footer_columns = [430, 480, 530, 570, 610, 650, 695]
        for x in footer_columns:
            page.draw_line((x, 700), (x, 790))
        for y in (700, 730, 770, 790):
            page.draw_line((430, y), (695, y))
        for x, label in zip(footer_columns, ('Date', 'Narration', 'Reference', 'Debit', 'Credit', 'Balance')):
            page.insert_text((x + 2, 723), label, fontsize=7)
        if footer_row:
            for x, value in zip(footer_columns,
                                ('03/04/2026', 'Footer', 'BAD', '10.00', '20.00', '900.00')):
                page.insert_text((x + 2, 763), value, fontsize=7)
        document.save(path)
    return path


def _visible_unsupported_scan(path, text):
    with fitz.open() as document:
        page = document.new_page(width=620, height=800)
        pixmap = fitz.Pixmap(fitz.csRGB, (0, 0, 8, 8), False)
        pixmap.clear_with(240)
        pixmap.set_pixel(0, 0, (10, 20, 30))
        page.insert_image(page.rect, pixmap=pixmap)
        for index, line in enumerate(text.splitlines()):
            page.insert_text((25, 35 + index * 18), line, fontsize=10)
        document.save(path)
    return path


@pytest.mark.parametrize('strategy', ('existing', 'text-tables', 'header-geometry', 'pymupdf'))
def test_every_strategy_uses_the_same_strict_row_contract(tmp_path, strategy):
    result = extract_local_statement(_statement(tmp_path / f'{strategy}.pdf'),
                                     allow_ocr=False, strategy=strategy)
    assert result['accepted'], result['reasons']
    assert [(row['date'], row['amount'], row['direction']) for row in result['transactions']] == [
        ('01/04/2026', Decimal('100.00'), 'Withdrawal'),
        ('02/04/2026', Decimal('50.00'), 'Deposit'),
    ]


def test_ambiguous_financial_cells_reject_whole_document_for_each_strategy(tmp_path):
    for strategy in ('existing', 'text-tables', 'header-geometry', 'pymupdf'):
        result = extract_local_statement(_statement(tmp_path / f'{strategy}.pdf', ambiguous=True),
                                         allow_ocr=False, strategy=strategy)
        assert not result['accepted']
        assert 'ambiguous_financial_row' in result['reasons']


def test_existing_rejects_net_zero_financial_row_below_finite_table(tmp_path):
    path = _statement(tmp_path / 'orphan-net-zero.pdf')
    with fitz.open(path) as document:
        page = document[0]
        for x, value in ((23, '03/04/2026'), (108, 'Unowned net zero'),
                         (368, '20.00'), (438, '20.00'), (508, '950.00')):
            page.insert_text((x, 500), value, fontsize=8)
        document.saveIncr()
    result = extract_local_statement(path, allow_ocr=False, strategy='existing')
    assert not result['accepted']
    assert 'unassigned_financial_value' in result['reasons']


def test_existing_rejects_orphan_date_with_one_financial_cell(tmp_path):
    path = _statement(tmp_path / 'orphan-one-money.pdf')
    with fitz.open(path) as document:
        page = document[0]
        page.insert_text((23, 500), '03/04/2026', fontsize=8)
        page.insert_text((368, 500), '20.00', fontsize=8)
        document.saveIncr()
    result = extract_local_statement(path, allow_ocr=False, strategy='existing')
    assert not result['accepted']
    assert 'unassigned_financial_value' in result['reasons']


@pytest.mark.parametrize('strategy', ('text-tables', 'header-geometry', 'pymupdf'))
def test_independent_strategies_recover_real_body_from_empty_footer_grid(tmp_path, strategy):
    path = _misleading_footer_table(tmp_path / f'footer-{strategy}.pdf', footer_row=False)
    ruled = extract_local_statement(path, allow_ocr=False, strategy='existing')
    recovered = extract_local_statement(path, allow_ocr=False, strategy=strategy)
    assert not ruled['accepted']
    assert recovered['accepted'], recovered['reasons']
    assert [(row['date'], row['amount']) for row in recovered['transactions']] == [
        ('01/04/2026', Decimal('100.00')), ('02/04/2026', Decimal('50.00'))]


def test_shifted_footer_transaction_row_is_not_discarded_as_decoration(tmp_path):
    path = _misleading_footer_table(tmp_path / 'footer-transaction.pdf', footer_row=True)
    for strategy in ('text-tables', 'header-geometry', 'pymupdf'):
        result = extract_local_statement(path, allow_ocr=False, strategy=strategy)
        assert not result['accepted']
        assert 'unassigned_financial_value' in result['reasons']


def test_decorative_raster_outside_body_does_not_route_digital_statement_to_ocr(tmp_path):
    result = extract_local_statement(_statement(tmp_path / 'decorative.pdf', decorative=True),
                                     allow_ocr=False)
    assert result['accepted'], result['reasons']
    assert result['ocr_page_count'] == 0


def test_large_raster_in_potential_statement_body_stays_on_ocr_path(tmp_path):
    path = tmp_path / 'mixed.pdf'
    with fitz.open() as document:
        page = document.new_page(width=620, height=800)
        page.insert_text((25, 30), 'Example Bank')
        page.insert_text((25, 48), 'Account Number: 12345678')
        pixmap = fitz.Pixmap(fitz.csRGB, (0, 0, 8, 8), False)
        pixmap.clear_with(235)
        page.insert_image(fitz.Rect(0, 110, 620, 760), pixmap=pixmap)
        document.save(path)
    result = extract_local_statement(path, allow_ocr=False)
    assert not result['accepted']
    assert 'needs_ocr' in result['reasons']


def test_visible_credit_card_metadata_stays_unsupported_before_scan_terminal(tmp_path):
    path = _visible_unsupported_scan(
        tmp_path / 'credit-card-scan.pdf',
        'Minimum Payment Due 95.33\nPayment Due Date 10/24/2025\nAvailable Credit 0.00')
    result = extract_local_statement(path, allow_ocr=False)
    assert result['unsupported']
    assert 'unsupported_credit_card' in result['reasons']
    assert 'needs_ocr' not in result['reasons']


def test_visible_foreign_currency_metadata_stays_unsupported_before_scan_terminal(tmp_path):
    path = _visible_unsupported_scan(
        tmp_path / 'foreign-currency-scan.pdf',
        'Account Number: 12345678\nCurrency: EUR\nClosing Balance 100.00 €')
    result = extract_local_statement(path, allow_ocr=False)
    assert result['unsupported']
    assert 'unsupported_currency' in result['reasons']
    assert 'needs_ocr' not in result['reasons']


def test_merchant_foreign_currency_phrase_does_not_mark_inr_statement_unsupported(tmp_path):
    for strategy in ('existing', 'text-tables', 'header-geometry', 'pymupdf'):
        result = extract_local_statement(
            _statement(tmp_path / f'merchant-foreign-phrase-{strategy}.pdf',
                       description='Service Charges-Foreign Currency Markup'),
            allow_ocr=False, strategy=strategy)
        assert 'unsupported_currency' not in result['reasons']


def test_explicit_unknown_currency_label_is_unsupported_for_each_strategy(tmp_path):
    for strategy in ('existing', 'text-tables', 'header-geometry', 'pymupdf'):
        result = extract_local_statement(
            _statement(tmp_path / f'unknown-currency-{strategy}.pdf', currency='XYZ'),
            allow_ocr=False, strategy=strategy)
        assert result['unsupported']
        assert 'unsupported_currency' in result['reasons']


def test_empty_ocr_page_cannot_be_accepted_alongside_digital_rows(tmp_path, monkeypatch):
    from accounting import local_ocr

    path = _statement(tmp_path / 'mixed-ocr.pdf')
    with fitz.open(path) as document:
        page = document.new_page(width=620, height=800)
        with fitz.open() as raster:
            source = raster.new_page(width=620, height=800)
            source.insert_text((20, 100), '03/04/2026 Scanned debit 20.00 Balance 930.00')
            page.insert_image(page.rect, pixmap=source.get_pixmap())
        document.saveIncr()
    monkeypatch.setattr(local_ocr, 'ocr_words', lambda *_args: {'words': []})
    result = extract_local_statement(path, allow_ocr=True)
    assert not result['accepted']
    assert 'ocr_unusable_text' in result['reasons']


def test_pymupdf_words_keep_original_display_coordinates_after_rotation(tmp_path):
    plain = extract_local_statement(_statement(tmp_path / 'plain.pdf'),
                                    allow_ocr=False, strategy='pymupdf')
    rotated = extract_local_statement(_statement(tmp_path / 'rotated.pdf', rotation=90),
                                      allow_ocr=False, strategy='pymupdf')
    assert rotated['accepted'], rotated['reasons']
    a = plain['transactions'][0]['source_rects'][0]
    b = rotated['transactions'][0]['source_rects'][0]
    assert b['x'] == pytest.approx(1 - a['y'] - a['h'])
    assert b['y'] == pytest.approx(a['x'])
    assert all(0 <= b[key] <= 1 for key in ('x', 'y', 'w', 'h'))


def test_pymupdf_strategy_recovers_when_pdfplumber_word_extraction_is_broken(monkeypatch, tmp_path):
    import pdfplumber

    original = pdfplumber.page.Page.extract_words
    monkeypatch.setattr(pdfplumber.page.Page, 'extract_words',
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('broken text layer')))
    result = extract_local_statement(_statement(tmp_path / 'pymupdf.pdf'),
                                     allow_ocr=False, strategy='pymupdf')
    monkeypatch.setattr(pdfplumber.page.Page, 'extract_words', original)
    assert result['accepted'], result['reasons']
    assert len(result['transactions']) == 2


def test_trace_sink_receives_words_events_and_skipped_page(monkeypatch, tmp_path):
    calls = []
    diagnostics = types.ModuleType('accounting.extraction_diagnostics')
    diagnostics.write_trace = lambda directory, page, payload: calls.append((directory, page, payload))
    monkeypatch.setitem(sys.modules, 'accounting.extraction_diagnostics', diagnostics)
    result = extract_local_statement(_statement(tmp_path / 'trace.pdf'),
                                     allow_ocr=False, strategy='pymupdf', trace_dir=str(tmp_path / 'traces'))
    assert result['accepted']
    assert len(calls) == 1
    _, page, payload = calls[0]
    assert page == 1
    assert payload['words'] and payload['events']
    assert any(event.get('classification') == 'summary' for event in payload['events'])
    assert all(0 <= word['rect'][axis] <= 1 for word in payload['words'] for axis in ('x', 'y', 'w', 'h'))


def test_failed_page_trace_is_not_overwritten_by_skipped_page_markers(monkeypatch, tmp_path):
    import pdfplumber

    path = _statement(tmp_path / 'damaged-text.pdf')
    with fitz.open(path) as document:
        document.new_page(width=620, height=800)
        document.saveIncr()
    original_words = pdfplumber.page.Page.extract_words

    def damaged_words(page, *args, **kwargs):
        words = original_words(page, *args, **kwargs)
        if words:
            words[0] = {**words[0], 'text': '\ufffd'}
        return words

    monkeypatch.setattr(pdfplumber.page.Page, 'extract_words', damaged_words)
    captured = {}
    diagnostics = types.ModuleType('accounting.extraction_diagnostics')
    diagnostics.write_trace = lambda directory, page, payload: captured.update({page: payload})
    monkeypatch.setitem(sys.modules, 'accounting.extraction_diagnostics', diagnostics)
    result = extract_local_statement(path, allow_ocr=False, trace_dir=str(tmp_path / 'traces'))
    assert not result['accepted']
    assert captured[1]['status'] == 'failed'
    assert captured[1]['words'] and captured[1]['issues'] == ['unusable_text_layer']
    assert captured[2]['status'] == 'skipped' and not captured[2]['words']


def test_trace_marks_compact_printed_summary_and_values_until_generated_footer(monkeypatch, tmp_path):
    path = _statement(tmp_path / 'compact-summary.pdf')
    with fitz.open(path) as document:
        page = document[0]
        page.insert_text((25, 250), 'STATEMENTSUMMARY :-', fontsize=8)
        summary_x = (25, 160, 220, 280, 355, 430)
        for x, label in zip(summary_x, ('OpeningBalance', 'DrCount', 'CrCount', 'Debits', 'Credits', 'ClosingBal')):
            page.insert_text((x, 265), label, fontsize=8)
        for x, value in zip(summary_x, ('1000.00', '1', '1', '100.00', '50.00', '950.00')):
            page.insert_text((x, 280), value, fontsize=8)
        page.insert_text((25, 295), 'GeneratedOn: 15-Sep-2026', fontsize=8)
        document.saveIncr()
    calls = []
    diagnostics = types.ModuleType('accounting.extraction_diagnostics')
    diagnostics.write_trace = lambda directory, page, payload: calls.append(payload)
    monkeypatch.setitem(sys.modules, 'accounting.extraction_diagnostics', diagnostics)
    result = extract_local_statement(path, allow_ocr=False, strategy='pymupdf',
                                     trace_dir=str(tmp_path / 'traces'))
    assert result['accepted'], result['reasons']
    events = calls[0]['events']
    by_text = {event.get('text'): event for event in events if event.get('text')}
    assert by_text['STATEMENTSUMMARY :-']['classification'] == 'summary'
    assert by_text['OpeningBalance DrCount CrCount Debits Credits ClosingBal']['classification'] == 'summary'
    assert by_text['1000.00 1 1 100.00 50.00 950.00']['classification'] == 'summary'
    assert by_text['GeneratedOn: 15-Sep-2026']['classification'] == 'disclosure'


@pytest.mark.parametrize('strategy', ('existing', 'text-tables', 'header-geometry', 'pymupdf'))
def test_conflicting_compact_printed_summary_fails_closed(tmp_path, strategy):
    path = _statement(tmp_path / 'bad-compact-summary.pdf')
    with fitz.open(path) as document:
        page = document[0]
        page.insert_text((25, 250), 'STATEMENTSUMMARY :-', fontsize=8)
        summary_x = (25, 160, 220, 280, 355, 430)
        for x, label in zip(summary_x, ('OpeningBalance', 'DrCount', 'CrCount', 'Debits', 'Credits', 'ClosingBal')):
            page.insert_text((x, 265), label, fontsize=8)
        page.insert_text((25, 280), '0.00 2 1 100.00 200.00 100.00', fontsize=8)
        document.saveIncr()
    result = extract_local_statement(path, allow_ocr=False, strategy=strategy)
    assert not result['accepted']
    assert 'unresolved_printed_summary' in result['reasons']


@pytest.mark.parametrize('strategy', ('existing', 'text-tables', 'header-geometry', 'pymupdf'))
def test_aligned_whole_number_summary_totals_use_existing_candidate_resolution(tmp_path, strategy):
    path = _statement(tmp_path / f'whole-summary-{strategy}.pdf')
    with fitz.open(path) as document:
        page = document[0]
        page.insert_text((25, 250), 'STATEMENTSUMMARY :-', fontsize=8)
        summary_x = (25, 160, 220, 280, 355, 430)
        for x, label in zip(summary_x, ('OpeningBalance', 'DrCount', 'CrCount', 'Debits', 'Credits', 'ClosingBal')):
            page.insert_text((x, 265), label, fontsize=8)
        for x, value in zip(summary_x, ('1000.00', '1', '1', '100', '50', '950.00')):
            page.insert_text((x, 280), value, fontsize=8)
        document.saveIncr()
    result = extract_local_statement(path, allow_ocr=False, strategy=strategy)
    assert result['accepted'], result['reasons']


@pytest.mark.parametrize('strategy', ('existing', 'text-tables', 'header-geometry', 'pymupdf'))
def test_damaged_summary_amount_cannot_be_ignored_when_rows_reconcile(tmp_path, strategy):
    path = _statement(tmp_path / 'damaged-summary.pdf')
    with fitz.open(path) as document:
        page = document[0]
        page.insert_text((25, 250), 'STATEMENTSUMMARY :-', fontsize=8)
        for x, label, value in zip((25, 160, 220, 280, 355, 430),
                                  ('OpeningBalance', 'DrCount', 'CrCount', 'Debits', 'Credits', 'ClosingBal'),
                                  ('100O.00', '1', '1', '100.00', '50.00', '950.00')):
            page.insert_text((x, 265), label, fontsize=8)
            page.insert_text((x, 280), value, fontsize=8)
        document.saveIncr()
    result = extract_local_statement(path, allow_ocr=False, strategy=strategy)
    assert not result['accepted']
    assert 'unresolved_printed_summary' in result['reasons']


@pytest.mark.parametrize('value', ('DR', 'CR', '₹DR', '₹CR', '$DR', '$CR'))
def test_currency_marker_without_digits_is_not_a_money_value(value):
    """Guard/preflight tokens must not make the shared parser index empty text."""
    assert parse_money(value) is None


@pytest.mark.parametrize('strategy', ('existing', 'text-tables', 'header-geometry', 'pymupdf'))
def test_empty_source_narration_is_preserved_without_losing_transaction(tmp_path, strategy):
    from accounting.local_contract import _valid_local_candidate
    result = extract_local_statement(_statement(tmp_path / 'blank.pdf', description=''),
                                     allow_ocr=False, strategy=strategy)
    assert _valid_local_candidate(result), result['reasons']
    assert len(result['transactions']) == 2
    row = result['transactions'][0]
    assert row['description'] == '' and row['source_blank_fields'] == ['description']
    assert row['amount'] == Decimal('100') and row['balance'] == Decimal('900')
    assert row['source_rects'][0]['page'] == 1
    assert result['transactions'][1]['description'] == 'Refund received'
    assert 'source_blank_fields' not in result['transactions'][1]


@pytest.mark.parametrize('mutation', ['missing_column', 'damaged_text', 'amount', 'balance', 'ocr_empty'])
def test_blank_narration_does_not_excuse_missing_columns_or_invalid_financial_cells(mutation):
    from accounting.local_statement import _finish_fragment
    def words(text):
        return [{'text': text, 'x0': 0, 'x1': 10, 'top': 10, 'bottom': 20}]
    cells = {'description': [], 'debit': words('23.60'), 'credit': [], 'balance': words('23010.58 CR')}
    if mutation == 'missing_column':
        del cells['description']
    elif mutation == 'damaged_text':
        cells['description'] = words('\ufffd')
    elif mutation != 'ocr_empty':
        cells['debit' if mutation == 'amount' else 'balance'] = words('unreadable')
    row, issue = _finish_fragment({'cells': cells, 'mode': 'split', 'date': '31/10/2025', 'scanned': mutation == 'ocr_empty'})
    assert row is None and issue
