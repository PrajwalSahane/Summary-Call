"""Regression tests for the 2026-12-12 production-readiness bug fixes (BF-01..BF-16)."""
import io
from decimal import Decimal

import pytest
from openpyxl import Workbook

from accounting.imports import ImportProblem, bank_import, iso_date
from accounting.statement_fields import date_order, detect_day_first, parse_date
from accounting.statement_metadata import clean_text_metadata, record_metadata


@pytest.mark.parametrize('text', ['Apr 1, 2026', 'April 1, 2026', '1st Apr 2026', '01-Apr-26', '1 April 2026'])
def test_named_and_ordinal_dates(text):
    assert parse_date(text) == '01/04/2026'
    assert iso_date(text) == '2026-04-01'


def test_ordinals_and_timestamps():
    assert parse_date('2nd May 2026') == '02/05/2026' and parse_date('21st Jul 2026') == '21/07/2026'
    assert iso_date('2026-04-01T10:11:12') == '2026-04-01'
    assert iso_date('01/04/2026 10:30') == '2026-04-01'
    assert iso_date(46113) == '2026-04-01'
    with pytest.raises(ImportProblem):
        iso_date('46113')  # numeric text is never treated as an Excel serial


def test_month_first_needs_whole_document_proof():
    assert detect_day_first(['01/04/2026', '12/04/2026']) is True
    assert detect_day_first(['04/05/2026', '04/28/2026']) is False
    assert detect_day_first(['13/04/2026', '04/28/2026']) is True  # conflicting -> strict default
    with date_order(False):
        assert parse_date('04/05/2026') == '05/04/2026'
    assert parse_date('04/05/2026') == '04/05/2026'


def test_adjacent_label_trimmed_and_text_identity_forgiving():
    assert clean_text_metadata('account_holder', 'PRAJWAL TRADERS Branch') == 'PRAJWAL TRADERS'
    assert clean_text_metadata('account_holder', 'ACME LTD IFSC Code: X1') == 'ACME LTD'
    assert clean_text_metadata('account_number', '1234 Branch') == '1234 Branch'
    meta = {'summary': {}, 'account_holder': 'PRAJWAL TRADERS', 'account_number': '123456789012', 'currency': 'INR'}
    record_metadata(meta, 'account_holder', 'Prajwal Traders Branch')
    assert not meta.get('conflicts')
    record_metadata(meta, 'account_number', '123456789013')
    record_metadata(meta, 'currency', 'USD')
    assert {c['field'] for c in meta['conflicts']} == {'account_number', 'currency'}


def test_config_learn_skipped_for_metadata_only_failures():
    from accounting.config_extraction import layout_cannot_help
    assert layout_cannot_help({'transactions': [{}], 'reasons': ['conflicting_statement_metadata']})
    assert not layout_cannot_help({'transactions': [{}], 'reasons': ['no_transactions']})
    assert not layout_cannot_help({'transactions': [], 'reasons': ['missing_account_number']})


def _csv(text, encoding='utf-8'):
    return bank_import(text.encode(encoding), 'statement.csv')


def test_hdfc_headers_pipe_and_utf16():
    hdfc = 'Tran Date,Narration,Chq./Ref.No.,Value Dt,Withdrawal Amt.,Deposit Amt.,Closing Balance\n01/04/26,Rent,R1,01/04/26,100.00,,900.00\n02/04/26,Client,R2,02/04/26,,200.00,1100.00\n'
    result = _csv(hdfc)
    assert [t['Type'] for t in result['transactions']] == ['Withdrawal', 'Deposit']
    pipe = 'Date|Narration|Debit|Credit|Balance\n01/04/2026|Rent|100||900\n02/04/2026|Client||200|1100\n'
    assert len(_csv(pipe)['transactions']) == 2
    assert len(_csv(pipe, 'utf-16')['transactions']) == 2


def test_signed_amount_suffix_and_currency_prefix():
    signed = 'Date,Narration,Amount,Balance\n01/04/2026,Rent,-100.00,900.00\n02/04/2026,Client,200.00,1100.00\n'
    assert [t['Type'] for t in _csv(signed)['transactions']] == ['Withdrawal', 'Deposit']
    suffix = 'Date,Narration,Amount,Balance\n01/04/2026,Rent,Rs. 100.00 Dr,900.00\n02/04/2026,Client,"Rs. 1,200.00 Cr",2100.00\n'
    rows = _csv(suffix)['transactions']
    assert [t['Type'] for t in rows] == ['Withdrawal', 'Deposit'] and rows[1]['Amount'] == Decimal('1200.00')
    with pytest.raises(ImportProblem, match='direction'):
        _csv('Date,Narration,Amount\n01/04/2026,Client,100\n')  # unsigned column is still never guessed


