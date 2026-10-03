from decimal import Decimal

import pytest

from accounting.statement_metadata import extract_metadata


def _line(text: str, top: float, *, x: float = 10, gap: float = 8) -> list[dict]:
    words = []
    for token in text.split():
        width = max(8, len(token) * 5)
        words.append({"x0": x, "top": top, "x1": x + width, "bottom": top + 9, "text": token})
        x += width + gap
    return words


def _page(*rows: tuple[str, float]) -> dict:
    return {"words": [word for text, top in rows for word in _line(text, top)], "width": 600, "height": 800}


def test_reads_labeled_metadata_and_summary_on_the_same_lines():
    page = _page(
        ("Bank Name: Example Bank", 10),
        ("Account Number: 1234-5678", 30),
        ("Statement Period: 01/04/2025 to 31/03/2026", 50),
        ("Opening Balance: (1,234.50)", 70),
        ("Closing Balance: -234.50", 90),
        ("Total Debits: 2,000.25", 110),
        ("Total Credits: 3,000.25", 130),
        ("Transaction Count: 7", 150),
        ("Debit Count: 4", 170),
        ("Credit Count: 3", 190),
    )

    result = extract_metadata([page])

    assert result["bank_name"] == "Example Bank"
    assert result["account_number"] == "1234-5678"
    assert result["summary"] == {
        "statement_start_date": "01/04/2025",
        "statement_end_date": "31/03/2026",
        "opening_balance": Decimal("-1234.50"),
        "closing_balance": Decimal("-234.50"),
        "total_debits": Decimal("2000.25"),
        "total_credits": Decimal("3000.25"),
        "transaction_count": 7,
        "debit_count": 4,
        "credit_count": 3,
    }


@pytest.mark.parametrize('period', [
    'Period: 01-03-2026 to 31-03-2026',
    'Period: March 1 2026 to March 31 2026',
    'Period: 1 March 2026 to 31 March 2026',
])
def test_period_label_does_not_swallow_the_first_date(period):
    summary = extract_metadata([_page((period, 10))])['summary']

    assert summary['statement_start_date'] == '01/03/2026'
    assert summary['statement_end_date'] == '31/03/2026'


def test_maps_values_below_aligned_summary_labels():
    labels = [
        "Opening Balance",
        "Closing Balance",
        "Total Debits",
        "Total Credits",
        "Transaction Count",
        "Debit Count",
        "Credit Count",
    ]
    values = ["1000.00", "-200.00", "500.25", "700.25", "3", "2", "1"]
    header = []
    value_row = []
    for index, (label, value) in enumerate(zip(labels, values, strict=True)):
        x = 10 + index * 90
        header.extend(_line(label, 40, x=x, gap=3))
        value_row.extend(_line(value, 60, x=x + 10, gap=3))
    page = {
        "words": (
            _line("Statement Period", 10)
            + _line("01/04/2025 31/03/2026", 25)
            + header
            + value_row
        ),
        "width": 800,
        "height": 800,
    }

    result = extract_metadata([page])

    assert result["summary"] == {
        "statement_start_date": "01/04/2025",
        "statement_end_date": "31/03/2026",
        "opening_balance": Decimal("1000.00"),
        "closing_balance": Decimal("-200.00"),
        "total_debits": Decimal("500.25"),
        "total_credits": Decimal("700.25"),
        "transaction_count": 3,
        "debit_count": 2,
        "credit_count": 1,
    }


def test_does_not_turn_unrelated_balances_or_transaction_rows_into_summary():
    page = _page(
        ("Account Holder: River Bank Trading", 10),
        ("Available Balance: 9000.00", 30),
        ("OD Limit: 50000.00", 50),
        ("Date Description Debit Credit Balance", 70),
        ("01/04/2025 Coffee 100.00 900.00", 90),
    )

    result = extract_metadata([page])

    assert result["bank_name"] == ""
    assert result["summary"] == {
        "statement_start_date": None,
        "statement_end_date": None,
        "opening_balance": None,
        "closing_balance": None,
        "total_debits": None,
        "total_credits": None,
        "transaction_count": None,
        "debit_count": None,
        "credit_count": None,
    }


def test_bank_name_label_does_not_require_the_value_to_repeat_the_word_bank():
    result = extract_metadata([_page(("Bank Name: Example Financial", 10))])

    assert result["bank_name"] == "Example Financial"


def test_reads_account_and_bank_values_from_the_next_aligned_line():
    page = _page(
        ("Account No:", 10),
        ("9988 7766", 25),
        ("Bank Name:", 45),
        ("Example Bank Limited", 60),
    )

    result = extract_metadata([page])

    assert result["account_number"] == "9988 7766"
    assert result["bank_name"] == "Example Bank Limited"


def test_does_not_use_first_transaction_row_after_a_summary_header():
    page = {
        "words": _line("Closing Balance", 10) + _line("Date Narration 01/04/2025 100.00 900.00", 25),
        "width": 600,
        "height": 800,
    }

    assert extract_metadata([page])["summary"]["closing_balance"] is None


