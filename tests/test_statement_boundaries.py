"""Boundary corpus artifacts keep page and record limits observable."""

import json

import fitz

from scripts.generate_statement_cases import _generate_boundaries


def test_boundary_artifacts_have_exact_limits_and_gold(tmp_path):
    _generate_boundaries(tmp_path, seed=20260401)
    manifest = json.loads((tmp_path / "boundaries.json").read_text())
    by_id = {item["id"]: item for item in manifest}
    assert {item["expected_route"] for item in manifest} == {"local", "ai"}
    for case_id, pages, records in (("boundary-500-pages", 500, 500),
                                    ("boundary-10000-records", 500, 10000)):
        item = by_id[case_id]
        assert item["pages"] == pages and item["records"] == records
        with fitz.open(tmp_path / item["path"]) as document:
            assert document.page_count == pages
            first_text = document[0].get_text()
            last_text = document[-1].get_text()
        assert "Account Number: 123456789012" in first_text
        assert "Currency: INR" in first_text
        assert "Date" in first_text and "Reference" in first_text
        assert f"page {pages} of {pages}" in last_text
        gold = json.loads((tmp_path / item["gold_path"]).read_text())
        assert gold["valid"] is True and len(gold["rows"]) == records
        balances = [row["balance"] for row in gold["rows"]]
        assert balances[0] == "1000000.00"
        assert balances[-1] == f"{1000000 - 100 * (records - 1):.2f}"
        references = [row["reference_number"] for row in gold["rows"]]
        assert len(set(references)) == records
        assert all(row["date"] and row["amount"] == "100.00" and row["direction"] == "Withdrawal" for row in gold["rows"])


def test_boundary_mixed_pdf_is_ai_route_with_image_only_page(tmp_path):
    _generate_boundaries(tmp_path, seed=20260401)
    item = next(item for item in json.loads((tmp_path / "boundaries.json").read_text()) if item["id"] == "boundary-mixed")
    assert item["expected_route"] == "ai"
    with fitz.open(tmp_path / item["path"]) as document:
        assert document.page_count == 3
        assert document[0].get_text() and document[1].get_text()
        assert document[2].get_text() == ""
    gold = json.loads((tmp_path / item["gold_path"]).read_text())
    assert gold["expected_route"] == "ai" and gold["valid"] is True
