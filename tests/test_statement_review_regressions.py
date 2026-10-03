"""Concrete fail-open cases found during local statement review."""

import fitz

from accounting.local_statement import extract_local_statement


def test_parseable_money_in_unknown_auxiliary_column_is_not_discarded(tmp_path):
    path = tmp_path / "auxiliary-money.pdf"
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        page.insert_text((25, 30), "Bank Name: Synthetic Bank", fontsize=10)
        page.insert_text((25, 50), "Account Number: 123456", fontsize=10)
        columns = (20, 105, 200, 280, 355, 420, 490, 580)
        for x in columns:
            page.draw_line((x, 90), (x, 180))
        for y in (90, 115, 180):
            page.draw_line((20, y), (580, y))
        for x, text in zip(columns, ("Date", "Narration", "Category", "Reference", "Debit", "Credit", "Balance")):
            page.insert_text((x + 3, 106), text, fontsize=9)
        for x, text in (
            (23, "01/04/2026"),
            (108, "Coffee"),
            (203, "999.00"),
            (283, "REF"),
            (358, "10.00"),
            (493, "90.00"),
        ):
            page.insert_text((x, 145), text, fontsize=9)
        document.save(path)

    result = extract_local_statement(path, allow_ocr=False)

    assert not result["accepted"]
