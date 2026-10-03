"""Generate a reproducible, digital-only bank statement corpus.

The corpus is deliberately independent of the production parser: labels and gold
rows are built first, then the same case is rendered into a PDF and a JSON sidecar.
It is useful for routing and renderer/parser regression tests without credentials,
providers, or a database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import fitz


DEFAULT_OUTPUT = Path("/tmp/accounting-statement-corpus/generated")
POSITIVE_FAMILIES = (
    "ruled_debit_credit", "borderless", "header_only", "wide_margins",
    "reordered_columns", "wrapped_headings", "amount_drcr", "signed_amount",
    "overdraft", "watermark", "duplicate_glyphs", "repeated_header_footer",
    "repeated_identical_transaction", "multiline_narration_reference",
    "vertical_offset_financial_cells", "split_transaction_pages",
    "continuation_only_page", "sparse_balance_with_totals", "reverse_order",
    "same_day_transactions", "monthname_dates", "yearless_period",
    "multiple_date_columns", "blank_date_ditto", "page_totals_carryforward",
    "no_balances_totals", "no_balances_equation", "rotated_page", "split_date_tokens", "timestamps",
)
NEGATIVE_FAMILIES = (
    "lost_date", "ambiguous_sign", "invalid_money", "unknown_prose_inside_body",
    "conflicting_metadata", "missing_page", "multiaccount", "foreign_currency",
    "credit_card", "balance_mismatch", "missing_account_metadata",
    "unassigned_financial_value",
)
FAMILY_HOLDOUT = {"borderless", "amount_drcr", "yearless_period"}


@dataclass
class Case:
    case_id: str
    family: str
    valid: bool
    expected_route: str
    rows: list[dict[str, str | None]]
    variant: dict[str, object] = field(default_factory=dict)
    negative_reason: str | None = None
    split: str = "dev"
    pdf_path: Path | None = None
    gold_path: Path | None = None


def _money(value: Decimal) -> str:
    return f"{value:.2f}"


def _date_text(day: date, family: str, index: int) -> str:
    if family == "monthname_dates":
        return day.strftime("%d %b %Y")
    if family == "yearless_period":
        return day.strftime("%d %b")
    if family == "same_day_transactions":
        return day.strftime("%d/%m/%Y")
    return day.strftime("%d/%m/%Y")


def _rows(seed: int, family: str, count: int = 5) -> list[dict[str, str | None]]:
    rng = random.Random(seed)
    balance = Decimal("-5000.00") if family == "overdraft" else Decimal("10000.00") + Decimal(rng.randrange(0, 3000))
    opening = balance
    start = date(2026, 4, 1) + timedelta(days=seed % 17)
    rows: list[dict[str, str | None]] = []
    for index in range(count):
        amount = Decimal(rng.randrange(25, 950)) + Decimal(rng.randrange(0, 100)) / 100
        direction = "Deposit" if (index + seed) % 3 == 0 else "Withdrawal"
        balance += amount if direction == "Deposit" else -amount
        transaction_date = start if family == "same_day_transactions" else start + timedelta(days=index)
        description = ("NEFT salary credit" if direction == "Deposit" else "UPI merchant payment")
        if family in {"multiline_narration_reference", "continuation_only_page", "split_transaction_pages"}:
            description += "\nBeneficiary services and invoice settlement"
        reference = f"UTR{seed:04d}{index:02d}"
        if family == "multiline_narration_reference":
            reference += "\nINVOICE-2026"
        rows.append({
            "date": transaction_date.strftime("%d/%m/%Y"),
            "display_date": _date_text(transaction_date, family, index),
            "description": description,
            "amount": _money(amount),
            "direction": direction,
            "balance": _money(balance),
            "reference_number": reference,
        })
    if family == "repeated_identical_transaction" and len(rows) > 1:
        rows[1].update({key: rows[0][key] for key in ("date", "display_date", "description", "amount", "direction", "reference_number")})
        balance = opening
        for row in rows:
            signed = Decimal(row["amount"]) if row["direction"] == "Deposit" else -Decimal(row["amount"])
            balance += signed
            row["balance"] = _money(balance)
    if family == "blank_date_ditto":
        for index in range(1, len(rows), 2):
            rows[index]["date"] = rows[index - 1]["date"]
            rows[index]["display_date"] = '"'
    if family in {"no_balances_totals", "no_balances_equation"}:
        for row in rows:
            row["balance"] = None
    if family == "sparse_balance_with_totals":
        for row in rows[1::2]:
            row["balance"] = None
    return rows


def _case_labels(seed: int, output: Path, *, count: int = 600) -> list[Case]:
    positive_count = round(count * 0.8)
    negative_count = count - positive_count
    cases: list[Case] = []
    for index in range(positive_count):
        family = POSITIVE_FAMILIES[index % len(POSITIVE_FAMILIES)]
        case_id = f"digital-{index + 1:04d}"
        cases.append(Case(case_id, family, True, "local", _rows(seed + index, family), {"seed": seed + index}))
    for index in range(negative_count):
        family = NEGATIVE_FAMILIES[index % len(NEGATIVE_FAMILIES)]
        case_id = f"digital-{positive_count + index + 1:04d}"
        cases.append(Case(case_id, family, False, "reject" if family in {"multiaccount", "foreign_currency", "credit_card", "conflicting_metadata"} else "ai", _rows(seed + positive_count + index, family),
                          {"seed": seed + positive_count + index}, family))

    holdout_needed = count // 5
    for case in cases:
        if case.family in FAMILY_HOLDOUT:
            case.split = "holdout"
    remaining = [c for c in cases if c.split == "dev"]
    extra = max(0, holdout_needed - sum(c.split == "holdout" for c in cases))
    ranked = sorted(remaining, key=lambda c: hashlib.sha256(c.case_id.encode()).hexdigest())
    for case in ranked[:extra]:
        case.split = "holdout"
    for case in cases:
        case.pdf_path = output / f"{case.case_id}.pdf"
        case.gold_path = output / f"{case.case_id}.gold.json"
    return cases


def _columns(family, margin=30):
    fields = [('date', 'Date', 95), ('description', 'Narration', 240), ('reference_number', 'Reference', 120),
              ('debit', 'Debit', 90), ('credit', 'Credit', 90), ('balance', 'Balance', 125)]
    if family == 'multiple_date_columns':
        fields = [('value_date', 'Value Date', 95), ('date', 'Posting Date', 110), *fields[1:]]
    if family == 'wrapped_headings':
        fields[1] = ('description', 'Transaction\nDescription', 240)
    if family == 'amount_drcr':
        fields[3:5] = [('amount', 'Amount', 90), ('direction', 'Dr/Cr', 90)]
    if family == 'signed_amount':
        fields[3:5] = [('amount', 'Signed Amount', 180)]
    if family == 'reordered_columns':
        fields[3], fields[4] = fields[4], fields[3]
    if family in {'no_balances_totals', 'no_balances_equation'}:
        fields = [f for f in fields if f[0] != 'balance']
    scale = (790 - margin) / sum(f[2] for f in fields)
    result = []
    x = margin
    for key, label, width in fields:
        result.append((key, label, x, x + width * scale))
        x += width * scale
    return result


def _source_pages(case):
    """Plan physical fragments from source rows before emitting PDF glyphs."""
    indices = list(range(len(case.rows)))
    if case.family == 'reverse_order':
        indices.reverse()
    if case.family == 'split_transaction_pages':
        return [[(0, 'start')], [(0, 'finish'), *[(i, 'whole') for i in indices[1:]]]]
    if case.family == 'continuation_only_page':
        return [[(0, 'narration_start')], [(0, 'narration_finish')], [(i, 'whole') for i in indices[1:]]]
    per_page = 2 if case.family == 'missing_page' else 3 if case.family in {'conflicting_metadata', 'page_totals_carryforward', 'repeated_header_footer'} else len(indices)
    pages = [[(i, 'whole') for i in indices[start:start + per_page]] for start in range(0, len(indices), per_page)]
    return pages


def _precompute_source_points(case):
    for row in case.rows:
        row['source_points'] = []
    for page, fragments in enumerate(_source_pages(case), 1):
        for slot, (index, _) in enumerate(fragments):
            case.rows[index]['source_points'].append({'page': page, 'x': 30 / 820, 'y': (124 + slot * 48) / 842,
                                                       'w': 760 / 820, 'h': 36 / 842})


def _printed_fields(case, index, fragment):
    row = case.rows[index]
    fields = dict(row)
    fields['debit'] = row['amount'] if row['direction'] == 'Withdrawal' else ''
    fields['credit'] = row['amount'] if row['direction'] == 'Deposit' else ''
    fields['direction'] = 'DR' if row['direction'] == 'Withdrawal' else 'CR'
    fields['date'] = row['display_date']
    fields['balance'] = row['balance'] if row['balance'] is not None else '-'
    if case.family == 'signed_amount':
        fields['amount'] = ('-' if row['direction'] == 'Withdrawal' else '+') + row['amount']
    if case.family == 'multiple_date_columns':
        day = date.fromisoformat('-'.join(reversed(row['date'].split('/'))))
        fields['value_date'] = (day - timedelta(days=1)).strftime('%d/%m/%Y')
        fields['date'] += '\n09:12:00 AM'
    if case.family == 'timestamps':
        fields['date'] += '\n14:35:12'
    if case.family == 'split_date_tokens':
        fields['date'] = fields['date'][:6] + '\n' + fields['date'][6:]
    if fragment in {'start', 'narration_start'}:
        fields['description'] = row['description'].split('\n')[0]
        if fragment == 'start':
            for field in ('debit', 'credit', 'balance', 'reference_number'):
                fields[field] = ''
    if fragment in {'finish', 'narration_finish'}:
        fields['description'] = '\n'.join(row['description'].split('\n')[1:])
        fields['date'] = ''
        if fragment == 'narration_finish':
            for field in ('debit', 'credit', 'balance', 'reference_number'):
                fields[field] = ''
    if case.family == 'lost_date' and index == 2:
        fields['date'] = ''
    if case.family in {'ambiguous_sign', 'invalid_money'} and index == 2:
        direction = 'debit' if row['direction'] == 'Withdrawal' else 'credit'
        fields[direction] = '1O0.OO' if case.family == 'invalid_money' else row['amount'] + (' CR' if direction == 'debit' else ' DR')
    if case.family == 'balance_mismatch' and index == 2:
        fields['balance'] = _money(Decimal(row['balance']) + Decimal('.01'))
    return fields


def render_case(case):
    assert case.pdf_path is not None
    margin = 60 if case.family == 'wide_margins' else 30
    columns = _columns(case.family, margin)
    pages = _source_pages(case)
    ruled = case.family not in {'borderless', 'header_only', 'wrapped_headings', 'wide_margins'}
    with fitz.open() as document:
        for source_page, fragments in enumerate(pages, 1):
            if case.family == 'missing_page' and source_page == 2:
                continue
            page = document.new_page(width=820, height=842)
            bank = 'Synthetic National Bank Credit Card Statement' if case.family == 'credit_card' else 'Synthetic National Bank'
            page.insert_text((margin, 28), bank, fontsize=13)
            account = '999999999999' if case.family == 'conflicting_metadata' and source_page == 2 else '123456789012'
            currency = 'USD' if case.family == 'foreign_currency' else 'INR'
            if case.family != 'missing_account_metadata':
                page.insert_text((margin, 48), f'Account Number: {account}    Currency: {currency}', fontsize=9)
            if case.family == 'multiaccount':
                page.insert_text((margin + 390, 68), 'Account Number: 777777777777', fontsize=9)
            page.insert_text((margin, 68), 'Statement period: 01/04/2026 - 30/04/2026', fontsize=8)
            signed_total = sum((Decimal(r['amount']) * (1 if r['direction'] == 'Deposit' else -1) for r in case.rows), Decimal(0))
            if case.family == 'no_balances_equation':
                page.insert_text((margin, 86), f'Opening Balance: 10000.00    Closing Balance: {_money(Decimal(10000) + signed_total)}', fontsize=8)
            if case.family == 'no_balances_totals':
                debit = sum((Decimal(r['amount']) for r in case.rows if r['direction'] == 'Withdrawal'), Decimal(0))
                credit = sum((Decimal(r['amount']) for r in case.rows if r['direction'] == 'Deposit'), Decimal(0))
                page.insert_text((margin, 86), f'Total Debit Amount: {_money(debit)}    Total Credit Amount: {_money(credit)}', fontsize=8)
            for _, label, x0, _ in columns:
                for line, text in enumerate(label.split('\n')):
                    page.insert_text((x0 + 4, 112 + line * 10), text, fontsize=8)
            bottom = 128 + 48 * len(fragments)
            if ruled or case.family == 'header_only':
                grid_bottom = bottom if ruled else 128
                for x in [c[2] for c in columns] + [columns[-1][3]]:
                    page.draw_line((x, 96), (x, grid_bottom), width=.5)
                for y in [96, 128] + ([128 + 48 * n for n in range(1, len(fragments) + 1)] if ruled else []):
                    page.draw_line((margin, y), (790, y), width=.5)
            for slot, (index, fragment) in enumerate(fragments):
                y = 144 + slot * 48
                fields = _printed_fields(case, index, fragment)
                for key, _, x0, _ in columns:
                    value = str(fields.get(key, ''))
                    shift = 12 if case.family == 'vertical_offset_financial_cells' and key in {'debit', 'credit', 'balance'} else 0
                    for line, text in enumerate(value.split('\n')):
                        page.insert_text((x0 + 4, y + line * 11 + shift), text, fontsize=8)
                        if case.family == 'duplicate_glyphs' and index == 0:
                            page.insert_text((x0 + 4, y + line * 11 + shift), text, fontsize=8)
            if case.family in {'page_totals_carryforward', 'sparse_balance_with_totals'}:
                y = bottom + 16
                selected = [case.rows[i] for i, _ in fragments]
                page.insert_text((margin + 4, y), 'Page Total', fontsize=8)
                for key, direction in [('debit', 'Withdrawal'), ('credit', 'Deposit')]:
                    x = next(c[2] for c in columns if c[0] == key)
                    value = sum((Decimal(r['amount']) for r in selected if r['direction'] == direction), Decimal(0))
                    page.insert_text((x + 4, y), _money(value), fontsize=8)
                if case.family == 'page_totals_carryforward':
                    page.insert_text((margin + 4, y + 18), 'Balance carried forward', fontsize=8)
                    page.insert_text((columns[-1][2] + 4, y + 18), str(selected[-1]['balance']), fontsize=8)
            if case.family in {'unknown_prose_inside_body', 'unassigned_financial_value'}:
                y = bottom + 18
                if case.family == 'unknown_prose_inside_body':
                    page.insert_text((columns[1][2] + 4, y), 'Unexplained adjustment without a transaction date', fontsize=8)
                else:
                    page.insert_text((columns[3][2] + 4, y), '777.00', fontsize=8)
                for x in [c[2] for c in columns] + [790]:
                    page.draw_line((x, bottom), (x, bottom + 36), width=.5)
                page.draw_line((margin, bottom + 36), (790, bottom + 36), width=.5)
            if case.family == 'watermark':
                page.insert_text((260, 270), 'SYNTHETIC SAMPLE', fontsize=38,
                                 morph=(fitz.Point(260, 270), fitz.Matrix(30)), color=(.8, .8, .8))
            if case.family == 'repeated_header_footer':
                page.insert_text((margin, 802), 'Customer care information applies to every page of this document.', fontsize=7)
            page.insert_text((margin, 822), f'Page {source_page} of {len(pages)}', fontsize=7)
            if case.family == 'rotated_page':
                page.set_rotation(90)
        document.save(case.pdf_path, no_new_id=True)


def _gold(case: Case) -> dict[str, object]:
    rows = [] if not case.valid else [{key: row[key] for key in ("date", "description", "amount", "direction", "balance", "reference_number", "source_points")}
                                     for row in case.rows]
    return {"id": case.case_id, "family": case.family, "expected_route": case.expected_route,
            "valid": case.valid, "negative_reason": case.negative_reason,
            "source_rows": case.rows, "rows": rows}


def generate_corpus(output: Path = DEFAULT_OUTPUT, *, seed: int = 20260401, count: int = 600,
                    boundaries: bool = False, clean: bool = True) -> dict[str, object]:
    if count < 1:
        raise ValueError("count must be positive")
    output = Path(output)
    if clean and output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)
    cases = _case_labels(seed, output, count=count)
    manifest_cases = [{"id": c.case_id, "path": c.pdf_path.name, "source": "synthetic",
                       "family": c.family, "statement_group": c.case_id, "split": c.split,
                       "expected_route": c.expected_route, "gold_path": c.gold_path.name,
                       "labelled_before_rendering": True} for c in cases]
    for case in cases:
        _precompute_source_points(case)
        render_case(case)
        case.gold_path.write_text(json.dumps(_gold(case), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    manifest = {"schema_version": 1, "seed": seed, "count": count,
                "valid_count": sum(case.valid for case in cases),
                "negative_count": sum(not case.valid for case in cases),
                "holdout_policy": {"identity_percent": 20,
                "complete_families": sorted(FAMILY_HOLDOUT)}, "cases": manifest_cases,
                "families": {"positive": list(POSITIVE_FAMILIES), "negative": list(NEGATIVE_FAMILIES)}}
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if boundaries:
        _generate_boundaries(output, seed)
    return manifest


def _generate_boundaries(output: Path, seed: int) -> None:
    """Write parser-limit PDFs with labels and gold fixed before drawing."""
    from datetime import date, timedelta

    columns = [20, 105, 290, 365, 435, 505, 595]
    labels = ["Date", "Narration", "Reference", "Debit", "Credit", "Balance"]

    def boundary_rows(case_id: str, records: int) -> list[dict[str, object]]:
        rows = []
        for index in range(records):
            rows.append({
                "date": (date(2026, 1, 1) + timedelta(days=index)).strftime("%d/%m/%Y"),
                "description": f"Boundary record {index + 1:05d}",
                "amount": "100.00", "direction": "Withdrawal",
                "balance": f"{Decimal(1000000 - 100 * index):.2f}",
                "reference_number": f"B{records:05d}{index + 1:05d}",
                "source_points": [{"page": index + 1 if records == 500 else index // 20 + 1,
                                   "x": columns[0] / 620, "y": (124 + (index % (1 if records == 500 else 20)) * 31 - 9) / 800,
                                   "w": (columns[-1] - columns[0]) / 620, "h": 20 / 800}],
            })
        return rows

    def draw_boundary(path: Path, case_id: str, rows: list[dict[str, object]], pages: int, per_page: int) -> None:
        with fitz.open() as document:
            for page_no in range(pages):
                page = document.new_page(width=620, height=800)
                page.insert_text((25, 30), "Synthetic National Bank", fontsize=12)
                page.insert_text((25, 48), "Account Number: 123456789012   Currency: INR", fontsize=8)
                page.insert_text((25, 66), f"Opening Balance: 1000100.00   Page {page_no + 1} of {pages}", fontsize=8)
                for x, label in zip(columns, labels):
                    page.insert_text((x + 3, 105), label, fontsize=7)
                for x in columns:
                    page.draw_line((x, 90), (x, 760), color=(0.78, 0.78, 0.78))
                page.draw_line((columns[0], 90), (columns[-1], 90), color=(0.5, 0.5, 0.5))
                page.draw_line((columns[0], 115), (columns[-1], 115), color=(0.5, 0.5, 0.5))
                start = page_no * per_page
                for row_index, row in enumerate(rows[start:start + per_page]):
                    y = 124 + row_index * 31
                    values = [row["date"], row["description"], row["reference_number"], row["amount"], "", row["balance"]]
                    for x, value in zip(columns, values):
                        page.insert_text((x + 3, y), str(value), fontsize=7)
                    page.draw_line((columns[0], y + 10), (columns[-1], y + 10), color=(0.9, 0.9, 0.9))
                page.insert_text((25, 785), f"{case_id} - page {page_no + 1} of {pages}", fontsize=7)
            document.save(path, no_new_id=True)

    descriptors = []
    for case_id, pages, records, per_page in (("boundary-500-pages", 500, 500, 1),
                                                ("boundary-10000-records", 500, 10000, 20)):
        rows = boundary_rows(case_id, records)
        path = output / f"{case_id}.pdf"
        gold_path = output / f"{case_id}.gold.json"
        draw_boundary(path, case_id, rows, pages, per_page)
        gold_path.write_text(json.dumps({"id": case_id, "family": "boundary", "expected_route": "local",
                                          "valid": True, "rows": rows}, indent=2) + "\n", encoding="utf-8")
        descriptors.append({"id": case_id, "path": path.name, "source": "synthetic", "family": "boundary",
                            "statement_group": "boundary", "split": "holdout", "expected_route": "local",
                            "gold_path": gold_path.name, "pages": pages, "records": records})

    def draw_mixed(page: fitz.Page, family: str, rows: list[dict[str, str | None]]) -> None:
        page.insert_text((25, 30), "Synthetic National Bank", fontsize=12)
        page.insert_text((25, 48), "Account Number: 123456789012   Currency: INR", fontsize=8)
        page.insert_text((25, 66), "Opening Balance: 1000100.00", fontsize=8)
        mixed_labels = ["Date", "Narration", "Reference", "Debit", "Credit", "Balance"]
        if family == "amount_drcr":
            mixed_labels[3:5] = ["Amount", "Dr/Cr"]
        for x, label in zip(columns, mixed_labels):
            page.insert_text((x + 3, 105), label, fontsize=7)
        for x in columns:
            page.draw_line((x, 90), (x, 260), color=(0.78, 0.78, 0.78))
        for row_index, row in enumerate(rows):
            y = 124 + row_index * 27
            values = [row["display_date"], str(row["description"]).split("\n")[0],
                      str(row["reference_number"]).split("\n")[0], row["amount"] if row["direction"] == "Withdrawal" else "",
                      row["amount"] if row["direction"] == "Deposit" else "", row["balance"]]
            if family == "amount_drcr":
                values[3:5] = [row["amount"], "DR" if row["direction"] == "Withdrawal" else "CR"]
            for x, value in zip(columns, values):
                page.insert_text((x + 3, y), str(value or ""), fontsize=7)

    mixed = output / "boundary-mixed.pdf"
    mixed_rows = _rows(seed, "multiline_narration_reference")
    with fitz.open() as document:
        for family in ("ruled_debit_credit", "amount_drcr"):
            page = document.new_page(width=620, height=800)
            draw_mixed(page, family, _rows(seed, family))
        with fitz.open() as source:
            source_page = source.new_page(width=620, height=800)
            draw_mixed(source_page, "ruled_debit_credit", mixed_rows)
            image_page = document.new_page(width=620, height=800)
            image_page.insert_image(image_page.rect, pixmap=source_page.get_pixmap(matrix=fitz.Matrix(1, 1), alpha=False))
        document.save(mixed, no_new_id=True)
    mixed_gold = output / "boundary-mixed.gold.json"
    mixed_gold.write_text(json.dumps({"id": "boundary-mixed", "family": "mixed", "expected_route": "ai",
                                      "valid": True, "rows": []}, indent=2) + "\n", encoding="utf-8")
    descriptors.append({"id": "boundary-mixed", "path": mixed.name, "source": "synthetic", "family": "mixed",
                        "statement_group": "mixed", "split": "holdout", "expected_route": "ai",
                        "gold_path": mixed_gold.name, "pages": 3, "records": 15})
    (output / "boundaries.json").write_text(json.dumps(descriptors, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--seed", type=int, default=20260401)
    parser.add_argument("--count", type=int, default=600)
    parser.add_argument("--boundaries", action="store_true", help="also create optional 500-page/10,000-record PDFs")
    parser.add_argument("--no-clean", action="store_true")
    args = parser.parse_args()
    manifest = generate_corpus(args.output, seed=args.seed, count=args.count,
                               boundaries=args.boundaries, clean=not args.no_clean)
    print(json.dumps({"output": str(args.output), "count": manifest["count"],
                      "valid_count": manifest["valid_count"], "negative_count": manifest["negative_count"]}))


if __name__ == "__main__":
    main()
