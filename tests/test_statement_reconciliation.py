from decimal import Decimal

from AI.statement_math_validator import reconcile_balances, validate_and_autocorrect


def row(amount, direction="Withdrawal", balance=None):
    return {"Amount": Decimal(amount), "Type": direction, "Balance": balance}


def test_reconciliation_infers_opening_from_first_anchor_and_all_prior_amounts():
    transactions = [
        row("10", balance=None),
        row("20", direction="Deposit", balance=None),
        row("5", balance=Decimal("105")),
    ]

    result = reconcile_balances(transactions)

    assert result["opening_balance"] == Decimal("100")
    assert result["opening_inferred"] is True
    assert result["missing_balance_spans"] == [{"start": 0, "end": 1, "length": 2}]
    assert result["mismatches"] == []
    assert [anchor["index"] for anchor in result["anchors"]] == [2]
    assert all(transaction["Balance"] is None for transaction in transactions[:2])


def test_reconciliation_accumulates_spans_and_reports_mismatch_at_anchor_index():
    transactions = [
        row("10", balance=Decimal("90")),
        row("20", balance=None),
        row("5", direction="Deposit", balance=Decimal("120")),
        row("1", balance=None),
        row("2", balance=Decimal("116")),
    ]

    result = reconcile_balances(transactions, opening_balance=Decimal("100"))

    assert result["missing_balance_spans"] == [
        {"start": 1, "end": 1, "length": 1},
        {"start": 3, "end": 3, "length": 1},
    ]
    assert [item["index"] for item in result["mismatches"]] == [2, 4]
    assert result["mismatches"][0]["expected_balance"] == Decimal("75")
    assert result["mismatches"][1]["expected_balance"] == Decimal("117")


def test_reconciliation_tolerance_zero_exposes_single_cent_mismatch():
    result = reconcile_balances(
        [row("10", balance=Decimal("89.99"))],
        opening_balance=Decimal("100"),
        tolerance=Decimal("0"),
    )

    assert [item["index"] for item in result["mismatches"]] == [0]


def test_reconciliation_can_check_optional_closing_without_row_balances():
    transactions = [row("10"), row("25", direction="Deposit")]

    result = reconcile_balances(
        transactions,
        opening_balance=Decimal("100"),
        closing_balance=Decimal("115"),
    )

    assert result["computed_closing_balance"] == Decimal("115")
    assert result["closing_mismatch"] is None
    assert result["missing_balance_spans"] == [{"start": 0, "end": 1, "length": 2}]


def test_sparse_multirow_gap_is_unresolved_and_never_autocorrected():
    transactions = [
        row("10", balance=None),
        row("20", balance=Decimal("80")),
    ]

    result = validate_and_autocorrect(
        transactions,
        {"opening_balance": Decimal("100")},
        enable_autocorrect=True,
    )

    assert result["transactions"][1]["Amount"] == Decimal("20")
    assert result["transactions"][1]["Math_Mismatch_Flag"] == 1
    assert result["report"]["unresolved_rows"][0]["index"] == 1
    assert result["report"]["status"] == "FAILED"


def test_sparse_gap_is_unresolved_when_last_amount_matches_observed_delta():
    result = validate_and_autocorrect(
        [row("10", balance=None), row("20", balance=Decimal("80"))],
        {"opening_balance": Decimal("100")},
        enable_autocorrect=True,
    )

    assert result["transactions"][1]["Amount"] == Decimal("20")
    assert result["report"]["unresolved_rows"][0]["index"] == 1


def test_reconciliation_scales_linearly_over_ten_thousand_rows():
    transactions = [row("1", balance=Decimal(str(100000 - index - 1))) for index in range(10000)]

    result = reconcile_balances(transactions, opening_balance=Decimal("100000"), tolerance=Decimal("0"))

    assert result["rows_checked"] == 10000
    assert result["mismatches"] == []


def test_single_row_ocr_shift_requires_source_review_even_with_legacy_opt_in():
    result = validate_and_autocorrect(
        [row("1", balance=Decimal("90"))],
        {"opening_balance": Decimal("100")},
        enable_autocorrect=True,
    )

    assert result["transactions"][0]["Amount"] == Decimal("1")
    assert result["report"]["auto_corrected_count"] == 0
    assert result["report"]["status"] == 'FAILED'


def test_nullable_balances_are_partial_when_they_are_not_printed():
    result = validate_and_autocorrect(
        [row("10"), row("25", direction="Deposit")],
        {"opening_balance": Decimal("100"), "closing_balance": Decimal("115")},
        enable_autocorrect=False,
    )

    assert result["report"]["status"] == "PASSED OK"
    assert result["report"]["rows_checked"] == 0
    assert all(transaction["Balance"] is None for transaction in result["transactions"])


def test_diagnostics_pinpoint_one_cent_error_without_flagging_neighbours():
    result = validate_and_autocorrect([
        row("10", balance="90"), row("20.01", balance="70"), row("10", balance="60")
    ], {"opening_balance": "100", "closing_balance": "60", "total_debits": "40", "total_credits": "0"})
    assert [tx['Math_Mismatch_Flag'] for tx in result['transactions']] == [0, 1, 0]
    issue = result['report']['unresolved_rows'][0]
    assert (issue['span_start'], issue['span_end']) == (1, 1)
    assert Decimal(issue['expected_balance']) == Decimal('69.99')
    assert Decimal(issue['current_balance']) == Decimal('70')
    assert Decimal(issue['delta_error']) == Decimal('0.01')
    assert result['transactions'][1]['Amount'] == Decimal('20.01')


def test_missing_balances_highlight_the_whole_uncertain_span():
    result = validate_and_autocorrect([
        row("10", balance="90"), row("20"), row("5", balance="70"), row("10", balance="60")
    ], {"opening_balance": "100"})
    assert [tx['Math_Mismatch_Flag'] for tx in result['transactions']] == [0, 1, 1, 0]
    issue = result['report']['unresolved_rows'][0]
    assert (issue['span_start'], issue['span_end']) == (1, 2)
    assert issue['expected_balance'] == '65'
    assert 'single row' in result['transactions'][1]['Correction_Reason']


def test_activity_timeline_does_not_shift_transaction_issue_indices():
    rows = [{**row("10", balance="90"), 'source_order': 1},
            {**row("20", balance="75"), 'source_order': 3}]
    activity = {**row("0", balance="90"), 'source_order': 2, 'activity_status': 'failed'}
    result = validate_and_autocorrect(rows, {'opening_balance': '100'}, source_activities=[activity])
    assert [tx['Math_Mismatch_Flag'] for tx in result['transactions']] == [0, 1]
    assert result['report']['unresolved_rows'][0]['span_start'] == 1