def test_opening_row_continuation_and_precision_kept_strict():
    text = ('Date,Narration,Debit,Credit,Balance\n01/04/2026,Opening Balance,,,1000.00\n'
            '01/04/2026,Rent,100.00,,900.00\n,CONTD: REF 99,,,\n02/04/2026,Client,,200.00,1100.00\n')
    result = _csv(text)
    assert len(result['transactions']) == 2 and result['transactions'][0]['Description'] == 'Rent CONTD: REF 99'
    assert result['validation_report']['extracted_summary']['opening_balance'] == Decimal('1000.00')
    with pytest.raises(ImportProblem, match='Invalid amount: 1.005'):
        _csv('Date,Narration,Debit,Credit,Balance\n01/04/2026,Rent,1.005,,8.995\n')


def test_newest_first_same_day_keeps_balance_chain():
    text = ('Date,Narration,Debit,Credit,Balance\n02/04/2026,C,30.00,,840.00\n02/04/2026,B,20.00,,870.00\n'
            '01/04/2026,A,10.00,,890.00\n')
    result = _csv(text)
    assert [t['Description'] for t in result['transactions']] == ['A', 'B', 'C']
    assert result['validation_report']['transaction_order'] == 'reversed_physical'
    assert result['validation_report']['status'] != 'FAILED'


def test_month_first_csv_column():
    text = 'Date,Narration,Debit,Credit,Balance\n04/05/2026,A,10.00,,90.00\n04/28/2026,B,10.00,,80.00\n'
    assert [t['Date'] for t in _csv(text)['transactions']] == ['2026-04-05', '2026-04-28']


def test_xlsx_late_header_serial_dates_and_clean_review():
    wb = Workbook(); ws = wb.active
    for _ in range(60):
        ws.append(['Bank statement notes'])
    ws.append(['Date', 'Narration', 'Debit', 'Credit', 'Balance'])
    ws.append([46113, 'Rent', 100, None, 900]); ws.append([46114, 'Client', None, 200, 1100])
    data = io.BytesIO(); wb.save(data)
    result = bank_import(data.getvalue(), 'statement.xlsx')
    assert [t['Date'] for t in result['transactions']] == ['2026-04-01', '2026-04-02']
    from accounting.extraction_review import refresh
    report = result['validation_report']
    review = refresh(report)
    assert not [i for i in report['review']['issues'] if i['reason'] in ('summary_not_found', 'legacy_evidence_unknown')]


def test_per_page_order_normalisation_is_zero_tolerance():
    from accounting.local_statement import _per_page_order
    def row(page, amount, balance):
        return {'page_number': page, 'amount': Decimal(amount), 'direction': 'Withdrawal', 'balance': Decimal(balance)}
    page1 = [row(1, '10', '970'), row(1, '10', '980'), row(1, '10', '990')]  # newest-first
    page2 = [row(2, '10', '960'), row(2, '10', '950')]                        # oldest-first
    summary = {'opening_balance': Decimal('1000'), 'closing_balance': Decimal('950')}
    fixed = _per_page_order(page1 + page2, summary)
    assert [r['balance'] for r in fixed] == [Decimal(x) for x in ('990', '980', '970', '960', '950')]
    assert _per_page_order(page1 + page2, {**summary, 'closing_balance': Decimal('950.01')}) is None


def test_config_evidence_sees_split_named_dates():
    """Case 7: PyMuPDF splits "Apr 1, 2026" into 3 words; header detection must still see a dated row."""
    from accounting.statement_hints import financial_line, row_has_date
    def w(text, x0):
        return {'text': text, 'x0': x0, 'x1': x0 + 4 * len(text), 'top': 100, 'bottom': 108}
    named = [w('Apr', 40), w('1,', 56), w('2026', 66), w('Rent', 120), w('1,250.00', 400), w('8,750.00', 480)]
    ordinal = [w('1st', 40), w('Apr', 56), w('2026', 72), w('Rent', 120), w('1,250.00', 400)]
    assert row_has_date(named) and financial_line(named)
    assert row_has_date(ordinal) and financial_line(ordinal)
    far_apart = [w('Apr', 40), w('1,', 200), w('2026', 400), w('1,250.00', 480)]
    assert not row_has_date(far_apart)
    assert not financial_line([w('Rent', 40), w('1,250.00', 400)])



# ---- Round 3: dynamic Indian-bank layout fixes (no bank-specific rules) ----

