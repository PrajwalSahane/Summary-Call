"""Source-labelled digital PDFs with layouts chosen independently of bank templates.

The renderer receives transactions before it draws anything.  Assertions compare
the accepted rows with those source records so a parser cannot pass by dropping
wrapped text, duplicate rows, or an entire page.
"""

from decimal import Decimal

import fitz

from accounting.local_statement import extract_local_statement


_COLUMNS = ("date", "debit", "reference", "description", "balance", "credit")
_HEADINGS = {
    "date": "Settlement\nDate",
    "debit": "Outgoing\n(INR)",
    "reference": "Trace\nReference",
    "description": "Memo /\nDetails",
    "balance": "Ledger\nBalance",
    "credit": "Incoming\n(INR)",
}


def _source_rows():
    """Rows are the gold record; the PDF renderer never invents these values."""
    return [
        {
            "date": "01/04/2026",
            "description": "Invoice 783 settlement / NORTHSTAR SUPPLIES",
            "reference": "TRC-442 A",
            "amount": Decimal("1250.75"),
            "direction": "Withdrawal",
            "balance": Decimal("8749.25"),
        },
        {
            "date": "02/04/2026",
            "description": "Cashback from order 551 / SPRING MARKET",
            "reference": "TRC-778 B",
            "amount": Decimal("125.00"),
            "direction": "Deposit",
            "balance": Decimal("8874.25"),
        },
        {
            # Same date, narration and amount as the previous row is a legitimate duplicate.
            "date": "02/04/2026",
            "description": "Cashback from order 551 / SPRING MARKET",
            "reference": "TRC-779 C",
            "amount": Decimal("125.00"),
            "direction": "Deposit",
            "balance": Decimal("8999.25"),
        },
        {
            # The negative debit is a source-labelled reversal, not a guessed direction.
            "date": "03/04/2026",
            "description": "Standing instruction reversal / RENTAL LEDGER",
            "reference": "TRC-REV D",
            "amount": Decimal("40.50"),
            "direction": "Deposit",
            "balance": Decimal("9039.75"),
            "reversal_column": "debit",
        },
        {
            "date": "04/04/2026",
            "description": "Supplier credit / NORTHSTAR SUPPLIES",
            "reference": "TRC-905 E",
            "amount": Decimal("249.25"),
            "direction": "Deposit",
            "balance": Decimal("9289.00"),
        },
    ]


def _source_summary(rows):
    debit_total = sum(
        (row["amount"] if row["direction"] == "Withdrawal" else Decimal("0"))
        for row in rows
    )
    credit_total = sum(
        (row["amount"] if row["direction"] == "Deposit" else Decimal("0"))
        for row in rows
    )
    # Printed split-column totals preserve a negative source reversal in its
    # original column.  The extractor separately exposes normalized totals.
    for row in rows:
        if row.get("reversal_column") == "debit":
            debit_total -= row["amount"]
            credit_total -= row["amount"]
    return {
        "opening": Decimal("10000.00"),
        "closing": rows[-1]["balance"],
        "debits": debit_total,
        "credits": credit_total,
    }


def _cell(page, bounds, text, *, top, bottom, align=0, fontsize=8):
    x0, x1 = bounds
    lines = str(text).splitlines() or [""]
    line_height = fontsize * 1.25
    first_baseline = top + (bottom - top - line_height * len(lines)) / 2 + fontsize
    for index, line in enumerate(lines):
        width = fitz.get_text_length(line, fontname="helv", fontsize=fontsize)
        if align == 2:
            left = x1 - 3 - width
        elif align == 1:
            left = (x0 + x1 - width) / 2
        else:
            left = x0 + 3
        page.insert_text((left, first_baseline + line_height * index), line,
                         fontsize=fontsize, fontname="helv")


def _display_value(name, value):
    """Force wrapped source cells while retaining the exact whitespace-free value."""
    if name == "reference" and " " in str(value):
        return str(value).replace(" ", "\n", 1)
    if name == "description":
        words = str(value).split()
        if len(words) > 4:
            midpoint = len(words) // 2
            return " ".join(words[:midpoint]) + "\n" + " ".join(words[midpoint:])
    return value


