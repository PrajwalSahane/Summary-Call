"""Checks for the independent interpretation holdout generator."""

import hashlib
import json
from decimal import Decimal

import fitz
import pytest

from scripts.generate_interpretation_holdouts import FAMILIES, _columns, generate


def _normalize_words(value):
    return " ".join(value.split())


def test_generator_has_six_valid_and_four_negative_per_new_family(tmp_path):
    manifest = generate(tmp_path / "holdouts")
    assert manifest["count"] == 50
    assert manifest["valid_count"] == 30
    assert manifest["negative_count"] == 20
    assert set(manifest["families"]) == set(FAMILIES)
    for family in FAMILIES:
        cases = [case for case in manifest["records"] if case["family"] == family]
        assert len(cases) == 10
        assert sum(case["valid"] for case in cases) == 6
        assert sum(not case["valid"] for case in cases) == 4


def test_labels_are_frozen_before_pdf_render_and_evidence_is_valid(tmp_path):
    output = tmp_path / "holdouts"
    manifest = generate(output)
    for case in manifest["records"]:
        gold = json.loads((output / case["gold_path"]).read_text())
        assert gold["source_definition_sha256"] == case["source_sha256"]
        assert hashlib.sha256((output / case["gold_path"]).read_bytes()).hexdigest() == case["labels_sha256"]
        with fitz.open(output / case["path"]) as document:
            assert document.page_count == 2
            text = "\n".join(page.get_text() for page in document)
        if case["valid"]:
            assert gold["rows"]
            for index, row in enumerate(gold["rows"]):
                assert {"date", "description", "amount", "direction", "balance", "reference_number", "source_points"} <= set(row)
                assert row["amount"] in text
                assert row["reference_number"] in text
                assert row["source_points"]
                assert all(1 <= point["page"] <= 2 for point in row["source_points"])
                if case["family"] == "folio_continuation" and index == 2:
                    prefix, tail = row["description"].split(" / ", 1)
                    normalized = _normalize_words(text)
                    assert _normalize_words(prefix + " /") in normalized
                    assert _normalize_words(tail) in normalized
                else:
                    assert _normalize_words(row["description"]) in _normalize_words(text)
        else:
            assert gold["rows"] == []
            assert gold["negative_reason"]
            if gold["negative_reason"] == "zero_net_omission":
                assert all(row["reference_number"] not in text for row in gold["source_rows"][:2])
            if gold["negative_reason"] == "summary_count_mismatch":
                assert "entries 6" in text and "entries 7" in text
            if gold["negative_reason"] == "account_change":
                assert "ACCT-9900-5521" in text
            if gold["negative_reason"] == "unsupported_currency":
                assert "Denomination: USD" in text


def test_default_fixture_manifest_is_reproducible(tmp_path):
    output = tmp_path / "first"
    fixture = tmp_path / "manifest.json"
    generate(output, manifest_path=fixture)
    assert json.loads(fixture.read_text()) == json.loads((output / "manifest.json").read_text())


def test_generator_refuses_replacing_nonempty_output(tmp_path):
    output = tmp_path / "holdouts"
    generate(output)
    with pytest.raises(FileExistsError):
        generate(output)


