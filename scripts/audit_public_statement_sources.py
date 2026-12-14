"""Audit printed running balances in the public Agami digital PDFs.

This audit intentionally does not load the released JSON labels.  It reads only
the words and coordinates in each PDF, so the arithmetic result is independent
of the publisher's transaction snapshots.

The two Agami layouts are deliberately kept as small, explicit readers:

* Type1 has a transaction date at the left edge and debit/credit/balance
  values in fixed printed columns.
* Type2 has a numbered row, a Cr/Dr marker, a transaction amount, and an
  available balance in fixed printed columns.

Descriptions can wrap across lines.  A row is anchored by its left date (Type1)
or its left row number plus transaction id (Type2); only values on that printed
row are used for the arithmetic check.  Failed rows have no printed amount and
are reported separately rather than treated as zero-value transactions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable

import fitz


AUDIT_VERSION = "2026-09-19-pdf-words-v1"
MONEY_RE = re.compile(r"^-?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}$")
TYPE1_DATE_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")
ROW_NUMBER_RE = re.compile(r"^\d+$")
TXN_ID_RE = re.compile(r"^S\d+$")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _money(value: str) -> Decimal:
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation as exc:  # pragma: no cover - guarded by MONEY_RE
        raise ValueError(f"invalid printed money value: {value!r}") from exc


def _word_row(words: list[tuple[Any, ...]], y: float, tolerance: float = 1.1) -> list[tuple[Any, ...]]:
    return [word for word in words if abs(float(word[1]) - y) <= tolerance]


def _same_line_money(words: Iterable[tuple[Any, ...]], *, minimum_x: float) -> list[tuple[Any, ...]]:
    return [
        word
        for word in words
        if float(word[0]) >= minimum_x and MONEY_RE.fullmatch(str(word[4]))
    ]


def _summary_amount(words: list[tuple[Any, ...]], label: str) -> Decimal | None:
    """Read the printed value on the same line as Opening/Closing Balance."""
    for word in words:
        if word[4] != label:
            continue
        values = [
            item
            for item in _word_row(words, float(word[1]))
            if float(item[0]) > 200 and MONEY_RE.fullmatch(str(item[4]))
        ]
        if values:
            return _money(str(values[-1][4]))
    return None


def _decimal_text(value: Decimal | None) -> str | None:
    return format(value, ".2f") if value is not None else None


def _type1_rows(page: fitz.Page) -> tuple[list[dict[str, Any]], list[str]]:
    words = page.get_text("words")
    starts = [
        word
        for word in words
        if float(word[0]) < 70 and TYPE1_DATE_RE.fullmatch(str(word[4]))
    ]
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for word in starts:
        row_words = _word_row(words, float(word[1]))
        financial = _same_line_money(row_words, minimum_x=380)
        balances = [item for item in financial if float(item[0]) >= 515]
        amounts = [item for item in financial if float(item[0]) < 515]
        amount_word = amounts[0] if amounts else None
        balance_word = balances[-1] if balances else None
        direction = None
        amount = None
        if amount_word is not None:
            amount = _money(str(amount_word[4]))
            # Amounts are right-aligned.  A long credit token can begin well
            # left of a short credit token, so classify by its center rather
            # than its left edge.
            amount_center = (float(amount_word[0]) + float(amount_word[2])) / 2
            direction = "CR" if amount_center >= 455 else "DR"
        balance = _money(str(balance_word[4])) if balance_word else None
        if balance is None:
            errors.append(f"page {page.number + 1}, y={float(word[1]):.1f}: missing balance")
        rows.append(
            {
                "page": page.number + 1,
                "y": round(float(word[1]), 2),
                "printed_row": str(word[4]),
                "date": str(word[4]),
                "amount": _decimal_text(amount),
                "direction": direction,
                "balance": _decimal_text(balance),
                "amount_token_count": len(amounts),
                "balance_token_count": len(balances),
                "failed_text_nearby": any(
                    "FAILED" in str(item[4])
                    for item in words
                    if abs(float(item[1]) - float(word[1])) < 20
                ),
            }
        )
    return rows, errors


def _type2_rows(page: fitz.Page) -> tuple[list[dict[str, Any]], list[str]]:
    words = page.get_text("words")
    starts: list[tuple[Any, ...]] = []
    for word in words:
        if float(word[0]) >= 45 or not ROW_NUMBER_RE.fullmatch(str(word[4])):
            continue
        row_words = _word_row(words, float(word[1]))
        if any(
            45 < float(item[0]) < 95 and TXN_ID_RE.fullmatch(str(item[4]))
            for item in row_words
        ):
            starts.append(word)

    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for word in starts:
        row_words = _word_row(words, float(word[1]))
        financial = _same_line_money(row_words, minimum_x=450)
        balances = [item for item in financial if float(item[0]) >= 515]
        amounts = [item for item in financial if float(item[0]) < 515]
        amount_word = amounts[-1] if amounts else None
        balance_word = balances[-1] if balances else None
        directions = [
            str(item[4])
            for item in row_words
            if 420 <= float(item[0]) < 460 and str(item[4]) in {"DR", "CR"}
        ]
        direction = directions[-1] if directions else None
        amount = _money(str(amount_word[4])) if amount_word else None
        balance = _money(str(balance_word[4])) if balance_word else None
        if balance is None:
            errors.append(f"page {page.number + 1}, y={float(word[1]):.1f}: missing balance")
        rows.append(
            {
                "page": page.number + 1,
                "y": round(float(word[1]), 2),
                "printed_row": str(word[4]),
                "date": next(
                    (
                        str(item[4])
                        for item in row_words
                        if 95 < float(item[0]) < 145 and "/" in str(item[4])
                    ),
                    None,
                ),
                "amount": _decimal_text(amount),
                "direction": direction,
                "balance": _decimal_text(balance),
                "amount_token_count": len(amounts),
                "balance_token_count": len(balances),
                "failed_text_nearby": any(
                    "FAILED" in str(item[4])
                    for item in words
                    if abs(float(item[1]) - float(word[1])) < 20
                ),
            }
        )
    return rows, errors


def _audit_pdf(path: Path, family: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    with fitz.open(path) as document:
        page_count = document.page_count
        opening = None
        closing = None
        for page in document:
            words = page.get_text("words")
            opening = opening or _summary_amount(words, "Opening")
            closing = closing or _summary_amount(words, "Closing")
            page_rows, page_errors = (
                _type1_rows(page) if family == "type1" else _type2_rows(page)
            )
            rows.extend(page_rows)
            errors.extend(page_errors)

    running = opening
    adjacent_running = opening
    cumulative_mismatches: list[dict[str, Any]] = []
    adjacent_mismatches: list[dict[str, Any]] = []
    missing_amount = []
    balance_count_errors = []
    amount_count_errors = []
    missing_direction = []
    for index, row in enumerate(rows, start=1):
        if row["balance_token_count"] != 1:
            balance_count_errors.append(index)
        if row["amount_token_count"] > 1:
            amount_count_errors.append(index)
        if row["amount"] is None:
            missing_amount.append(index)
            continue
        if row["direction"] not in {"DR", "CR"}:
            missing_direction.append(index)
            errors.append(f"row {index}: missing printed Cr/Dr direction")
            continue
        if running is None:
            errors.append(f"row {index}: missing printed opening balance")
            continue
        amount = Decimal(row["amount"])
        delta = amount if row["direction"] == "CR" else -amount
        running += delta
        adjacent_expected = adjacent_running + delta if adjacent_running is not None else None
        printed_balance = Decimal(row["balance"]) if row["balance"] is not None else None
        mismatch = {
            "row": index,
            "page": row["page"],
            "printed_row": row["printed_row"],
            "date": row["date"],
            "direction": row["direction"],
            "amount": row["amount"],
            "printed_balance": row["balance"],
        }
        if printed_balance is None or running != printed_balance:
            cumulative_mismatches.append(
                {**mismatch, "computed_balance": _decimal_text(running)}
            )
        if adjacent_expected is None or printed_balance is None or adjacent_expected != printed_balance:
            adjacent_mismatches.append(
                {**mismatch, "computed_balance": _decimal_text(adjacent_expected)}
            )
        # The next adjacent comparison uses the printed balance as its new
        # anchor. This counts each independently wrong printed step once,
        # instead of counting propagated drift repeatedly.
        adjacent_running = printed_balance

    failed_missing = [
        index for index in missing_amount if rows[index - 1]["failed_text_nearby"]
    ]
    unexplained_missing = [index for index in missing_amount if index not in failed_missing]
    return {
        "id": path.stem,
        "family": family,
        "path": path.as_posix(),
        "source_sha256": _sha256(path),
        "pdf_pages": page_count,
        "printed_opening_balance": _decimal_text(opening),
        "printed_closing_balance": _decimal_text(closing),
        "printed_transaction_rows": len(rows),
        "rows_with_printed_amount": len(rows) - len(missing_amount),
        "rows_without_printed_amount": len(missing_amount),
        "failed_rows_without_amount": failed_missing,
        "unexplained_rows_without_amount": unexplained_missing,
        "balance_mismatch_count": len(cumulative_mismatches),
        "balance_mismatch_count_cumulative": len(cumulative_mismatches),
        "balance_mismatch_count_adjacent": len(adjacent_mismatches),
        "first_balance_mismatch": cumulative_mismatches[0] if cumulative_mismatches else None,
        "first_cumulative_balance_mismatch": cumulative_mismatches[0] if cumulative_mismatches else None,
        "first_adjacent_balance_mismatch": adjacent_mismatches[0] if adjacent_mismatches else None,
        "rows_with_balance_token_count_error": balance_count_errors,
        "rows_with_multiple_amount_tokens": amount_count_errors,
        "rows_with_missing_direction": missing_direction,
        "parse_error_count": len(errors),
        "last_computed_balance": _decimal_text(running),
        "printed_closing_delta": (
            _decimal_text(running - closing) if running is not None and closing is not None else None
        ),
        "parse_errors": errors,
    }


def audit(source_root: Path) -> dict[str, Any]:
    records = []
    for family in ("type1", "type2"):
        paths = sorted((source_root / family).glob("agami-*.pdf"))
        for path in paths:
            records.append(_audit_pdf(path, family))
    records.sort(key=lambda record: (record["family"], record["id"]))

    by_family = {}
    for family in ("type1", "type2"):
        subset = [record for record in records if record["family"] == family]
        by_family[family] = _aggregate(subset)
    return {
        "audit_version": AUDIT_VERSION,
        "source_root": source_root.as_posix(),
        "source_kind": "public Agami digital PDFs",
        "independent_method": {
            "library": f"PyMuPDF {fitz.VersionBind}",
            "input": "PDF text words and coordinates only",
            "publisher_json_used_for_arithmetic": False,
            "ocr_used": False,
            "provider_calls": 0,
            "money_precision": "Decimal from printed tokens after comma removal",
            "type1_row_anchor": "left Txn Date token DD-MM-YYYY at x < 70; amount/balance columns by printed x, with debit/credit classified from the monetary token center",
            "type2_row_anchor": "left row number plus S transaction id; Cr/Dr, amount, balance by printed x",
            "running_balance": "opening + credits - debits, skipping rows with no printed amount",
            "cumulative_mismatch": "compare every printed balance with the running opening-anchored balance",
            "adjacent_mismatch": "compare each printed balance with the prior printed balance plus the current signed amount, then reset the anchor to that printed balance",
            "failed_row_policy": "rows without a printed amount are separately checked for nearby FAILED text and never treated as zero arithmetic",
            "equality_tolerance": "exact Decimal cents",
        },
        "aggregate": _aggregate(records),
        "by_family": by_family,
        "files": records,
    }


def _aggregate(records: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "files": len(records),
        "files_with_any_balance_mismatch": sum(record["balance_mismatch_count_cumulative"] > 0 for record in records),
        "files_with_zero_balance_mismatches": sum(record["balance_mismatch_count_cumulative"] == 0 for record in records),
        "total_printed_transaction_rows": sum(record["printed_transaction_rows"] for record in records),
        "total_rows_with_printed_amount": sum(record["rows_with_printed_amount"] for record in records),
        "total_rows_without_printed_amount": sum(record["rows_without_printed_amount"] for record in records),
        "total_failed_rows_without_amount": sum(len(record["failed_rows_without_amount"]) for record in records),
        "files_with_unexplained_missing_amount": sum(bool(record["unexplained_rows_without_amount"]) for record in records),
        "total_balance_mismatches": sum(record["balance_mismatch_count_cumulative"] for record in records),
        "total_cumulative_balance_mismatches": sum(record["balance_mismatch_count_cumulative"] for record in records),
        "total_adjacent_balance_mismatches": sum(record["balance_mismatch_count_adjacent"] for record in records),
        "files_with_any_adjacent_balance_mismatch": sum(record["balance_mismatch_count_adjacent"] > 0 for record in records),
        "files_with_zero_adjacent_balance_mismatches": sum(record["balance_mismatch_count_adjacent"] == 0 for record in records),
        "files_with_balance_token_count_errors": sum(bool(record["rows_with_balance_token_count_error"]) for record in records),
        "rows_with_balance_token_count_errors": sum(len(record["rows_with_balance_token_count_error"]) for record in records),
        "files_with_multiple_amount_tokens": sum(bool(record["rows_with_multiple_amount_tokens"]) for record in records),
        "rows_with_multiple_amount_tokens": sum(len(record["rows_with_multiple_amount_tokens"]) for record in records),
        "files_with_missing_direction": sum(bool(record["rows_with_missing_direction"]) for record in records),
        "rows_with_missing_direction": sum(len(record["rows_with_missing_direction"]) for record in records),
        "files_with_parse_errors": sum(record["parse_error_count"] > 0 for record in records),
        "total_parse_errors": sum(record["parse_error_count"] for record in records),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-root",
        type=Path,
        default=Path("Docs/public-bank-statements/01-indian-digital"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("Docs/DYNAMIC_SOURCE_AUDIT.json"),
    )
    args = parser.parse_args()
    result = audit(args.source_root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["aggregate"], sort_keys=True))


if __name__ == "__main__":
    main()