def test_reports_conflicting_labeled_values_for_root_fallback():
    pages = [_page(("Account Number: 123456", 10)), _page(("Account Number: 654321", 10))]

    result = extract_metadata(pages)

    assert result["account_number"] == "123456"
    assert result["conflicts"][0]["field"] == "account_number"


def test_ignores_low_confidence_summary_value():
    words = _line("Closing Balance: 900.00", 10)
    words[-1]["confidence"] = 0.2

    assert extract_metadata([{"words": words, "width": 600, "height": 800}])["summary"]["closing_balance"] is None


def test_compact_summary_heading_enables_short_amount_labels():
    result = extract_metadata([_page(('STATEMENTSUMMARY', 10), ('Debits: 100.00 Credits: 200.00', 30))])
    assert result['summary']['total_debits'] == Decimal('100.00')
    assert result['summary']['total_credits'] == Decimal('200.00')


def test_turnover_counts_do_not_become_debit_and_credit_totals():
    summary = extract_metadata([_page(('STATEMENT SUMMARY', 10), ('Turnover Debits: 4 Credits: 2', 30))])['summary']

    assert summary['total_debits'] is None
    assert summary['total_credits'] is None


def test_unqualified_integer_totals_are_preserved_as_unit_unknown_candidates():
    result = extract_metadata([_page(('OpeningBalance: 50899.46 TotalDebits: 112 TotalCredits: 41 ClosingBalance: 19.27', 10))])

    assert result['summary']['total_debits'] is None
    assert result['summary']['total_credits'] is None
    assert result['summary_candidates'] == {
        'total_debits': [{'raw': '112', 'parsed': Decimal('112.00'), 'unit': 'unknown'}],
        'total_credits': [{'raw': '41', 'parsed': Decimal('41.00'), 'unit': 'unknown'}],
    }


def test_explicit_amount_labels_keep_whole_number_money_values():
    summary = extract_metadata([_page(('Total Debit Amount: 112 Total Credit Amount: 41', 10))])['summary']

    assert summary['total_debits'] == Decimal('112.00')
    assert summary['total_credits'] == Decimal('41.00')


def test_decimal_unqualified_totals_remain_monetary_values():
    summary = extract_metadata([_page(('Total Debits: 112.50 Total Credits: 41.25', 10))])['summary']

    assert summary['total_debits'] == Decimal('112.50')
    assert summary['total_credits'] == Decimal('41.25')


@pytest.mark.parametrize(
    "word",
    [
        {"x0": 10, "top": 10, "x1": 10, "bottom": 20, "text": "label"},
        {"x0": 10, "top": 20, "x1": 20, "bottom": 20, "text": "label"},
        {"x0": float("inf"), "top": 10, "x1": 20, "bottom": 20, "text": "label"},
        {"x0": 10, "top": float("nan"), "x1": 20, "bottom": 20, "text": "label"},
    ],
)
def test_rejects_nonfinite_or_reversed_word_geometry(word):
    with pytest.raises(ValueError, match="geometry"):
        extract_metadata([{"words": [word], "width": 600, "height": 800}])


@pytest.mark.parametrize("confidence", [float("nan"), float("inf"), -0.1, 1.1, "low"])
def test_rejects_invalid_word_confidence(confidence):
    word = _line("Closing Balance: 900.00", 10)[-1]
    word["confidence"] = confidence

    with pytest.raises(ValueError, match="confidence"):
        extract_metadata([{"words": [word], "width": 600, "height": 800}])


def test_low_confidence_split_account_does_not_return_a_truncated_account():
    words = _line("Account Number:", 10) + _line("1234 5678", 25)
    words[-1]["confidence"] = 0.4

    result = extract_metadata([{"words": words, "width": 600, "height": 800}])

    assert result["account_number"] == ""


def test_longest_debit_count_label_wins_over_total_debit_amount():
    page = _page(
        ("Total Debit Count: 4", 10),
        ("Total Debit Amount: 125.00", 30),
    )

    summary = extract_metadata([page])["summary"]

    assert summary["debit_count"] == 4
    assert summary["total_debits"] == Decimal("125.00")


def test_reads_compact_account_label_and_value_from_one_source_word():
    result = extract_metadata([_page(("ACCOUNTNo.0630XXXX4321", 10))])

    assert result["account_number"] == "0630XXXX4321"


def test_reads_account_label_when_number_suffix_is_attached_to_second_word():
    result = extract_metadata([_page(("Account no.0630XXXX4321", 10))])

    assert result["account_number"] == "0630XXXX4321"


def test_reads_compact_account_label_embedded_in_a_long_text_word():
    result = extract_metadata([_page(("TransactiondetailsforyourACCOUNTNo.0630XXXX4321", 10))])

    assert result["account_number"] == "0630XXXX4321"


def test_transaction_narration_opening_balance_does_not_create_summary():
    page = _page(
        ("Date Description Debit Credit Balance", 10),
        ("01/04/2025 Opening Balance 100.00", 25),
    )

    assert extract_metadata([page])["summary"]["opening_balance"] is None
