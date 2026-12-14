from decimal import Decimal

from scripts.statement_scoring import gold_rows, score


def _gold(*rows, **summary):
    return {"transactions": list(rows), **summary}


def test_agami_type1_prefers_debit_credit_columns():
    result = gold_rows(_gold({"txn_posted_date": "2026-04-01", "debit": "10.00", "credit": "", "balance": "90.00"}))
    assert result == [{"date": "01/04/2026", "amount": Decimal("10.00"), "direction": "Withdrawal", "balance": Decimal("90.00")}]


def test_agami_type2_uses_transaction_amount_cr_dr_and_available_balance():
    result = gold_rows(_gold({"txn_posted_date": "01/04/2026", "transaction_amount": "5.25", "cr_dr": "CR", "available_balance": "95.25"}))
    assert result[0] == {"date": "01/04/2026", "amount": Decimal("5.25"), "direction": "Deposit", "balance": Decimal("95.25")}


def test_posted_date_wins_over_value_date_and_valid_timestamp_keeps_day():
    result = gold_rows(_gold({
        "value_date": "02/04/2026",
        "txn_posted_date": "01/04/2026 11:30 PM",
        "amount": "1",
        "direction": "CR",
        "balance": "101",
    }))
    assert result[0]["date"] == "01/04/2026"


def test_none_balance_is_labelled_but_absent_fields_are_unverified():
    result = score(
        {"transactions": [{"date": "01/04/2026", "amount": "2", "direction": "Deposit", "balance": None, "description": "untrusted"}]},
        _gold({"date": "01/04/2026", "amount": "2", "direction": "Deposit", "balance": None}),
    )
    assert result["scorable"] and not result["known_incorrect"]
    assert result["field_matches"]["balance"] == 1
    assert result["unverified_fields"]["description"] == 1


def test_equal_count_wrong_amount_is_known_incorrect():
    result = score(
        {"transactions": [{"date": "01/04/2026", "amount": "9", "direction": "Deposit", "balance": "109"}]},
        _gold({"date": "01/04/2026", "amount": "10", "direction": "Deposit", "balance": "110"}),
    )
    assert result["known_incorrect"]
    assert result["field_mismatches"]["amount"] == 1
    assert result["field_mismatches"]["balance"] == 1
    assert result["missing_rows"] == result["extra_rows"] == 0


def test_dropped_row_and_duplicate_details_preserve_multiplicity():
    row = {"date": "01/04/2026", "amount": "10", "direction": "Deposit", "balance": "110"}
    other = {"date": "02/04/2026", "amount": "5", "direction": "Withdrawal", "balance": "105"}
    result = score({"transactions": [row, other]}, _gold(row, other, row))
    assert result["missing_rows"] == 1
    assert result["extra_rows"] == 0
    assert len(result["missing_details"]) == 1
    assert result["missing_details"][0]["date"] == "01/04/2026"
    assert result["missing_details"][0]["amount"] == Decimal("10")


def test_punctuation_and_digits_are_not_normalized_but_whitespace_is():
    result = score(
        {"transactions": [{"date": "01/04/2026", "amount": "1.00", "direction": "Deposit", "balance": "101.00"}]},
        _gold({"date": "01-04-2026", "amount": "1.00", "direction": "Deposit", "balance": "101.00"}),
    )
    assert result["field_mismatches"]["date"] == 1
    assert result["field_matches"]["amount"] == 1


def test_unknown_candidate_text_is_unverified_when_gold_has_no_description():
    result = score(
        {"accepted": False, "transactions": [{"date": "01/04/2026", "amount": "1", "direction": "Deposit", "balance": "101", "description": "arbitrary OCR"}]},
        _gold({"date": "01/04/2026", "amount": "1", "direction": "Deposit", "balance": "101"}),
    )
    assert result["scorable"] and not result["known_incorrect"]
    assert result["unverified_fields"]["description"] == 1


def test_explicit_narration_is_scored_and_punctuation_difference_is_wrong():
    result = score(
        {"transactions": [{"date": "01/04/2026", "amount": "1", "direction": "Deposit", "balance": "101", "description": "Payee, Ltd."}]},
        _gold({"date": "01/04/2026", "amount": "1", "direction": "Deposit", "balance": "101", "narration": "Payee Ltd"}),
    )
    assert result["known_incorrect"]
    assert result["field_mismatches"]["description"] == 1
    assert result["unverified_fields"]["reference_number"] == 1


def test_explicit_metadata_is_compared_exactly_and_absent_metadata_is_unverified():
    gold = _gold(
        {"date": "01/04/2026", "amount": "1", "direction": "Deposit", "balance": "101"},
        meta={"bank_name": "Synthetic Bank", "account_number": "1234"},
        summary={"statement_start_date": "01/04/2026", "total_credits": "1"},
    )
    candidate = {
        "transactions": [{"date": "01/04/2026", "amount": "1", "direction": "Deposit", "balance": "101"}],
        "meta": {"bank_name": "synthetic bank", "account_number": "1234"},
        "summary": {"statement_start_date": "01/04/2026", "total_credits": "1"},
    }
    result = score(candidate, gold)
    assert result["known_incorrect"]
    assert result["metadata_mismatches"] == {"bank_name": 1}
    assert result["metadata_matches"]["account_number"] == 1
    assert "closing_balance" in result["unverified_metadata"]


def test_label_defect_checks_gap_and_zero_amount():
    result = score(
        {"transactions": []},
        _gold(
            {"date": "01/04/2026", "amount": "0", "direction": "Deposit", "balance": "101"},
            {"date": "02/04/2026", "amount": "5", "direction": "Deposit", "balance": "106"},
            opening_balance="100",
        ),
    )
    assert result["label_defects"]
    assert result["label_defects"][0]["reason"] == "zero_amount_source_anomaly"


def test_zero_amount_is_a_source_defect_even_without_balance_delta():
    result = score(
        {"transactions": []},
        _gold({"date": "01/04/2026", "amount": "0", "direction": "Deposit", "balance": "100"}, opening_balance="100"),
    )
    assert result["label_defects"] == [{"index": 0, "reason": "zero_amount_source_anomaly"}]