def _w(text, x0, top, size=7):
    return {'text': text, 'x0': x0, 'x1': x0 + size * 0.55 * len(text), 'top': top, 'bottom': top + size}


def test_parenthesized_direction_suffix_money():
    from accounting.statement_fields import MONEY_TOKEN, parse_amount, parse_money
    assert parse_money('12,345.00(Dr)') == Decimal('-12345.00')
    assert parse_money('12,345.00(Cr)') == Decimal('12345.00')
    assert parse_money('100.00(Dr') is None  # unbalanced parenthesis is never guessed
    assert MONEY_TOKEN.fullmatch('1,23,456.78(Cr)')
    assert parse_amount('563.65(Dr)', signed=True) == (Decimal('563.65'), 'Withdrawal')
    assert parse_date('01-Apr-26') == '01/04/2026'


def test_tight_header_never_absorbs_first_transaction_row():
    from accounting.statement_fields import lines
    from accounting.statement_layout import _header_words
    header = [_w('Date', 40, 100), _w('Narration', 90, 100), _w('Withdrawal', 300, 100), _w('Amt.', 345, 100), _w('Balance', 500, 100)]
    body = [_w('01/04/26', 40, 109), _w('UPI/123/SHOP', 90, 109), _w('735.20', 320, 109), _w('124,264.80', 500, 109)]
    wrapped = [_w('(INR)', 500, 108.5)]
    grouped = lines(header + body)
    assert [w['text'] for w in _header_words(grouped, 0)] == [w['text'] for w in header]
    grouped = lines(header + wrapped)
    assert '(INR)' in [w['text'] for w in _header_words(grouped, 0)]


def test_compound_reference_label_and_date_column_preference():
    from accounting.statement_layout import _field_spans, _resolve_columns, auxiliary_heading
    words = [_w(t, x, 100) for t, x in (('Txn', 38), ('Date', 53), ('Value', 88), ('Date', 109), ('Description', 140),
                                         ('Ref', 280), ('No./Cheque', 294), ('No.', 336), ('Debit', 402), ('Credit', 464), ('Balance', 527))]
    fields, chosen, ambiguous = _field_spans(words)
    assert not ambiguous and {'date', 'value_date', 'reference', 'debit', 'credit', 'balance'} <= fields.keys()
    resolved, mode = _resolve_columns(fields)
    assert resolved['date'] == fields['date'] and mode == 'split'  # transaction date wins over value date
    only_value = {k: v for k, v in fields.items() if k != 'date'}
    assert _resolve_columns(only_value)[0]['date'] == fields['value_date']
    assert auxiliary_heading('Init. Br') and auxiliary_heading('S No.')


def test_summary_lines_with_dates_and_transaction_totals():
    from accounting.local_statement import _summary_line
    columns = {'date': (0, 80), 'description': (80, 300), 'debit': (300, 400), 'credit': (400, 480), 'balance': (480, 595)}
    words = [_w(t, x, 300) for t, x in (('Closing', 40), ('Balance', 70), ('as', 100), ('on', 110), ('30', 122), ('Apr', 134), ('2026:', 150), ('188,456.80', 180))]
    kind, label = _summary_line(words, columns)
    assert kind == 'balance' and label.startswith('closing balance as on 30 apr 2026')
    total = [_w('TRANSACTION', 130, 300), _w('TOTAL', 190, 300), _w('4,932.58', 350, 300), _w('110,155.30', 420, 300)]
    assert _summary_line(total, columns)[0] == 'total'
    carried = [_w('CARRIED', 130, 300), _w('FORWARD', 175, 300), _w('180,222.72', 500, 300)]
    assert _summary_line(carried, columns)[0] == 'balance'


def test_shared_split_date_detection():
    from accounting.statement_fields import row_has_date
    assert row_has_date([_w('1', 40, 10), _w('Apr', 46, 10), _w('2026', 62, 10)])
    assert not row_has_date([_w('Opening', 40, 10), _w('Balance:', 80, 10), _w('25,000.00', 130, 10)])


def test_config_learn_dedupes_already_tried_configs():
    from accounting.config_extraction import _retry_feedback, canonical_config
    from accounting.statement_config import default_config
    lines_cfg, text_cfg = canonical_config(default_config('lines')), canonical_config(default_config('text'))
    assert lines_cfg != text_cfg and canonical_config(default_config('text')) == text_cfg
    feedback = _retry_feedback(['no_transactions'], {lines_cfg, text_cfg})
    assert feedback[0] == 'no_transactions' and sum(f.startswith('already_tried_config_failed') for f in feedback) == 2


# --- Round 5: date-qualified balances and repeated running totals -----------------------------------------

