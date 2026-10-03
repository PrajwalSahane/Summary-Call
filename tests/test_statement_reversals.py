"""Source-first HDFC reversal and printed-summary regressions."""

from decimal import Decimal
from unittest.mock import AsyncMock

import fitz
import pytest

from accounting import bank_extraction
from accounting import local_statement


_COLUMNS = (20, 105, 280, 355, 420, 490, 580)
_HEADINGS = ("Date", "Narration", "Reference", "Debit", "Credit", "Balance")


def _source_statement(
    rows, *, total_debits, total_credits, debit_count=None, credit_count=None,
    closing="1100.00",
):
    """Build the source record before any PDF drawing takes place."""
    return {
        "bank_name": "HDFC Bank",
        "account_number": "123456789012",
        "opening_balance": "1000.00",
        "closing_balance": closing,
        "rows": [dict(row) for row in rows],
        "printed_summary": {
            "total_debits": total_debits,
            "total_credits": total_credits,
            "debit_count": debit_count,
            "credit_count": credit_count,
        },
    }


def _render_source(tmp_path, source, *, name="statement.pdf"):
    path = tmp_path / name
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        page.insert_text((25, 30), f"Bank Name: {source['bank_name']}")
        page.insert_text((25, 50), f"Account Number: {source['account_number']}")
        page.insert_text((25, 70), "Currency: INR")
        for x in _COLUMNS:
            page.draw_line((x, 90), (x, 420))
        for y in (90, 115, 250, 420):
            page.draw_line((20, y), (580, y))
        for x, heading in zip(_COLUMNS, _HEADINGS):
            page.insert_text((x + 3, 107), heading, fontsize=9)
        for index, row in enumerate(source["rows"]):
            y = 140 + index * 28
            values = (
                row["date"], row["description"], row.get("reference", ""),
                row.get("debit", ""), row.get("credit", ""), row["balance"],
            )
            for x, value in zip(_COLUMNS, values):
                if value:
                    page.insert_text((x + 3, y), str(value), fontsize=9)
        page.insert_text((25, 300), "STATEMENTSUMMARY", fontsize=9)
        page.insert_text((25, 320), f"Opening Balance: {source['opening_balance']}", fontsize=9)
        page.insert_text((25, 340), f"Closing Balance: {source['closing_balance']}", fontsize=9)
        page.insert_text((25, 360), f"Total Debits: {source['printed_summary']['total_debits']} Total Credits: {source['printed_summary']['total_credits']}", fontsize=9)
        if source["printed_summary"].get("debit_count") is not None:
            page.insert_text((25, 380), f"Debit Count: {source['printed_summary']['debit_count']} Credit Count: {source['printed_summary']['credit_count']}", fontsize=9)
        document.save(path)
    return path


def _single_reversal_source(*, column, value, balance):
    row = {
        "date": "01/04/2026",
        "description": f"HDFC {column} reversal",
        "reference": "HDFC-REV-01",
        "debit": value if column == "debit" else "",
        "credit": value if column == "credit" else "",
        "balance": balance,
    }
    return _source_statement(
        [row],
        total_debits=value if column == "debit" else "0.00",
        total_credits=value if column == "credit" else "0.00",
        debit_count=1 if column == "debit" else 0,
        credit_count=1 if column == "credit" else 0,
        closing=balance,
    )


@pytest.mark.parametrize(
    ("column", "value", "balance", "direction"),
    [
        ("debit", "-100.00", "1100.00", "Deposit"),
        ("credit", "-40.00", "960.00", "Withdrawal"),
    ],
)
def test_negative_debit_or_credit_cell_becomes_opposite_canonical_direction(
    tmp_path, column, value, balance, direction
):
    source = _single_reversal_source(column=column, value=value, balance=balance)
    result = local_statement.extract_local_statement(_render_source(tmp_path, source), allow_ocr=False)

    assert result["accepted"], result["reasons"]
    row = result["transactions"][0]
    assert row["amount"] == abs(Decimal(value))
    assert row["direction"] == direction
    assert row["source_reversal"] == {
        "column": column,
        "amount": Decimal(value),
        "text": value,
    }
    assert row["reference_number"] == "HDFC-REV-01"