def test_v3_source_points_and_printed_columns_are_independently_auditable(tmp_path):
    output = tmp_path / "holdouts"
    manifest = generate(output)
    for case in manifest["records"]:
        gold = json.loads((output / case["gold_path"]).read_text())
        with fitz.open(output / case["path"]) as document:
            pages = [page.get_text("words") for page in document]
            text = "\n".join(page.get_text() for page in document)
        assert gold["expected_route"] == ("local" if case["valid"] else gold["expected_route"])
        if not case["valid"]:
            reason = case["negative_reason"]
            if reason == "zero_net_omission":
                left, right = gold["source_rows"][:2]
                assert left["amount"] == right["amount"]
                assert left["direction"] != right["direction"]
                assert not left["source_points"] and not right["source_points"]
                assert all(row["reference_number"] not in text for row in (left, right))
            elif reason == "summary_count_mismatch":
                assert gold["source_summary"]["transaction_count"] == 6
                assert gold["summary"]["mismatched_transaction_count"] == 7
                assert "entries 6" in text and "entries 7" in text
                assert gold["source_summary"]["debit_count"] == sum(row["direction"] == "Withdrawal" for row in gold["source_rows"])
                assert gold["source_summary"]["credit_count"] == sum(row["direction"] == "Deposit" for row in gold["source_rows"])
            elif reason == "account_change":
                assert "Account identifier: ACCT-8842-1190" in text
                assert "Account identifier: ACCT-9900-5521" in text
            elif reason == "unsupported_currency":
                assert "Denomination: USD" in text
            continue
        rows = gold["rows"]
        columns = _columns(case["family"])
        positions = {}
        cursor = 34
        for key, _, width in columns:
            positions[key] = cursor
            cursor += width
        edges = {key: positions[key] + width for key, _, width in columns}
        for index, row in enumerate(rows):
            points = row["source_points"]
            assert points
            words = []
            for point in points:
                assert 0 <= point["x"] <= 1 and 0 <= point["y"] <= 1
                page = pages[point["page"] - 1]
                rect = (point["x"] * 790, point["y"] * 440,
                        (point["x"] + point["w"]) * 790, (point["y"] + point["h"]) * 440)
                words.extend(word for word in page if rect[0] - 1 <= word[0] <= rect[2] + 1 and rect[1] - 1 <= word[1] <= rect[3] + 1)
            row_text = " ".join(word[4] for word in words)
            for token in (row["date"], row["reference_number"], row["amount"], row["balance"]):
                assert token in row_text
            if case["family"] == "folio_continuation" and index == 2:
                prefix, tail = row["description"].split(" / ", 1)
                assert _normalize_words(prefix + " /") in _normalize_words(row_text)
                assert _normalize_words(tail) in _normalize_words(row_text)
            else:
                assert _normalize_words(row["description"]) in _normalize_words(row_text)
            if case["family"] in {"ledger_panelized", "activity_register"}:
                expected = "DR" if row["direction"] == "Withdrawal" else "CR"
                assert any(positions["direction"] <= word[0] <= edges["direction"] and word[4] == expected for word in words)
            elif case["family"] in {"remittance_grid", "folio_continuation"}:
                column = "debit" if row["direction"] == "Withdrawal" else "credit"
                assert any(positions[column] <= word[0] <= edges[column] and word[4] == row["amount"] for word in words)
            else:
                signed = ("-" if row["direction"] == "Withdrawal" else "+") + row["amount"]
                assert any(positions["amount"] <= word[0] <= edges["amount"] and word[4] == signed for word in words)
        source_summary = gold["source_summary"]
        opening = Decimal(source_summary["opening_balance"])
        balance = opening
        debits = credits = Decimal("0")
        for row in rows:
            amount = Decimal(row["amount"])
            balance += amount if row["direction"] == "Deposit" else -amount
            debits += amount if row["direction"] == "Withdrawal" else 0
            credits += amount if row["direction"] == "Deposit" else 0
            assert Decimal(row["balance"]) == balance
        assert f"{debits:.2f}" == source_summary["total_debits"]
        assert f"{credits:.2f}" == source_summary["total_credits"]
        assert gold["summary"]["period_start"] in text and gold["summary"]["period_end"] in text
        if case["family"] == "folio_continuation":
            tail = gold["source_rows"][2]["description"].split(" / ", 1)[1]
            continuation = " ".join(
                word[4] for word in pages[1]
                if 128 <= word[0] <= 380 and 79 <= word[1] <= 110
            )
            assert "Continuation:" in continuation
            assert _normalize_words(tail) in _normalize_words(continuation)
