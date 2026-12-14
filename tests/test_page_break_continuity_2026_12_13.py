"""Page-break continuity, stable column geometry and guidance budget (2026-12-13).

All fixtures are synthetic and bank-neutral; they exercise layout mechanisms only.
"""
import fitz

from accounting.local_statement import extract_local_statement
from accounting.statement_fields import lines
from accounting.statement_hints import carried_balance_line, pagination_span, regions
from accounting.statement_layout import _body_line, header_layout

HEAD = (('Date', 40), ('Narration', 100), ('Chq./Ref.No.', 262), ('Debit', 360), ('Credit', 440), ('Balance', 520))


def _w(text, x0, top, size=7.0):
    return {'text': text, 'x0': float(x0), 'x1': float(x0 + len(text) * size * .5), 'top': float(top), 'bottom': float(top + size)}


def _line(page, y, cells):
    for x, text in cells:
        if text:
            page.insert_text((x, y), text, fontsize=7)


def _header(page, y=60):
    _line(page, y, tuple((x, t) for t, x in HEAD))


def _row(page, y, date, narration, ref, debit, credit, balance):
    _line(page, y, ((40, date), (100, narration), (262, ref), (360, debit), (440, credit), (520, balance)))


def test_body_line_recognises_carried_balance_amount():
    assert _body_line([_w('B/F', 100, 54), _w('856,617.98', 524, 54)])
    assert carried_balance_line([_w('B/F', 100, 54), _w('856,617.98', 524, 54)])
    assert not carried_balance_line([_w('01/04/26', 40, 54), _w('B/F', 100, 54), _w('1.00', 524, 54)])


def test_spilled_narration_under_header_does_not_redefine_columns():
    words = [_w(t, x, 40) for t, x in HEAD]
    words += [_w('498716803224/CARD', 100, 49.5), _w('XX40898', 175, 49.5)]
    words += [_w('NOTE:', 100, 59), _w('PROCESSED', 125, 59)]
    for i in range(4):
        y = 70 + i * 10
        words += [_w(f'0{i + 1}/04/26', 40, y), _w('UPI/PAYMENT', 100, y), _w('TO', 150, y),
                  _w('123456', 262, y), _w('10.00', 360, y), _w('1,000.00', 520, y)]
    layout = header_layout(words, 595)
    assert layout is not None
    left, right = layout['columns']['description']
    assert left <= 100 and right >= 160
    assert layout['top'] < 49.5


def test_gutter_boundary_keeps_long_narration_out_of_reference():
    words = [_w(t, x, 40) for t, x in HEAD]
    narrations = (('ATM', 'WDL/MUMBAI', 'ANDHERI', 'EAST/@200-221'), ('UPI/ZOMATO/ORDER', 'DINNER'),
                  ('NEFT', 'CR-ACME-PVT-LTD-SALARY', 'BATCH'), ('IMPS', 'RENT', 'PAYMENT', 'KUMAR', 'APRIL'), ('ACH', 'DIVIDEND'))
    for i, parts in enumerate(narrations):
        y = 55 + i * 10
        words += [_w(f'0{i + 1}/04/26', 40, y)]
        x = 100
        for part in parts:
            words.append(_w(part, x, y))
            x = words[-1]['x1'] + 2.5
        words += [_w('55146920', 262, y), _w('10.00', 360, y), _w('1,000.00', 520, y)]
    layout = header_layout(words, 595)
    desc, ref = layout['columns']['description'], layout['columns'][next(k for k in layout['columns'] if k not in ('date', 'description', 'debit', 'credit', 'balance'))]
    narration_end = max(w['x1'] for w in words if 100 <= w['x0'] < 262 and w['top'] > 50)
    assert desc[1] >= narration_end and ref[0] <= 262
    assert desc[0] <= 100


def test_pagination_inside_footer_sentence_is_isolated():
    row = [_w('Page', 38, 800), _w('9', 55, 800), _w('of', 60, 800), _w('100', 68, 800),
           _w('This', 300, 800), _w('is', 313, 800), _w('generated', 320, 800)]
    assert pagination_span(row) == (0, 4)
    assert pagination_span([_w('Page', 38, 800), _w('Total', 60, 800)]) is None