def _evidence(pages):
    """Minimal source evidence: one list of printed lines per page, words laid out left to right."""
    import re as _re
    words_by_page, summaries = [], []
    for number, page_lines in enumerate(pages, 1):
        words, index = [], 0
        for row, text in enumerate(page_lines):
            x = 10.0
            ids = []
            for token in text.split():
                width = 6.0 * len(token)
                words.append({'id': f'p{number}w{index}', 'text': token, 'x0': x, 'x1': x + width,
                              'top': 20.0 * row, 'bottom': 20.0 * row + 10, '_page': number})
                ids.append(f'p{number}w{index}')
                index += 1
                x += width + 8
            if (_re.search(r'opening|closing|ending|total|brought|carried', text, _re.I)
                    and not _re.match(r'\d', text) and _re.search(r'\d[,.]\d', text)):
                summaries.append({'region_id': f'p{number}s{row}', 'page': number, 'word_ids': ids})
        words_by_page.append({'page': number, 'width': 600.0, 'height': 800.0, 'words': words})
    return {'source_sha256': 'x' * 64, 'pages': words_by_page, 'headers': [], 'summaries': summaries}


def _claim(evidence, label_prefix, field, scope='document'):
    from accounting.statement_hints import document_cells, summary_cells
    pairs = summary_cells(evidence, evidence['summaries']) + document_cells(evidence)
    pair = next(p for p in pairs if p['label'].startswith(label_prefix))
    return {'layouts': [], 'unresolved': [], 'summaries': [
        {'field': field, 'scope': scope, 'label_ids': pair['label_ids'], 'value_ids': pair['value_ids']}]}


_SBI_LIKE = [[
    'Balance as on 1 Apr 2026: 48,250.75',
    '01/04/2026 UPI TRANSFER 185.48 48,065.27',
    '30/04/2026 NEFT CREDIT 140,391.53 188,456.80',
    'Closing Balance as on 30 Apr 2026: 188,456.80']]


def test_date_qualified_balance_labels_keep_the_date_in_the_label():
    from accounting.statement_hints import document_cells, summary_cells, validated_hints
    evidence = _evidence(_SBI_LIKE)
    pairs = {p['label']: p['value'] for p in summary_cells(evidence, evidence['summaries']) + document_cells(evidence)}
    assert pairs['Balance as on 1 Apr 2026'] == '48,250.75'
    assert pairs['Closing Balance as on 30 Apr 2026'] == '188,456.80'
    assert not any(value in ('1', '30') for value in pairs.values())
    opening = _claim(evidence, 'Balance as on', 'opening_balance')
    closing = _claim(evidence, 'Closing Balance as on', 'closing_balance')
    result = validated_hints(evidence, [opening, closing])
    assert {s['field']: s['value'] for s in result['summaries']} == {'opening_balance': '48250.75', 'closing_balance': '188456.80'}


def test_date_qualified_balance_must_agree_with_its_position_in_the_period():
    from accounting.statement_hints import validated_hints
    evidence = _evidence(_SBI_LIKE)
    # A bare "Balance as on <start of period>" can never be the closing balance...
    with pytest.raises(ValueError, match='contradicts_balance_date'):
        validated_hints(evidence, [_claim(evidence, 'Balance as on', 'closing_balance')])
    # ...nor can an explicit "Closing" label be bound as the opening balance (and vice versa).
    with pytest.raises(ValueError, match='contradicts_summary_label'):
        validated_hints(evidence, [_claim(evidence, 'Closing Balance as on', 'opening_balance')])
    swapped = _evidence([[_SBI_LIKE[0][0].replace('Balance as on 1 Apr 2026', 'Balance as on 30 Apr 2026'), *_SBI_LIKE[0][1:3]]])
    with pytest.raises(ValueError, match='contradicts_balance_date'):
        validated_hints(swapped, [_claim(swapped, 'Balance as on', 'opening_balance')])


_AXIS_LIKE = [
    ['OPENING BALANCE 75,000.00',
     '01/04/2026 UPI A 100.00 74,900.00',
     'TRANSACTION TOTAL 4,932.58 110,155.30',
     'CARRIED FORWARD 180,222.72'],
    ['02/04/2026 UPI B 50.00 74,850.00',
     'TRANSACTION TOTAL 9,327.60 193,483.90',
     'CLOSING BALANCE 259,156.30']]