def test_compact_statementsummary_keeps_signed_source_evidence_and_canonical_summary(tmp_path):
    source = _source_statement(
        [
            {"date": "01/04/2026", "description": "Debit reversal", "reference": "D-1",
             "debit": "-100.00", "credit": "", "balance": "1100.00"},
            {"date": "02/04/2026", "description": "Credit reversal", "reference": "C-1",
             "debit": "", "credit": "-40.00", "balance": "1060.00"},
        ],
        total_debits="-100.00",
        total_credits="-40.00",
        debit_count=1,
        credit_count=1,
        closing="1060.00",
    )
    result = local_statement.extract_local_statement(_render_source(tmp_path, source), allow_ocr=False)

    assert result["accepted"], result["reasons"]
    assert result["summary"]["total_debits"] == Decimal("40.00")
    assert result["summary"]["total_credits"] == Decimal("100.00")
    assert result["summary"]["debit_count"] == 1
    assert result["summary"]["credit_count"] == 1
    printed = result["summary_evidence"]["printed_summary"]
    assert printed["total_debits"] == Decimal("-100.00")
    assert printed["total_credits"] == Decimal("-40.00")
    assert printed["debit_count"] == 1
    assert printed["credit_count"] == 1
    assert result["summary_evidence"]["normalization"] == "signed_column_reversals"


def test_bad_signed_total_rejects_the_document(tmp_path):
    source = _single_reversal_source(column="debit", value="-100.00", balance="1100.00")
    source["printed_summary"]["total_debits"] = "-99.00"
    result = local_statement.extract_local_statement(_render_source(tmp_path, source), allow_ocr=False)

    assert not result["accepted"]
    assert "printed_summary_mismatch" in result["reasons"]


def test_positive_debit_with_increasing_balance_is_not_inferred_as_reversal(tmp_path):
    source = _single_reversal_source(column="debit", value="100.00", balance="1100.00")
    result = local_statement.extract_local_statement(_render_source(tmp_path, source), allow_ocr=False)

    assert not result["accepted"]
    assert "running_balance_mismatch" in result["reasons"]


def test_populated_debit_and_credit_cells_reject_sign_conflict(tmp_path):
    source = _source_statement(
        [{"date": "01/04/2026", "description": "Conflicting signs", "reference": "C-1",
          "debit": "-100.00", "credit": "40.00", "balance": "1100.00"}],
        total_debits="-100.00", total_credits="40.00", debit_count=1, credit_count=1, closing="1100.00",
    )
    result = local_statement.extract_local_statement(_render_source(tmp_path, source), allow_ocr=False)

    assert not result["accepted"]
    assert "ambiguous_financial_row" in result["reasons"]


@pytest.mark.asyncio
async def test_public_worker_uses_actual_no_ocr_local_worker_and_preserves_reversal(
    tmp_path, monkeypatch
):
    source = _single_reversal_source(column="debit", value="-100.00", balance="1100.00")
    path = _render_source(tmp_path, source, name="hdfc-worker.pdf")
    monkeypatch.setattr(
        bank_extraction,
        "get_settings",
        lambda: type("Settings", (), {
            "BANK_EXTRACTION_STRATEGY": "library_first",
            "BANK_LOCAL_OCR_ENABLED": False,
            "BANK_LOCAL_SLM_ENABLED": False,
            "BANK_LAYOUT_GUIDANCE_ENABLED": False,
            "BANK_LOCAL_TIMEOUT_SECONDS": 180,
        })(),
    )
    ai = AsyncMock(side_effect=AssertionError("accepted local reversal must not call AI"))
    mappings = AsyncMock()
    monkeypatch.setattr(bank_extraction, "_extract_from_ai", ai)
    monkeypatch.setattr(bank_extraction, "apply_saved_ledger_mappings", mappings)

    result = await bank_extraction.extract_from_saved_pdf(str(path), "HDFC Bank", 7, "hdfc-reversal")

    ai.assert_not_awaited()
    mappings.assert_awaited_once()
    row = result["transactions"][0]
    assert row["Type"] == "Deposit"
    assert row["Amount"] == Decimal("100.00")
    assert row["source_reversal"]["column"] == "debit"
    assert result["extracted"]["statement"][0]["source_reversal"]["text"] == "-100.00"
    report = result["validation_report"]
    assert report["status"] == "RECONCILED"
    assert report["extracted_summary"]["total_debits"] == "-100.00"
    assert report["extracted_summary"]["total_credits"] == "0.00"
    assert Decimal(report["normalized_summary"]["total_debits"]) == 0
    assert report["normalized_summary"]["total_credits"] == "100.00"


def test_worker_falls_back_for_positive_wrong_sign_source(tmp_path, monkeypatch):
    source = _single_reversal_source(column="debit", value="100.00", balance="1100.00")
    path = _render_source(tmp_path, source, name="hdfc-wrong-sign.pdf")
    result = local_statement.extract_local_statement(path, allow_ocr=False)
    assert not result["accepted"]
    assert "source_reversal" not in result["transactions"][0]
