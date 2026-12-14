"""Build 50 independent interpretation holdout statements and frozen labels."""

from __future__ import annotations

import argparse
import hashlib
import json
import textwrap
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import fitz


SEED = 20260919
FAMILIES = (
    "ledger_panelized",
    "remittance_grid",
    "activity_register",
    "reconciliation_strip",
    "folio_continuation",
)
NEGATIVE_REASONS = (
    "zero_net_omission",
    "summary_count_mismatch",
    "account_change",
    "unsupported_currency",
)


def _sha(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def _rows(seed: int, *, same_day: bool, reversal: bool, wrapped: bool) -> list[dict[str, str]]:
    opening = Decimal("24000.00") + Decimal(seed % 700)
    start = date(2026, 5, 4) + timedelta(days=seed % 9)
    amounts = (Decimal("1250.00"), Decimal("1250.00"), Decimal("318.40"), Decimal("980.00"), Decimal("77.15"), Decimal("410.00"))
    directions = ("Deposit", "Withdrawal", "Withdrawal", "Deposit", "Withdrawal", "Deposit")
    balance = opening
    rows = []
    for index, (amount, direction) in enumerate(zip(amounts, directions)):
        if reversal and index == 2:
            amount, direction = Decimal("318.40"), "Deposit"
        balance += amount if direction == "Deposit" else -amount
        transaction_date = start if same_day and index < 2 else start + timedelta(days=index)
        description = "Payroll settlement / reversal review" if reversal and index == 2 else (
            "Vendor remittance for invoice 4471 / service period May 2026" if wrapped else
            ("Customer receipt" if direction == "Deposit" else "Supplier payment")
        )
        rows.append({
            "date": transaction_date.strftime("%d/%m/%Y"),
            "description": description,
            "amount": f"{amount:.2f}",
            "direction": direction,
            "balance": f"{balance:.2f}",
            "reference_number": f"TRX{seed:05d}{index:02d}",
        })
    return rows


def _summary(rows: list[dict[str, str]], opening: str) -> dict[str, str | int]:
    debits = sum((Decimal(row["amount"]) for row in rows if row["direction"] == "Withdrawal"), Decimal(0))
    credits = sum((Decimal(row["amount"]) for row in rows if row["direction"] == "Deposit"), Decimal(0))
    return {"opening_balance": opening, "closing_balance": rows[-1]["balance"],
            "total_debits": f"{debits:.2f}", "total_credits": f"{credits:.2f}",
            "transaction_count": len(rows),
            "debit_count": sum(row["direction"] == "Withdrawal" for row in rows),
            "credit_count": sum(row["direction"] == "Deposit" for row in rows)}


def _source_points(family: str, row_index: int) -> list[dict[str, float | int]]:
    columns = _columns(family)
    right = sum(width for _, _, width in columns) + 34
    page = 1 if row_index < 3 else 2
    slot = row_index % 3
    point = {"page": page, "x": 34 / 790, "y": (138 + slot * 46) / 440,
             "w": (right - 34) / 790, "h": 35 / 440}
    if family == "folio_continuation" and row_index == 2:
        return [point, {"page": 2, "x": 129 / 790, "y": 80 / 440,
                        "w": 250 / 790, "h": 28 / 440}]
    return [point]


def _columns(family: str) -> list[tuple[str, str, float]]:
    if family == "ledger_panelized":
        return [("date", "Value\nDate", 86), ("description", "Ledger narrative", 225),
                ("reference_number", "Trace ID", 110), ("amount", "Movement", 82),
                ("direction", "Type", 55), ("balance", "Position", 105)]
    if family == "remittance_grid":
        return [("date", "Posting\nDate", 90), ("description", "Remittance details / beneficiary", 245),
                ("reference_number", "Bank reference", 120), ("debit", "Paid out", 85),
                ("credit", "Received", 85), ("balance", "Available balance", 110)]
    if family == "activity_register":
        return [("date", "Activity date", 95), ("reference_number", "Entry code", 115),
                ("description", "Activity description", 220), ("amount", "Amount", 90),
                ("direction", "Dr / Cr", 65), ("balance", "Running total", 105)]
    if family == "reconciliation_strip":
        return [("reference_number", "Reference", 120), ("date", "Effective date", 100),
                ("description", "Narrative", 220), ("balance", "Closing position", 110),
                ("amount", "Signed value", 100)]
    return [("date", "Date of entry", 95), ("description", "Details\ncontinued", 250),
            ("reference_number", "Reference", 120), ("debit", "Debit", 85),
            ("credit", "Credit", 85), ("balance", "Balance", 110)]


def _description_lines(description: str, width: int = 34) -> list[str]:
    return textwrap.wrap(description, width=width, break_long_words=False, break_on_hyphens=False) or [""]


def _draw_page(page: fitz.Page, family: str, rows: list[dict[str, str]], page_no: int,
               account: str, currency: str, summary: dict[str, str | int], *, negative: str | None) -> None:
    columns = _columns(family)
    page.insert_text((34, 30), {
        "ledger_panelized": "Northstar Cooperative / Ledger activity",
        "remittance_grid": "Northstar Cooperative — Remittance advice",
        "activity_register": "Northstar Cooperative | Account activity register",
        "reconciliation_strip": "Northstar Cooperative • Reconciliation folio",
        "folio_continuation": "Northstar Cooperative transaction folio",
    }[family], fontsize=12)
    page.insert_text((34, 49), f"Account identifier: {account}    Denomination: {currency}", fontsize=8)
    page.insert_text((34, 64), f"Cycle: {summary['period_start']} through {summary['period_end']}", fontsize=8)
    if family == "activity_register":
        page.insert_text((34, 82), f"Entries {summary['transaction_count']}    Monetary debits {summary['total_debits']}    monetary credits {summary['total_credits']}", fontsize=8)
    if family == "reconciliation_strip":
        page.insert_text((34, 82), f"Opening position {summary['opening_balance']} | Closing position {summary['closing_balance']}", fontsize=8)
    x = 34
    positions = {}
    for key, label, width in columns:
        positions[key] = x
        for line, text in enumerate(label.split("\n")):
            page.insert_text((x, 112 + line * 10), text, fontsize=8)
        x += width
    start = (0 if page_no == 1 else 3)
    selected = rows[start:start + 3]
    for slot, row in enumerate(selected):
        y = 150 + slot * 46
        values = dict(row)
        values["debit"] = row["amount"] if row["direction"] == "Withdrawal" else ""
        values["credit"] = row["amount"] if row["direction"] == "Deposit" else ""
        values["amount"] = ("-" if row["direction"] == "Withdrawal" else "+") + row["amount"] if family == "reconciliation_strip" else row["amount"]
        values["direction"] = "DR" if row["direction"] == "Withdrawal" else "CR"
        for key, _, _ in columns:
            if key == "description" and family == "folio_continuation" and page_no == 1 and slot == 2:
                lines = [str(values.get(key, "")).split(" / ", 1)[0] + " /"]
            else:
                lines = _description_lines(str(values.get(key, ""))) if key == "description" else [str(values.get(key, ""))]
            for line, text in enumerate(lines):
                page.insert_text((positions[key], y + line * 11), text, fontsize=8)
    if family == "folio_continuation" and page_no == 2 and len(rows) >= 3:
        tail = _description_lines(rows[2]["description"].split(" / ", 1)[1]) if " / " in rows[2]["description"] else []
        if tail:
            page.insert_text((129, 95), "Continuation: " + " ".join(tail), fontsize=8)
    if family == "ledger_panelized":
        page.draw_rect(fitz.Rect(24, 92, 735, 310), color=(0.3, 0.3, 0.3), width=.5)
        page.insert_text((34, 335), "Ledger panel A: posted entries", fontsize=8)
    elif family == "remittance_grid":
        for y in (96, 138, 184, 230, 276, 322):
            page.draw_line((28, y), (760, y), width=.5)
    elif family == "activity_register":
        page.draw_line((34, 98), (760, 98), width=1)
        page.insert_text((34, 335), "Register totals are informational; row amounts remain authoritative.", fontsize=8)
    elif family == "reconciliation_strip":
        page.draw_rect(fitz.Rect(24, 90, 735, 312), color=(0.3, 0.3, 0.3), width=.5)
        page.insert_text((34, 336), "Reconciliation strip / signed movement review", fontsize=8)
    else:
        page.insert_text((34, 335), "Continuation of transaction details follows on the next folio.", fontsize=8)
    if family == "activity_register":
        page.insert_text((34, 366), f"Summary counts: entries {summary['transaction_count']} | debit lines {summary['debit_count']} | credit lines {summary['credit_count']}", fontsize=8)
    elif negative == "summary_count_mismatch" and page_no == 1:
        page.insert_text((34, 366), f"Summary counts: entries {summary['transaction_count']} | debit lines {summary['debit_count']} | credit lines {summary['credit_count']}", fontsize=8)
    if negative == "summary_count_mismatch" and page_no == 2:
        page.insert_text((34, 382), f"Summary counts: entries 7 | debit lines {summary['debit_count']} | credit lines {summary['credit_count']}", fontsize=8)
    page.insert_text((34, 405), f"Folio {page_no} of 2", fontsize=8)


def generate(output: Path, *, seed: int = SEED, manifest_path: Path | None = None) -> dict[str, object]:
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"refusing to replace nonempty output directory: {output}")
    output.mkdir(parents=True)
    records = []
    for family_index, family in enumerate(FAMILIES):
        for variant in range(10):
            case_id = f"interpretation-{family_index + 1}-{variant + 1:02d}"
            negative = NEGATIVE_REASONS[variant - 6] if variant >= 6 else None
            same_day = family == "ledger_panelized" or variant % 3 == 0
            reversal = family == "reconciliation_strip" or variant % 4 == 0
            wrapped = family in {"remittance_grid", "folio_continuation"}
            rows = _rows(seed + family_index * 100 + variant, same_day=same_day, reversal=reversal, wrapped=wrapped)
            opening = f"{Decimal(rows[0]['balance']) - (Decimal(rows[0]['amount']) if rows[0]['direction'] == 'Deposit' else -Decimal(rows[0]['amount'])):.2f}"
            source_summary = _summary(rows, opening)
            source_summary["period_start"] = min(row["date"] for row in rows)
            source_summary["period_end"] = max(row["date"] for row in rows)
            summary = {key: source_summary[key] for key in ("period_start", "period_end")}
            if family == "activity_register":
                summary.update({key: source_summary[key] for key in ("transaction_count", "total_debits", "total_credits", "debit_count", "credit_count")})
            elif family == "reconciliation_strip":
                summary.update({key: source_summary[key] for key in ("opening_balance", "closing_balance")})
            source_rows = []
            for index, row in enumerate(rows):
                source_rows.append({**row, "source_points": _source_points(family, index)})
            gold_rows = source_rows if negative is None else []
            meta = {"account_number": "ACCT-8842-1190", "bank_name": "Northstar Cooperative", "currency": "INR"}
            expected = "local" if negative is None else "reject" if negative in {"account_change", "unsupported_currency"} else "ai"
            if negative == "account_change":
                meta["account_number"] = "CONFLICTING-ACCOUNT"
            if negative == "unsupported_currency":
                meta["currency"] = "USD"
            if negative == "zero_net_omission":
                source_rows[0]["omitted_from_render"] = True
                source_rows[1]["omitted_from_render"] = True
                source_rows[0]["source_points"] = []
                source_rows[1]["source_points"] = []
            if negative == "summary_count_mismatch":
                summary.update({key: source_summary[key] for key in ("transaction_count", "debit_count", "credit_count")})
                summary["mismatched_transaction_count"] = 7
            source_definition = {"family": family, "variant": variant, "rows": source_rows, "meta": meta,
                                 "source_summary": source_summary, "summary": summary, "negative_reason": negative}
            gold = {"id": case_id, "family": family, "valid": negative is None, "expected_route": expected,
                    "negative_reason": negative, "rows": gold_rows, "source_rows": source_rows,
                    "meta": meta, "summary": summary, "source_summary": source_summary,
                    "source_definition_sha256": _sha(source_definition)}
            gold_path = output / f"{case_id}.gold.json"
            gold_path.write_text(json.dumps(gold, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            pdf_path = output / f"{case_id}.pdf"
            rendered_rows = [{**row, "_source_index": index} for index, row in enumerate(rows)
                             if negative != "zero_net_omission" or index not in {0, 1}]
            with fitz.open() as document:
                for page_no in (1, 2):
                    page = document.new_page(width=790, height=440)
                    account = "ACCT-8842-1190" if not (negative == "account_change" and page_no == 2) else "ACCT-9900-5521"
                    currency = "USD" if negative == "unsupported_currency" else "INR"
                    _draw_page(page, family, rendered_rows, page_no, account, currency, source_summary, negative=negative)
                document.save(pdf_path, no_new_id=True)
            records.append({"id": case_id, "path": pdf_path.name, "gold_path": gold_path.name,
                            "family": family, "statement_group": case_id,
                            "source": "synthetic_interpretation", "split": "corrected_regression",
                            "purpose": "routing" if negative == "unsupported_currency" else "extraction",
                            "valid": negative is None, "expected_route": expected,
                            "negative_reason": negative, "source_sha256": _sha(source_definition),
                            "labels_sha256": hashlib.sha256(gold_path.read_bytes()).hexdigest(),
                            "gold_sha256": hashlib.sha256(gold_path.read_bytes()).hexdigest(),
                            "pdf_sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
                            "sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
                            "labelled_before_rendering": True})
    manifest = {"schema_version": 3, "seed": seed, "count": len(records), "valid_count": 30,
                "negative_count": 20, "families": list(FAMILIES), "records": records,
                "holdout_policy": "source-corrected regression on five previously examined families; not a blind holdout"}
    manifest_file = output / "manifest.json"
    manifest_file.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if manifest_path is not None:
        manifest_path = Path(manifest_path)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(manifest_file.read_text(), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("var/interpretation-holdouts-v3"))
    parser.add_argument("--manifest", type=Path, help="Optional additional manifest copy; use a new path")
    args = parser.parse_args()
    if args.manifest and args.manifest.exists():
        parser.error('manifest exists; frozen corpus manifests must not be overwritten')
    manifest = generate(args.output, manifest_path=args.manifest)
    print(json.dumps({"output": str(args.output), "count": manifest["count"], "valid_count": manifest["valid_count"], "negative_count": manifest["negative_count"]}))


if __name__ == "__main__":
    main()