def test_repeated_running_totals_are_never_document_totals():
    from accounting.statement_guidance import compact_packet
    from accounting.statement_hints import intermediate_summary_ids, summary_context, validated_hints
    evidence = _evidence(_AXIS_LIKE)
    hidden = intermediate_summary_ids(evidence)
    texts = {w['id']: w['text'] for page in evidence['pages'] for w in page['words']}
    assert {texts[i] for i in hidden} >= {'4,932.58', '9,327.60', '110,155.30', '193,483.90'}
    packet, _ = compact_packet(summary_context(evidence), include_layouts=False)
    labels = {pairs[0]['label'] for pairs in packet['documents'].values()}
    assert 'TRANSACTION TOTAL' not in labels and {'OPENING BALANCE', 'CLOSING BALANCE'} <= labels
    # A model (or hostile response) that still binds a running total as a document total is rejected.
    with pytest.raises(ValueError, match='intermediate_summary_is_not_document_total'):
        validated_hints(evidence, [_claim(evidence, 'TRANSACTION TOTAL', 'total_debits')])
    good = validated_hints(summary_context(evidence), [_claim(evidence, 'OPENING BALANCE', 'opening_balance'),
                                                       _claim(evidence, 'CLOSING BALANCE', 'closing_balance')])
    assert {s['field'] for s in good['summaries']} == {'opening_balance', 'closing_balance'}


def test_statement_wide_totals_are_still_summaries_and_mismatches_still_hold():
    from decimal import Decimal
    from accounting.local_statement import _summary_checks
    from accounting.statement_hints import intermediate_summary_ids, validated_hints
    # One total printed once, or repeated unchanged (cover + footer), is statement-wide.
    once = _evidence([['Total Debits 5,000.00 Total Credits 7,000.00',
                       '01/04/2026 UPI A 100.00 900.00']])
    repeated = _evidence([['Total Debits 5,000.00', '01/04/2026 UPI A 100.00 900.00'], ['Total Debits 5,000.00']])
    assert not intermediate_summary_ids(once) and not intermediate_summary_ids(repeated)
    with pytest.raises(ValueError, match='uninterpreted_summary_value'):  # an unclaimed printed total still fails
        validated_hints(once, [_claim(once, 'Total Debits', 'total_debits')])
    bound = validated_hints(once, [_claim(once, 'Total Debits', 'total_debits'), _claim(once, 'Total Credits', 'total_credits')])
    assert {s['field']: s['value'] for s in bound['summaries']} == {'total_debits': '5000.00', 'total_credits': '7000.00'}
    # A claimed statement total that disagrees with the rows is still a zero-tolerance mismatch.
    rows = [{'amount': Decimal('100.00'), 'direction': 'Withdrawal', 'balance': Decimal('900.00'),
             'date': '01/04/2026', 'description': 'UPI A'}]
    bad = _summary_checks(rows, {'opening_balance': Decimal('1000.00'), 'closing_balance': Decimal('900.00'),
                                 'total_debits': Decimal('5000.00'), 'total_credits': Decimal('0.00')})
    ok = _summary_checks(rows, {'opening_balance': Decimal('1000.00'), 'closing_balance': Decimal('900.00'),
                                'total_debits': Decimal('100.00'), 'total_credits': Decimal('0.00')})
    assert 'printed_summary_mismatch' in bad and 'printed_summary_mismatch' not in ok


def test_summary_phase_ignores_a_disclosure_label_on_plain_non_summary_pairs_only():
    from accounting.statement_guidance import bind_compact, compact_packet
    from accounting.statement_hints import summary_context
    evidence = summary_context(_evidence([['Address 12', *_SBI_LIKE[0]]]))
    packet, contract = compact_packet(evidence, include_layouts=False)
    packet['phase'] = 'summary'
    answer = {'layouts': {}, 'documents': {}}
    for key, pairs in packet['documents'].items():
        label = pairs[0]['label']
        answer['documents'][key] = (
            {'field': 'disclosure', 'scope': 'page', 'value_pieces': None} if label == 'Address'
            else {'field': 'opening_balance', 'scope': 'document', 'value_pieces': None} if label.startswith('Balance as on')
            else {'field': 'closing_balance', 'scope': 'document', 'value_pieces': None})
    bound = bind_compact(evidence, packet, contract.model_validate(answer).model_dump())
    assert {s['field'] for s in bound['summaries']} == {'opening_balance', 'closing_balance'}
    # The same "disclosure" answer on a real summary line (inside a summary region) is still rejected.
    for key, pairs in packet['documents'].items():
        if pairs[0]['label'].startswith('Closing Balance'):
            answer['documents'][key] = {'field': 'disclosure', 'scope': 'page', 'value_pieces': None}
    with pytest.raises(ValueError, match='invalid_disclosure_evidence'):
        bind_compact(evidence, packet, contract.model_validate(answer).model_dump())

