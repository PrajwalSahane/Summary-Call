from accounting.statement_layout import header_layout, heading


def word(text, x, top, width=None):
    width = width if width is not None else max(8, len(text) * 5.5)
    return {'text': text, 'x0': x, 'x1': x + width, 'top': top,
            'bottom': top + 9, 'confidence': 1}


def test_compound_adjacent_headings_use_each_body_alignment():
    words = [
        word('DATE', 30, 100), word('DESCRIPTION', 130, 100),
        word('DEPOSIT', 350, 100), word('WITHDRAWAL', 415, 100),
        word('BALANCE', 485, 100),
        word('01/04/2026', 38, 130), word('Rent', 135, 130),
        word('100.00', 450, 130), word('900.00', 505, 130),
    ]

    layout = header_layout(words, 600)

    assert set(layout['columns']) == {'date', 'description', 'credit', 'debit', 'balance'}
    assert layout['columns']['debit'][0] <= 450 <= layout['columns']['debit'][1]
    assert layout['columns']['balance'][0] <= 505 <= layout['columns']['balance'][1]


def test_wrapped_and_compound_headings_are_resolved_without_bank_names():
    words = [
        word('Transaction', 25, 100), word('Date', 25, 114),
        word('Transaction', 125, 100), word('Details', 125, 114),
        word('Debit', 320, 100), word('Amount', 320, 114),
        word('Credit', 400, 100), word('Amount', 400, 114),
        word('Running', 490, 100), word('Balance', 490, 114),
        word('02/04/2026', 35, 145), word('Invoice', 140, 145),
        word('125.00', 345, 145), word('875.00', 515, 145),
    ]

    layout = header_layout(words, 600)

    assert heading('Transaction Date') == 'date'
    assert heading('Transaction Details') == 'description'
    assert heading('Debit Amount') == 'debit'
    assert heading('Running Balance') == 'balance'
    assert set(layout['columns']) == {'date', 'description', 'debit', 'credit', 'balance'}


def test_duplicate_semantic_headings_remain_ambiguous():
    words = [
        word('Date', 25, 100), word('Date', 80, 100),
        word('Description', 150, 100), word('Debit', 330, 100),
        word('Credit', 410, 100), word('Balance', 500, 100),
        word('01/04/2026', 30, 130), word('entry', 160, 130),
        word('100.00', 350, 130), word('900.00', 520, 130),
    ]

    assert header_layout(words, 600) is None
