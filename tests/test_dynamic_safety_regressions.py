from decimal import Decimal

import fitz

from accounting.local_statement import extract_local_statement


def _draw(path, headers, rows):
    with fitz.open() as document:
        page = document.new_page(width=800, height=500)
        page.insert_text((20, 30), 'Account Number: 123456789')
        for x, text in headers:
            page.insert_text((x, 105), text, fontsize=9)
        for row_index, row in enumerate(rows):
            y = 145 + row_index * 32
            for x, text in row:
                page.insert_text((x, y), text, fontsize=9)
        document.save(path)
    return path


def test_posting_date_takes_priority_over_a_different_value_date(tmp_path):
    path = _draw(
        tmp_path / 'two-dates.pdf',
        [(20, 'Posting Date'), (100, 'Value Date'), (180, 'Description'),
         (400, 'Debit'), (500, 'Credit'), (600, 'Balance')],
        [[(20, '01/04/2026'), (100, '31/03/2026'), (180, 'Rent'),
          (430, '100.00'), (630, '900.00')]],
    )

    result = extract_local_statement(path, allow_ocr=False)

    assert result['accepted'], result['reasons']
    assert result['transactions'][0]['date'] == '01/04/2026'


def test_same_day_duplicate_transactions_are_retained_in_order(tmp_path):
    path = _draw(
        tmp_path / 'duplicates.pdf',
        [(20, 'Date'), (120, 'Description'), (300, 'Reference'),
         (420, 'Debit'), (520, 'Credit'), (620, 'Balance')],
        [
            [(20, '01/04/2026'), (120, 'Subscription'), (300, 'REF001'),
             (450, '100.00'), (650, '900.00')],
            [(20, '01/04/2026'), (120, 'Subscription'), (300, 'REF001'),
             (450, '100.00'), (650, '800.00')],
        ],
    )

    result = extract_local_statement(path, allow_ocr=False)

    assert result['accepted'], result['reasons']
    assert [(row['date'], row['description'], row['reference_number'], row['amount'], row['balance'])
            for row in result['transactions']] == [
                ('01/04/2026', 'Subscription', 'REF001', Decimal('100.00'), Decimal('900.00')),
                ('01/04/2026', 'Subscription', 'REF001', Decimal('100.00'), Decimal('800.00')),
            ]
