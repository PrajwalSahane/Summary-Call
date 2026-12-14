from decimal import Decimal

import fitz
import pytest

from accounting.local_statement import extract_local_statement


SOURCE_ROWS = (
    {'date': '01/04/2026', 'description': 'Invoice settlement', 'reference': 'UTR001',
     'debit': '100.00', 'credit': '', 'amount': '-100.00', 'direction': 'Dr', 'balance': '900.00'},
    {'date': '02/04/2026', 'description': 'Refund received', 'reference': 'UTR002',
     'debit': '', 'credit': '50.00', 'amount': '+50.00', 'direction': 'Cr', 'balance': '950.00'},
    {'date': '02/04/2026', 'description': 'Service charge', 'reference': 'UTR003',
     'debit': '25.00', 'credit': '', 'amount': '-25.00', 'direction': 'Dr', 'balance': '925.00'},
    {'date': '04/04/2026', 'description': 'Client receipt', 'reference': 'UTR004',
     'debit': '', 'credit': '125.00', 'amount': '+125.00', 'direction': 'Cr', 'balance': '1050.00'},
)


def _word_width(text, size=9):
    return max(7, len(str(text)) * size * .52)


def _put(page, x, y, text, *, size=9, align='left'):
    text = str(text)
    width = _word_width(text, size)
    if align == 'right':
        x -= width
    elif align == 'center':
        x -= width / 2
    page.insert_text((x, y), text, fontsize=size)
    return width


def _case(name, *, mode='split', ruled=False, wrapped=False, margin=25,
          align='right', reordered=False, multiline=False):
    labels = {
        'date': 'Date', 'description': 'Narration', 'reference': 'Reference',
        'debit': 'Debit', 'credit': 'Credit', 'balance': 'Balance',
        'amount': 'Signed Amount' if mode == 'signed' else 'Amount',
        'direction': 'Dr/Cr',
    }
    fields = ['date', 'description', 'reference']
    fields += ['debit', 'credit'] if mode == 'split' else ['amount']
    if mode == 'amount_direction':
        fields.insert(-1, 'direction')
    fields.append('balance')
    if reordered:
        order = ['balance', 'reference', 'date', 'description']
        order += ['credit', 'debit'] if mode == 'split' else (['direction', 'amount'] if mode == 'amount_direction' else ['amount'])
        fields = order
    widths = {'date': 86, 'description': 190, 'reference': 100,
              'debit': 105, 'credit': 105, 'amount': 120,
              'direction': 65, 'balance': 120}
    x = margin
    columns = {}
    for field in fields:
        columns[field] = (x, x + widths[field])
        x += widths[field]
    page_width = x + margin
    return {'name': name, 'mode': mode, 'ruled': ruled, 'wrapped': wrapped,
            'align': align, 'multiline': multiline, 'fields': fields,
            'labels': labels, 'columns': columns, 'width': page_width,
            'height': 180 + len(SOURCE_ROWS) * (44 if multiline else 30)}


def _cases():
    cases = []
    number = 0
    for mode in ('split', 'amount_direction', 'signed'):
        for ruled in (False, True):
            for align in ('left', 'center', 'right'):
                number += 1
                cases.append(_case(f'{number:02d}-{mode}-{"ruled" if ruled else "borderless"}-{align}',
                                   mode=mode, ruled=ruled, align=align, margin=20 + number * 3))
    cases.extend((
        _case('25-wrapped-borderless', mode='split', wrapped=True, margin=70, multiline=True),
        _case('26-wrapped-ruled', mode='split', ruled=True, wrapped=True, margin=45),
        _case('27-reordered-borderless', mode='split', reordered=True, margin=80, align='right'),
        _case('28-reordered-ruled-multiline', mode='signed', reordered=True, ruled=True,
              margin=30, align='center', multiline=True),
        _case('29-wrapped-signed-ruled', mode='signed', ruled=True, wrapped=True, margin=55),
        _case('30-wrapped-signed-borderless', mode='signed', wrapped=True, margin=85, align='center'),
    ))
    return cases


def _render(path, case):
    page_width = case['width']
    with fitz.open() as document:
        page = document.new_page(width=page_width, height=case['height'])
        page.insert_text((case['columns']['date'][0], 30), 'Account Number: 123456789')
        header_top = 86
        header_bottom = 123 if not case['wrapped'] else 143
        for field in case['fields']:
            left, right = case['columns'][field]
            if case['wrapped']:
                first, second = {
                    'date': ('Transaction', 'Date'),
                    'description': ('Transaction', 'Details'),
                    'reference': ('Reference', 'Number'),
                    'debit': ('Withdrawal', 'Amount'),
                    'credit': ('Deposit', 'Amount'),
                    'amount': ('Transaction', 'Amount'),
                    'direction': ('Dr', 'Cr'),
                    'balance': ('Running', 'Balance'),
                }[field]
                _put(page, left + 3, 103, first, size=8)
                _put(page, left + 3, 116, second, size=8)
            else:
                _put(page, left + 3, 108, case['labels'][field], size=8)
        row_height = 44 if case['multiline'] else 30
        if case['ruled']:
            for field in case['fields']:
                left = case['columns'][field][0]
                page.draw_line((left, header_top), (left, header_bottom + row_height * len(SOURCE_ROWS)))
            page.draw_line((case['columns'][case['fields'][0]][0], header_top),
                           (case['columns'][case['fields'][-1]][1], header_top))
            page.draw_line((case['columns'][case['fields'][0]][0], header_bottom),
                           (case['columns'][case['fields'][-1]][1], header_bottom))
            for index in range(1, len(SOURCE_ROWS) + 1):
                y = header_bottom + row_height * index
                page.draw_line((case['columns'][case['fields'][0]][0], y),
                               (case['columns'][case['fields'][-1]][1], y))
            page.draw_line((case['columns'][case['fields'][-1]][1], header_top),
                           (case['columns'][case['fields'][-1]][1], header_bottom + row_height * len(SOURCE_ROWS)))
        for index, row in enumerate(SOURCE_ROWS):
            y = 145 + index * row_height
            for field in case['fields']:
                value = row[field]
                if field == 'description' and case['multiline']:
                    first, second = value.split(' ', 1)
                    _put(page, case['columns'][field][0] + 3, y, first)
                    _put(page, case['columns'][field][0] + 3, y + 13, second)
                    continue
                if not value:
                    continue
                left, right = case['columns'][field]
                x = left + 3 if field in ('date', 'description', 'reference', 'direction') else (left + right) / 2
                _put(page, x, y, value, align=case['align'] if field in ('debit', 'credit', 'amount', 'balance') else 'left')
        document.save(path)
    return path


def _gold_rows(case):
    expected = []
    for row in SOURCE_ROWS:
        direction = 'Withdrawal' if row['direction'] == 'Dr' else 'Deposit'
        amount = Decimal(row['debit'] or row['credit'] or row['amount'].lstrip('+-'))
        expected.append((row['date'], row['description'], row['reference'], amount, direction,
                         Decimal(row['balance'])))
    return expected


@pytest.mark.parametrize('case', _cases(), ids=lambda case: case['name'])
def test_dynamic_pdf_matrix_matches_source_gold(tmp_path, case):
    result = extract_local_statement(_render(tmp_path / f"{case['name']}.pdf", case), allow_ocr=False)

    assert result['accepted'], (case['name'], result['reasons'])
    actual = [(row['date'], ' '.join(row['description'].split()), row['reference_number'], row['amount'],
               row['direction'], row['balance']) for row in result['transactions']]
    assert actual == _gold_rows(case)
