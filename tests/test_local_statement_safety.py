"""Focused safety regressions for ownership and incomplete balance evidence."""

from decimal import Decimal

import fitz

from accounting.local_statement import extract_local_statement


def test_unknown_continuation_text_is_not_owned_by_previous_transaction(tmp_path):
    path = tmp_path / "unknown-continuation.pdf"
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        for x, y, text in (
            (40, 35, "Acme Bank"),
            (40, 52, "Account Number: 1234567890"),
            (40, 69, "Statement Summary: 01/01/2024 to 31/01/2024"),
        ):
            page.insert_text((x, y), text, fontsize=10)
        for x, text in zip((45, 105, 305, 385, 465), ("Date", "Description", "Debit", "Credit", "Balance")):
            page.insert_text((x, 117), text, fontsize=9)
        for x, text in zip((45, 105, 305, 385, 465), ("01/01/2024", "Coffee", "10.00", "", "90.00")):
            if text:
                page.insert_text((x, 145), text, fontsize=9)

        page = document.new_page(width=600, height=800)
        page.insert_text((105, 135), "Activity continued", fontsize=9)
        for x, text in zip((45, 105, 305, 385, 465), ("02/01/2024", "Refund", "", "5.00", "95.00")):
            if text:
                page.insert_text((x, 165), text, fontsize=9)
        document.save(path)

    result = extract_local_statement(path, allow_ocr=False)

    assert not result["accepted"]
    assert "Activity continued" not in result["transactions"][0]["description"]


def test_blank_balance_cell_with_verified_printed_checks_remains_nullable(tmp_path):
    path = tmp_path / "blank-balance.pdf"
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        for x, y, text in (
            (25, 30, "Bank Name: Synthetic Bank"),
            (25, 50, "Account Number: 123456"),
            (25, 70, "Statement Summary: 01/01/2024 to 31/01/2024"),
        ):
            page.insert_text((x, y), text, fontsize=10)
        columns = (20, 105, 280, 355, 420, 490, 580)
        for x in columns:
            page.draw_line((x, 90), (x, 220))
        for y in (90, 115, 150, 185, 220):
            page.draw_line((20, y), (580, y))
        for x, text in zip(columns, ("Date", "Narration", "Reference", "Debit", "Credit", "Balance")):
            page.insert_text((x + 3, 106), text, fontsize=9)
        for x, text in ((23, "01/01/2024"), (108, "First"), (358, "10.00")):
            page.insert_text((x, 135), text, fontsize=9)
        for x, text in ((23, "02/01/2024"), (108, "Second"), (423, "5.00"), (493, "95.00")):
            page.insert_text((x, 170), text, fontsize=9)
        page.insert_text(
            (25, 260),
            "Opening Balance: 100.00 Closing Balance: 95.00 Total Debits: 10.00 Total Credits: 5.00",
            fontsize=9,
        )
        document.save(path)

    result = extract_local_statement(path, allow_ocr=False)

    assert result["accepted"], result["reasons"]
    assert result["transactions"][0]["balance"] is None
    assert result["transactions"][1]["balance"] == Decimal("95.00")
