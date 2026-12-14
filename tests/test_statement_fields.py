from datetime import datetime
from decimal import Decimal

import pytest

from accounting.statement_fields import DATE_TOKEN, parse_amount, parse_date, parse_money


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("01/04/2026", "01/04/2026"),
        ("2026-04-01", "01/04/2026"),
        ("1 Apr 2026", "01/04/2026"),
        ("April 1, 2026", "01/04/2026"),  # month-first comma dates now supported (BF-07)
        ("01/04/2026 11:05 PM", "01/04/2026"),
        ("2026-04-01T23:05:06", "01/04/2026"),
        (datetime(2026, 4, 1, 9, 30), "01/04/2026"),
    ],
)
def test_parse_date_is_strict_and_canonical(source, expected):
    assert parse_date(source) == expected


@pytest.mark.parametrize("source", ["31/02/2026", "01/04/2026 trailing", "2026-04-01Tbad", "1/4/2026 25:00"])
def test_parse_date_rejects_invalid_or_extra_text(source):
    assert parse_date(source) is None


def test_parse_date_accepts_yearless_only_when_period_resolves_one_date():
    period = ("2026-04-01", "30/04/2026")
    assert parse_date("05/04", period=period) == "05/04/2026"
    assert parse_date("05/04", period=("2025-04-01", "2027-04-30")) is None
    assert parse_date("01/05", period=period) is None


def test_parse_date_rejects_period_contradictions_and_out_of_period_dates():
    assert parse_date("2026-05-01", period=("01/04/2026", "30/04/2026")) is None
    assert parse_date("2026-04-01", period=("30/04/2026", "01/04/2026")) is None
    assert parse_date("01/04", period=("2026-04-01", "2026-04-30"), day_first=False) is None


def test_date_token_finds_a_complete_timestamp_without_embedded_identifiers():
    assert [m.group() for m in DATE_TOKEN.finditer("posted 2026-04-01 10:30 PM refX2026-04-02")]
    assert [m.group() for m in DATE_TOKEN.finditer("posted 2026-04-01 10:30 PM refX2026-04-02")] == [
        "2026-04-01 10:30 PM"
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("Rs. 1,234.50", Decimal("1234.50")),
        ("-₹1,234.50", Decimal("-1234.50")),
        ("(Rs. 1,234.50)", Decimal("-1234.50")),
        ("₹ 1,23,456.75 CR", Decimal("123456.75")),
        ("1,234.50 Dr", Decimal("-1234.50")),
        ("−1,234.50", Decimal("-1234.50")),
        ("+1,234.50", Decimal("1234.50")),
        ("1,234.50-", Decimal("-1234.50")),
        ("(1,234.50)", Decimal("-1234.50")),
    ],
)
def test_parse_money_supports_source_sign_and_currency_forms(source, expected):
    assert parse_money(source) == expected


@pytest.mark.parametrize("source", ["+100 Dr", "-100 Cr", "(100 Cr)", "1,23,45.00", "12.345", "1e3", "1 000"])
def test_parse_money_rejects_conflicts_and_non_exact_values(source):
    assert parse_money(source) is None


def test_yearless_date_time_still_validates_time():
    assert parse_date("05/04 11:30 PM", period=("2026-04-01", "2026-04-30")) == "05/04/2026"
    assert parse_date("05/04 25:30", period=("2026-04-01", "2026-04-30")) is None


@pytest.mark.parametrize(
    ("value", "direction", "signed", "expected"),
    [
        ("100.00", "debit", False, (Decimal("100.00"), "Withdrawal")),
        ("100.00", "CR", False, (Decimal("100.00"), "Deposit")),
        ("100.00 Dr", None, True, (Decimal("100.00"), "Withdrawal")),
        ("-100.00", None, True, (Decimal("100.00"), "Withdrawal")),
        ("+100.00", None, True, (Decimal("100.00"), "Deposit")),
    ],
)
def test_parse_amount_returns_positive_canonical_amount_and_direction(value, direction, signed, expected):
    assert parse_amount(value, direction, signed=signed) == expected


@pytest.mark.parametrize(
    ("value", "direction", "signed"),
    [("100.00", None, False), ("100.00", None, True), ("100.00 Cr", "debit", False), ("0.00", "credit", False)],
)
def test_parse_amount_requires_proven_direction(value, direction, signed):
    assert parse_amount(value, direction, signed=signed) is None