def test_region_detection_skips_brought_forward_line():
    words = [_w(t, x, 40) for t, x in HEAD]
    words += [_w('B/F', 100, 50), _w('856,617.98', 524, 50)]
    words += [_w('04/04/26', 40, 61), _w('NACH', 100, 61), _w('715.19', 383, 61), _w('855,902.79', 524, 61)]
    for i, w in enumerate(words):
        w['id'] = i
    found = regions(words, 595, 2)
    assert found and {w['text'] for w in words if w['id'] in found[0]['header_ids']} >= {'Date', 'Narration', 'Balance'}


def _two_page(tmp_path, name, second):
    path = tmp_path / name
    with fitz.open() as document:
        page = document.new_page(width=595, height=842)
        _line(page, 30, ((40, 'Statement period 01/04/2026 to 30/04/2026'),))
        _header(page)
        _row(page, 75, '01/04/26', 'SALARY CREDIT', '111111', '', '1,000.00', '1,000.00')
        _row(page, 85, '02/04/26', 'ATM WDL/MUMBAI', '222222', '100.00', '', '900.00')
        second(page, document)
        document.save(path)
    return extract_local_statement(path, allow_ocr=False)


def test_headerless_page_top_narration_joins_previous_row(tmp_path):
    def second(_page, document):
        page = document.new_page(width=595, height=842)
        _line(page, 45, ((100, 'CARD XX4089 NOTE'),))
        _row(page, 55, '03/04/26', 'UPI/ZOMATO', '333333', '50.00', '', '850.00')
        _row(page, 65, '04/04/26', 'NEFT CR', '444444', '', '25.00', '875.00')
    result = _two_page(tmp_path, 'headerless.pdf', second)
    assert 'unowned_continuation_text' not in result['reasons']
    assert 'CARD XX4089 NOTE' in ' '.join(result['transactions'][1]['description'].split())
    assert [str(t['balance']) for t in result['transactions']] == ['1000.00', '900.00', '850.00', '875.00']


def test_detached_text_on_headerless_page_stays_unowned(tmp_path):
    def second(_page, document):
        page = document.new_page(width=595, height=842)
        _line(page, 30, ((100, 'Activity continued'),))
        _row(page, 70, '03/04/26', 'UPI/ZOMATO', '333333', '50.00', '', '850.00')
        _row(page, 80, '04/04/26', 'NEFT CR', '444444', '', '25.00', '875.00')
    result = _two_page(tmp_path, 'detached.pdf', second)
    assert 'Activity continued' not in result['transactions'][1]['description']


def test_repeated_header_page_with_top_spill_keeps_columns(tmp_path):
    def second(_page, document):
        page = document.new_page(width=595, height=842)
        _header(page, 40)
        _line(page, 49.5, ((100, '498716803224/CARD XX40898'),))
        _line(page, 59, ((100, 'NOTE: PROCESSED'),))
        _row(page, 70, '03/04/26', 'UPI/ZOMATO', '333333', '50.00', '', '850.00')
        _row(page, 80, '04/04/26', 'NEFT CR', '444444', '', '25.00', '875.00')
    result = _two_page(tmp_path, 'spill.pdf', second)
    descriptions = [' '.join(t['description'].split()) for t in result['transactions']]
    assert 'unresolved_table_content' not in result['reasons']
    assert '498716803224/CARD XX40898' in descriptions[1]
    assert descriptions[2] == 'UPI/ZOMATO' and descriptions[3] == 'NEFT CR'


def test_mid_row_split_completes_from_next_page(tmp_path):
    def second(page, document):
        _line(page, 95, ((40, '03/04/26'), (100, 'UPI/ZOMATO ONLINE')))
        page = document.new_page(width=595, height=842)
        _header(page, 40)
        _line(page, 52, ((100, 'ORDER/zomato'), (262, '333333'), (360, '50.00'), (520, '850.00')))
        _row(page, 65, '04/04/26', 'NEFT CR', '444444', '', '25.00', '875.00')
    result = _two_page(tmp_path, 'midrow.pdf', second)
    assert 'ambiguous_financial_row' not in result['reasons']
    assert len(result['transactions']) == 4
    third = result['transactions'][2]
    assert str(third['amount']) == '50.00' and str(third['balance']) == '850.00'
    assert 'ORDER/zomato' in third['description']



def test_narration_folio_number_is_not_pagination():
    assert pagination_span([_w('INFOSYS', 100, 300), _w('FOLIO', 150, 300), _w('32835', 175, 300)]) is None
    assert pagination_span([_w('Folio', 38, 800), _w('3', 60, 800), _w('/', 66, 800), _w('7', 70, 800),
                            _w('Disclaimer', 300, 800)]) == (0, 4)