def _render_dynamic(path, rows, *, visible_rows=None, omit=None):
    """Render a shifted, reordered, ruled table from already-defined source rows."""
    visible_rows = rows if visible_rows is None else visible_rows
    omit = omit or {}
    summary = _source_summary(rows)

    # Page two intentionally has different side margins.  Both pages repeat a
    # fresh header, so a generic extractor must infer each table from its own PDF.
    page_specs = ((70, 730, visible_rows[:2]), (45, 705, visible_rows[2:]))
    with fitz.open() as document:
        for page_number, (left, right, page_rows) in enumerate(page_specs, start=1):
            page = document.new_page(width=760, height=620)
            page.insert_text((left, 28), "Harbor Ledger Services", fontsize=11)
            page.insert_text((left, 48), "Account Number: 7700123401    Account Currency: INR", fontsize=9)
            page.insert_text((left, 66), f"Page {page_number} of 2", fontsize=8)
            page.insert_text((left, 84), f"Opening Balance: {summary['opening']:.2f}", fontsize=8)
            page.insert_text((left + 205, 84), f"Closing Balance: {summary['closing']:.2f}", fontsize=8)
            page.insert_text((left, 100), f"Total Debits: {summary['debits']:.2f}", fontsize=8)
            page.insert_text((left + 205, 100), f"Total Credits: {summary['credits']:.2f}", fontsize=8)

            header_top, header_bottom, row_height = 124, 172, 70
            cell_widths = (92, 92, 115, 190, 95, 76)
            x = left
            bounds = {}
            for name, width in zip(_COLUMNS, cell_widths):
                bounds[name] = (x, x + width)
                x += width
            assert x == right

            row_bottom = header_bottom + row_height * len(page_rows)
            for name in _COLUMNS:
                x0, x1 = bounds[name]
                page.draw_line((x0, header_top), (x0, row_bottom), color=(0, 0, 0), width=0.6)
                _cell(
                    page,
                    bounds[name],
                    _HEADINGS[name],
                    top=header_top,
                    bottom=header_bottom,
                    align=2 if name in {"debit", "credit", "balance"} else 0,
                    fontsize=7.5,
                )
            page.draw_line((right, header_top), (right, row_bottom), color=(0, 0, 0), width=0.6)
            for y in (header_top, header_bottom, *(header_bottom + row_height * i for i in range(1, len(page_rows) + 1))):
                page.draw_line((left, y), (right, y), color=(0, 0, 0), width=0.6)

            for row_index, row in enumerate(page_rows):
                top = header_bottom + row_height * row_index
                bottom = top + row_height
                row_omit = set(omit.get(rows.index(row), ()))
                debit = ""
                credit = ""
                if row["direction"] == "Withdrawal":
                    debit = f"{row['amount']:.2f}"
                else:
                    credit = f"{row['amount']:.2f}"
                if row.get("reversal_column") == "debit":
                    debit, credit = f"-{row['amount']:.2f}", ""
                values = {
                    "date": row["date"],
                    "debit": debit,
                    "reference": row["reference"],
                    "description": row["description"],
                    "balance": f"{row['balance']:.2f}",
                    "credit": credit,
                }
                for name, value in values.items():
                    if name in row_omit:
                        continue
                    _cell(
                        page,
                        bounds[name],
                        _display_value(name, value),
                        top=top,
                        bottom=bottom,
                        align=2 if name in {"debit", "credit", "balance"} else 0,
                        fontsize=8,
                    )

            # These paragraphs are outside the finite table rectangle and must
            # never become transaction narration or financial cells.
            page.insert_text((left, row_bottom + 74), "Legal notice: retain this statement for your records.", fontsize=8)
            page.insert_text((left, row_bottom + 90), "This computer generated document requires no signature.", fontsize=8)
        document.save(path)
    return path


def _assert_rows_match(result, source_rows):
    assert result["accepted"], result["reasons"]
    assert result["meta"]["account_number"] == "7700123401"
    assert len(result["transactions"]) == len(source_rows)
    actual = result["transactions"]
    for got, expected in zip(actual, source_rows):
        assert got["date"] == expected["date"]
        assert " ".join(got["description"].split()) == " ".join(expected["description"].split())
        assert " ".join(got["reference_number"].split()) == " ".join(expected["reference"].split())
        assert isinstance(got["amount"], Decimal)
        assert got["amount"] == expected["amount"]
        assert got["direction"] == expected["direction"]
        assert isinstance(got["balance"], Decimal)
        assert got["balance"] == expected["balance"]


def test_source_labelled_generic_layout_preserves_rows_and_signed_summary(tmp_path):
    source = _source_rows()
    result = extract_local_statement(_render_dynamic(tmp_path / "dynamic.pdf", source))

    _assert_rows_match(result, source)
    assert result["summary"]["opening_balance"] == Decimal("10000.00")
    assert result["summary"]["closing_balance"] == Decimal("9289.00")
    assert result["summary"]["total_debits"] == Decimal("1250.75")
    assert result["summary"]["total_credits"] == Decimal("539.75")
    assert result["summary_evidence"]["normalization"] == "signed_column_reversals"
    assert result["summary_evidence"]["printed_summary"]["total_debits"] == Decimal("1210.25")
    assert result["summary_evidence"]["printed_summary"]["total_credits"] == Decimal("499.25")
    assert result["transactions"][3]["source_reversal"] == {
        "column": "debit",
        "amount": Decimal("-40.50"),
        "text": "-40.50",
    }
    assert result["diagnostics"]["transaction_order"] == "physical"


def test_missing_transaction_page_cannot_be_dropped_when_totals_claim_full_source(tmp_path):
    source = _source_rows()
    # Keep the page split and printed totals for all five source rows, but omit
    # the last page's rows from the rendered table.
    result = extract_local_statement(
        _render_dynamic(tmp_path / "missing-page.pdf", source, visible_rows=source[:2])
    )

    assert not result["accepted"]
    assert len(result["transactions"]) < len(source)
    assert any(reason in result["reasons"] for reason in (
        "running_balance_mismatch",
        "printed_summary_mismatch",
        "incomplete_page_coverage",
    ))


def test_blank_source_narration_preserves_all_other_labelled_fields(tmp_path):
    from accounting.local_contract import _valid_local_candidate
    source = _source_rows()
    source[1]['description'] = ''
    result = extract_local_statement(_render_dynamic(tmp_path / "blank-description.pdf", source))

    _assert_rows_match(result, source)
    assert _valid_local_candidate(result)
    assert result['transactions'][1]['source_blank_fields'] == ['description']


def test_missing_amount_still_rejects_a_row_with_blank_narration(tmp_path):
    source = _source_rows()
    source[1]['description'] = ''
    result = extract_local_statement(
        _render_dynamic(tmp_path / "missing-amount.pdf", source, omit={1: {"credit"}})
    )
    assert not result['accepted']
