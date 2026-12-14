import pytest

from accounting.statement_layout import header_layout


def _word(text, x, top, width=None):
    width = width or max(8, len(text) * 5.4)
    return {'text': text, 'x0': x, 'x1': x + width, 'top': top,
            'bottom': top + 9, 'confidence': 1}


def _case(name, labels, body_columns, *, mode='split', unknown=(), rows=2):
    """Build labelled native words from a layout description."""
    header = [_word(text, x, top) for text, x, top in labels]
    words = list(header)
    for row_index in range(rows):
        top = 145 + row_index * 30
        date = '01/04/2026' if row_index < 2 else '02/04/2026'
        words.append(_word(date, body_columns['date'] + 2, top))
        words.append(_word('Vendor' if row_index == 0 else 'Invoice', body_columns['description'], top))
        if mode == 'split':
            if row_index % 2:
                words.append(_word('250.00', body_columns['credit'], top))
            else:
                words.append(_word('100.00', body_columns['debit'], top))
        elif mode == 'amount_direction':
            amount = '100.00' if row_index == 0 else '250.00'
            words.append(_word(amount, body_columns['amount'], top))
            words.append(_word('Dr' if row_index == 0 else 'Cr', body_columns['direction'], top))
        else:
            words.append(_word('-100.00' if row_index == 0 else '+250.00', body_columns['amount'], top))
        words.append(_word('99,900.00' if row_index == 0 else '100,150.00', body_columns['balance'], top))
        for text, x in unknown:
            words.append(_word(text, x, top))
    return {'name': name, 'words': words, 'width': max(x for _, x in body_columns.items()) + 120,
            'expected': {'date', 'description', 'balance'} | ({'debit', 'credit'} if mode == 'split'
                        else {'amount'} | ({'direction'} if mode == 'amount_direction' else set())),
            'mode': mode, 'body_columns': body_columns}


def _standard_labels(columns, *, wrapped=False):
    labels = []
    for name, x in columns.items():
        text = {'date': 'Date', 'description': 'Description', 'debit': 'Debit',
                'credit': 'Credit', 'balance': 'Balance', 'amount': 'Amount',
                'direction': 'Dr/Cr'}[name]
        if wrapped and name in ('date', 'description', 'debit', 'credit', 'balance'):
            first, second = {
                'date': ('Transaction', 'Date'),
                'description': ('Transaction', 'Details'),
                'debit': ('Withdrawal', 'Amount'),
                'credit': ('Deposit', 'Amount'),
                'balance': ('Running', 'Balance'),
            }[name]
            labels.extend(((first, x, 96), (second, x, 110)))
        else:
            labels.append((text, x, 100))
    return labels


def _matrix_cases():
    cases = []
    for margin in (0, 65, 140):
        columns = {'date': 30 + margin, 'description': 145 + margin,
                   'debit': 535 + margin, 'credit': 650 + margin, 'balance': 790 + margin}
        cases.append(_case(f'split-margin-{margin}', _standard_labels(columns), columns))

    columns = {'date': 42, 'description': 155, 'debit': 485, 'credit': 640, 'balance': 825}
    cases.append(_case('wide-right-aligned-financial-columns', _standard_labels(columns), columns, rows=4))

    columns = {'date': 35, 'description': 155, 'debit': 420, 'credit': 428, 'balance': 560}
    cases.append(_case('adjacent-debit-credit-balance-headings', _standard_labels(columns), columns))

    columns = {'date': 36, 'description': 170, 'debit': 430, 'credit': 575, 'balance': 730}
    cases.append(_case('wrapped-compound-headings', _standard_labels(columns, wrapped=True), columns))

    columns = {'balance': 55, 'description': 205, 'date': 420, 'credit': 540, 'debit': 680}
    cases.append(_case('reordered-split-columns', _standard_labels(columns), columns))

    columns = {'date': 28, 'description': 150, 'amount': 520, 'direction': 650, 'balance': 780}
    cases.append(_case('amount-with-direction', _standard_labels(columns), columns, mode='amount_direction'))

    signed_columns = {'date': 28, 'description': 150, 'amount': 520, 'balance': 780}
    cases.append(_case('signed-amount', _standard_labels(signed_columns), signed_columns, mode='signed'))

    columns = {'date': 45, 'description': 165, 'debit': 500, 'credit': 620, 'balance': 800}
    cases.append(_case('unknown-channel-column', _standard_labels(columns), columns,
                       unknown=(('UPI', 330),)))

    columns = {'date': 25, 'description': 140, 'debit': 410, 'credit': 540, 'balance': 700}
    cases.append(_case('same-day-duplicate-anchors', _standard_labels(columns), columns, rows=6))
    return cases


@pytest.mark.parametrize('case', _matrix_cases(), ids=lambda case: case['name'])
def test_dynamic_geometry_matrix_preserves_labelled_fields(case):
    layout = header_layout(case['words'], case['width'])

    assert layout is not None, case['name']
    assert set(layout['columns']) == case['expected']
    assert layout['mode'] == case['mode']
    assert layout['top'] < min(word['top'] for word in case['words'] if word['top'] >= 145)
    for name, x in case['body_columns'].items():
        if name in layout['columns']:
            left, right = layout['columns'][name]
            assert left <= x + 13 <= right, (case['name'], name, layout['columns'][name])


def test_geometry_matrix_is_bounded_for_dense_unfamiliar_text():
    columns = {'date': 40, 'description': 170, 'debit': 500, 'credit': 620, 'balance': 800}
    words = _case('dense', _standard_labels(columns), columns, rows=50)['words']
    words.extend(_word(f'word{index}', 170 + (index % 40) * 5, 20 + index * 11)
                 for index in range(200))

    layout = header_layout(words, 950)

    assert layout is None or set(layout['columns']) == {'date', 'description', 'debit', 'credit', 'balance'}


def test_value_date_alias_does_not_create_duplicate_geometry():
    columns = {'date': 30, 'description': 120, 'debit': 380, 'credit': 500, 'balance': 630}
    labels = [('Value Date', 30, 100), ('Narration', 120, 100), ('Debit Amount', 380, 100),
              ('Credit Amount', 500, 100), ('Closing Balance', 630, 100)]
    case = _case('value-and-closing-labels', labels, columns)

    layout = header_layout(case['words'], case['width'])

    assert layout is not None
    assert 'date' in layout['columns']
