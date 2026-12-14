"""Independent checks for the synthetic statement corpus builder."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import fitz

from scripts.generate_statement_cases import (
    FAMILY_HOLDOUT,
    NEGATIVE_FAMILIES,
    POSITIVE_FAMILIES,
    generate_corpus,
)


def _manifest_digest(output: Path) -> str:
    return hashlib.sha256((output / "manifest.json").read_bytes()).hexdigest()


def test_small_corpus_has_labeled_cases_and_expected_split(tmp_path):
    manifest = generate_corpus(tmp_path / "corpus", seed=7, count=40)
    assert manifest["count"] == 40
    assert manifest["valid_count"] == 32
    assert manifest["negative_count"] == 8
    assert len(manifest["cases"]) == 40
    assert sum(case["split"] == "holdout" for case in manifest["cases"]) == 8
    assert all(case["labelled_before_rendering"] for case in manifest["cases"])
    assert {case["expected_route"] for case in manifest["cases"]} == {"local", "ai", "reject"}
    for case in manifest["cases"]:
        assert (tmp_path / "corpus" / case["path"]).is_file()
        assert (tmp_path / "corpus" / case["gold_path"]).is_file()
        gold = json.loads((tmp_path / "corpus" / case["gold_path"]).read_text())
        assert gold["id"] == case["id"]
        assert gold["expected_route"] == case["expected_route"]
        if case["expected_route"] == "local":
            assert gold["rows"]
            assert {"date", "description", "amount", "direction", "balance", "reference_number"} <= set(gold["rows"][0])


def test_generator_is_reproducible(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    generate_corpus(first, seed=123, count=10)
    generate_corpus(second, seed=123, count=10)
    assert _manifest_digest(first) == _manifest_digest(second)
    assert (first / "digital-0001.pdf").read_bytes() == (second / "digital-0001.pdf").read_bytes()
    with fitz.open(first / "digital-0001.pdf") as left, fitz.open(second / "digital-0001.pdf") as right:
        assert left.page_count == right.page_count
        assert [page.get_text() for page in left] == [page.get_text() for page in right]


def test_catalog_covers_required_families():
    assert {"ruled_debit_credit", "borderless", "header_only", "wide_margins", "reordered_columns"} <= set(POSITIVE_FAMILIES)
    assert {"amount_drcr", "signed_amount", "overdraft", "watermark", "duplicate_glyphs"} <= set(POSITIVE_FAMILIES)
    assert {"repeated_header_footer", "repeated_identical_transaction", "multiline_narration_reference", "vertical_offset_financial_cells"} <= set(POSITIVE_FAMILIES)
    assert {"split_transaction_pages", "continuation_only_page", "sparse_balance_with_totals", "reverse_order", "same_day_transactions"} <= set(POSITIVE_FAMILIES)
    assert {"monthname_dates", "yearless_period", "multiple_date_columns", "blank_date_ditto", "page_totals_carryforward"} <= set(POSITIVE_FAMILIES)
    assert {"lost_date", "ambiguous_sign", "invalid_money", "unknown_prose_inside_body", "conflicting_metadata", "missing_page", "multiaccount", "foreign_currency", "credit_card"} <= set(NEGATIVE_FAMILIES)
    assert len(FAMILY_HOLDOUT) == 3


def test_rendered_values_and_page_assignments_are_source_evidence(tmp_path):
    output = tmp_path / "corpus"
    manifest = generate_corpus(output, seed=99, count=40)
    for case in manifest["cases"]:
        if case["expected_route"] != "local":
            continue
        gold = json.loads((output / case["gold_path"]).read_text())
        with fitz.open(output / case["path"]) as document:
            assert document.page_count >= 1
            page_count = document.page_count
            text = "\n".join(page.get_text() for page in document)
        for row in gold["rows"]:
            parsed_date = datetime.strptime(row["date"], "%d/%m/%Y")
            date_forms = {row["date"], row["date"].replace("/", " "),
                          parsed_date.strftime("%d %b %Y"), parsed_date.strftime("%d %b")}
            if not any(''.join(form.split()) in ''.join(text.split()) for form in date_forms):
                assert case["family"] == "blank_date_ditto" and '"' in text
            assert row["amount"] in text
            assert row["reference_number"].split("\n")[0] in text
            if row["balance"] is not None:
                assert row["balance"] in text
            assert row["source_points"]
            assert 1 <= row["source_points"][0]["page"] <= page_count
            assert all(0 <= row["source_points"][0][key] <= 1 for key in ("x", "y", "w", "h"))


def test_positive_gold_running_balances_are_exact(tmp_path):
    output = tmp_path / "corpus"
    manifest = generate_corpus(output, seed=31, count=50)
    for case in manifest["cases"]:
        if case["expected_route"] != "local":
            continue
        rows = json.loads((output / case["gold_path"]).read_text())["rows"]
        anchor_index = next((i for i, row in enumerate(rows) if row['balance'] is not None), None)
        if anchor_index is None:
            assert case['family'] in {'no_balances_totals', 'no_balances_equation'}
            continue
        opening = Decimal(rows[anchor_index]['balance']) - sum((Decimal(r['amount']) * (1 if r['direction'] == 'Deposit' else -1) for r in rows[:anchor_index + 1]), Decimal(0))
        previous = opening
        for row in rows:
            signed = Decimal(row["amount"]) if row["direction"] == "Deposit" else -Decimal(row["amount"])
            previous += signed
            if row["balance"] is not None:
                assert Decimal(row["balance"]) == previous


def test_special_layouts_preserve_fragments_and_metadata_boundaries(tmp_path):
    output = tmp_path / "corpus"
    manifest = generate_corpus(output, seed=31, count=40)
    by_family = {item["family"]: item for item in manifest["cases"]}
    split = by_family["split_transaction_pages"]
    with fitz.open(output / split["path"]) as document:
        pages = [page.get_text() for page in document]
    split_gold = json.loads((output / split["gold_path"]).read_text())
    first = split_gold["rows"][0]
    assert first["date"] in pages[0]
    assert first["amount"] not in pages[0]
    assert first["amount"] in pages[1]
    assert [point["page"] for point in first["source_points"]] == [1, 2]

    continuation = by_family["continuation_only_page"]
    with fitz.open(output / continuation["path"]) as document:
        assert document.page_count == 3
        assert "Beneficiary services and invoice settlement" in document[1].get_text()
    continuation_gold = json.loads((output / continuation["gold_path"]).read_text())
    assert [point["page"] for point in continuation_gold["rows"][0]["source_points"]] == [1, 2]

    conflicting = by_family["conflicting_metadata"]
    with fitz.open(output / conflicting["path"]) as document:
        assert document.page_count == 2
        assert "999999999999" in document[1].get_text()
    foreign = by_family["foreign_currency"]
    with fitz.open(output / foreign["path"]) as document:
        assert "Currency: USD" in document[0].get_text()
        assert "Currency: INR" not in document[0].get_text()


def test_optional_boundary_output_is_opt_in(tmp_path):
    output = tmp_path / "default"
    generate_corpus(output, seed=5, count=5)
    assert not (output / "boundaries.json").exists()
