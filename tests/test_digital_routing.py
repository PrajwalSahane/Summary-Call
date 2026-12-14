"""Digital-only routing boundaries; scanned sources stay on the AI path."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import fitz
import pytest
import settings as app_settings

from accounting import bank_extraction as extraction
from accounting import local_ocr, local_statement


def _accepted_candidate(bank_name=None):
    return {
        "accepted": True,
        "transactions": [{
            "date": "01/04/2026",
            "description": "Digital transfer",
            "amount": Decimal("1.00"),
            "direction": "Withdrawal",
            "balance": Decimal("99.00"),
            "page_number": 1,
            "reference_number": "DIGITAL-1",
            "source_rects": [{"page": 1, "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.04}],
        }],
        "meta": {"account_number": "001234", "bank_name": bank_name},
        "summary": {
            "statement_start_date": "01/04/2026",
            "statement_end_date": "01/04/2026",
            "opening_balance": Decimal("100.00"),
            "closing_balance": Decimal("99.00"),
            "total_debits": Decimal("1.00"),
            "total_credits": Decimal("0.00"),
        },
        "page_count": 1,
        "ocr_page_count": 0,
        "pages": [{"page": 1, "method": "text", "rows": 1, "issues": []}],
        "reasons": [],
    }


def _ai_result():
    row = {
        "Date": "01/04/2026",
        "Description": "AI fallback transfer",
        "Reference_Number": None,
        "Type": "Withdrawal",
        "Amount": Decimal("5.00"),
        "Balance": Decimal("95.00"),
        "Suggested_VoucherType": "Payment",
        "pdf_page": 1,
    }
    report = {"status": "PARTIAL", "unresolved_rows": []}
    return {
        "extracted": {
            "Account_Number": "009999",
            "Account_Branch": "AI Bank",
            "Statement_from_date": "01/04/2026",
            "Statement_to_date": "01/04/2026",
            "statement": [row],
            "validation": report,
        },
        "transactions": [row],
        "validation_report": report,
        "ocr_page_count": 1,
        "genai_usage": {"prompt": 1, "output": 1, "thinking": 0},
        "odl_layout": None,
    }


def _library_first(monkeypatch):
    monkeypatch.setattr(
        extraction,
        "get_settings",
        lambda: SimpleNamespace(BANK_EXTRACTION_STRATEGY="library_first", BANK_FULL_AI_ENABLED=True),
    )


def _assert_needs_ocr(result):
    assert result.get("accepted") is False
    assert result.get("needs_ocr") is True or "needs_ocr" in result.get("reasons", [])


def test_document_ai_is_off_without_an_api_key():
    from accounting.document_ai import enabled
    assert app_settings._defaults()["BANK_DOCUMENT_AI_ENABLED"] is True
    assert enabled() is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller_bank", "expected_bank"),
    [("", ""), ("Caller supplied bank", "Caller supplied bank")],
)
async def test_local_acceptance_does_not_require_or_invent_optional_bank_name(
    monkeypatch, caller_bank, expected_bank
):
    local = AsyncMock(return_value=_accepted_candidate(bank_name=None))
    ai = AsyncMock(side_effect=AssertionError("missing optional bank name must not trigger AI"))
    monkeypatch.setattr('accounting.config_extraction.extract', local)
    monkeypatch.setattr('accounting.document_ai.try_extract', ai)
    monkeypatch.setattr(extraction, 'accounting_pool', AsyncMock(return_value=object()))
    monkeypatch.setattr(extraction, "apply_saved_ledger_mappings", AsyncMock())

    result = await extraction.extract_from_saved_pdf(
        "digital.pdf", caller_bank, 7, "missing-bank"
    )

    local.assert_awaited_once()
    ai.assert_not_awaited()
    assert result["extracted"]["Account_Branch"] == expected_bank
    assert result["extracted"]["Account_Number"] == "001234"


@pytest.mark.asyncio
async def test_needs_ocr_partial_result_becomes_blocked_draft_without_full_ai(monkeypatch):
    monkeypatch.setattr(extraction, "apply_saved_ledger_mappings", AsyncMock())
    monkeypatch.setattr(extraction, 'accounting_pool', AsyncMock(return_value=object()))
    partial = _accepted_candidate(bank_name="Local guess")
    partial.update({"accepted": False, "needs_ocr": True, "reasons": ["needs_ocr"]})
    local = AsyncMock(return_value=partial)
    ai = AsyncMock(return_value=_ai_result())
    monkeypatch.setattr('accounting.config_extraction.extract', local)
    monkeypatch.setattr('accounting.document_ai.try_extract', ai)

    result = await extraction.extract_from_saved_pdf(
        "scanned.pdf", "Caller bank", 7, "scan-fallback"
    )

    local.assert_awaited_once()
    ai.assert_not_awaited()
    assert result["transactions"][0]["Description"] == "Digital transfer"
    assert not result["validation_report"]["review"]["permission_to_post"]


@pytest.mark.asyncio
async def test_malformed_accepted_local_candidate_falls_back_without_raising(monkeypatch):
    malformed = _accepted_candidate()
    malformed["meta"] = []
    local = AsyncMock(return_value=malformed)
    ai = AsyncMock(return_value=_ai_result())
    monkeypatch.setattr('accounting.config_extraction.extract', local)
    monkeypatch.setattr('accounting.document_ai.try_extract', ai)
    monkeypatch.setattr(extraction, 'accounting_pool', AsyncMock(return_value=object()))
    monkeypatch.setattr(extraction, "apply_saved_ledger_mappings", AsyncMock())

    result = await extraction.extract_from_saved_pdf("malformed.pdf", "Caller bank", 7, "malformed")

    local.assert_awaited_once()
    ai.assert_awaited_once()
    assert result["transactions"][0]["Description"] == "AI fallback transfer"


def _image_only_pdf(tmp_path, *, pages=1):
    path = tmp_path / "scanned.pdf"
    with fitz.open() as document:
        for index in range(pages):
            page = document.new_page(width=600, height=800)
            if index == 0 and pages > 1:
                page.insert_text((20, 30), "Digital cover page")
            else:
                with fitz.open() as raster:
                    source = raster.new_page(width=600, height=800)
                    source.insert_text((20, 100), "01/04/2026 Scanned debit 100.00 Balance 900.00")
                    page.insert_image(page.rect, pixmap=source.get_pixmap())
        document.save(path)
    return path


def test_image_only_document_returns_needs_ocr_without_calling_local_ocr(tmp_path, monkeypatch):
    path = _image_only_pdf(tmp_path)
    ocr = Mock(side_effect=AssertionError("scan routing must not invoke local OCR"))
    monkeypatch.setattr(local_ocr, "ocr_words", ocr)

    result = local_statement.extract_local_statement(path, allow_ocr=False)

    _assert_needs_ocr(result)
    ocr.assert_not_called()


def test_mixed_document_inspects_digital_pages_but_never_invokes_ocr(tmp_path, monkeypatch):
    path = _image_only_pdf(tmp_path, pages=2)
    parse_tables = Mock(wraps=local_statement._table_layouts)
    ocr = Mock(side_effect=AssertionError("preflight must not invoke local OCR"))
    monkeypatch.setattr(local_statement, "_table_layouts", parse_tables)
    monkeypatch.setattr(local_ocr, "ocr_words", ocr)

    result = local_statement.extract_local_statement(path, allow_ocr=False)

    _assert_needs_ocr(result)
    assert parse_tables.called
    ocr.assert_not_called()


@pytest.fixture(autouse=True)
def mocked_pdf_hash_for_pipeline_boundary(monkeypatch):
    # These boundary tests inject decoded candidates instead of reading real PDFs.
    monkeypatch.setattr(extraction, 'source_digest', lambda path: 'e' * 64)
