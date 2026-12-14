"""Integration boundaries for the optional local bank-statement extractor."""

import asyncio
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from accounting import bank_extraction as extraction


def _settings(monkeypatch, strategy):
    monkeypatch.setattr(
        extraction,
        "get_settings",
        lambda: SimpleNamespace(BANK_EXTRACTION_STRATEGY=strategy, BANK_FULL_AI_ENABLED=True),
    )


def _local_candidate(*, accepted=True, reasons=None):
    return {
        "accepted": accepted,
        "transactions": [
            {
                "date": "03/04/2026",
                "description": "Synthetic transfer",
                "amount": Decimal("12.34"),
                "direction": "Withdrawal",
                "balance": Decimal("987.66"),
                "page_number": 3,
                "reference_number": "UTR-42",
                "source_rects": [
                    {"page": 2, "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.04},
                    {"page": 3, "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.04},
                ],
            }
        ],
        "meta": {"account_number": "001234", "bank_name": "Synthetic Bank"},
        "summary": {
            "statement_start_date": "01/04/2026",
            "statement_end_date": "30/04/2026",
            "opening_balance": Decimal("1000.00"),
            "closing_balance": Decimal("987.66"),
            "total_debits": Decimal("12.34"),
            "total_credits": Decimal("0.00"),
        },
        "page_count": 3,
        "ocr_page_count": 3,
        "pages": [
            {"page": 1, "method": "text", "rows": 0, "issues": []},
            {"page": 2, "method": "text", "rows": 0, "issues": []},
            {"page": 3, "method": "text", "rows": 1, "issues": []},
        ],
        "reasons": reasons or [],
    }


def _legacy_ai_result():
    tx = {
        "Date": "03/04/2026",
        "Description": "AI fallback transfer",
        "Reference_Number": None,
        "Type": "Withdrawal",
        "Amount": Decimal("5.00"),
        "Balance": Decimal("995.00"),
        "Suggested_VoucherType": "Payment",
        "pdf_page": 1,
    }
    report = {"status": "PARTIAL", "unresolved_rows": []}
    return {
        "extracted": {
            "Account_Number": "009999",
            "Account_Branch": "AI Bank",
            "Statement_from_date": "01/04/2026",
            "Statement_to_date": "30/04/2026",
            "statement": [tx],
            "validation": report,
        },
        "transactions": [tx],
        "validation_report": report,
        "ocr_page_count": 1,
        "genai_usage": {"prompt": 4, "output": 5, "thinking": 0},
        "odl_layout": None,
    }


def _stub_job_progress(monkeypatch):
    monkeypatch.setattr(extraction, "accounting_pool", AsyncMock(return_value=object()))
    progress = AsyncMock()
    monkeypatch.setattr(extraction.entitlements, "job_progress", progress)
    return progress


class _LocalWorker:
    def __init__(self, stdout=b"{}", *, returncode=0, communicate=None):
        self.stdout = stdout
        self.returncode = returncode
        self._communicate = communicate
        self.killed = False
        self.waited = False

    async def communicate(self):
        if self._communicate is not None:
            return await self._communicate()
        return self.stdout, b""

    def kill(self):
        self.killed = True
        if self.returncode is None:
            self.returncode = -9

    async def wait(self):
        self.waited = True
        return self.returncode


def _local_worker_settings(monkeypatch, timeout=0.05):
    monkeypatch.setattr(
        extraction,
        "get_settings",
        lambda: SimpleNamespace(
            BANK_LOCAL_OCR_ENABLED=False,
            BANK_LOCAL_SLM_ENABLED=False,
            BANK_LAYOUT_GUIDANCE_ENABLED=False,
            BANK_LOCAL_TIMEOUT_SECONDS=timeout,
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('strategy', ['existing', 'local_slm'])
async def test_accepted_local_candidate_skips_ai_and_preserves_source_fields(monkeypatch, strategy):
    _settings(monkeypatch, "library_first")
    progress = _stub_job_progress(monkeypatch)
    candidate = _local_candidate()
    candidate['selected_strategy'] = strategy
    candidate['slm_usage'] = {'input_tokens': 42, 'output_tokens': 12}
    local = AsyncMock(return_value=candidate)
    ai = AsyncMock(side_effect=AssertionError("accepted local result must not call AI"))
    mappings = AsyncMock()
    monkeypatch.setattr(extraction, "_try_local_statement", local)
    monkeypatch.setattr(extraction, "_extract_from_ai", ai)
    monkeypatch.setattr(extraction, "apply_saved_ledger_mappings", mappings)
    monkeypatch.setattr(
        extraction.openrouter,
        "validate_configuration",
        Mock(side_effect=AssertionError("accepted local result must not require provider configuration")),
    )

    result = await extraction.extract_from_saved_pdf("statement.pdf", "", 7, "local-test", job_id="job-1")

    local.assert_awaited_once_with("statement.pdf")
    ai.assert_not_awaited()
    mappings.assert_awaited_once()
    assert mappings.await_args.args[1] == 7
    row = result["transactions"][0]
    assert row["Amount"] == Decimal("12.34")
    assert row["Balance"] == Decimal("987.66")
    assert row["pdf_page"] == 3
    assert row["Reference_Number"] == "UTR-42"
    assert row["source_rects"] == [
        {"page": 2, "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.04},
        {"page": 3, "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.04},
    ]
    assert row["Math_Mismatch_Flag"] == 0
    assert result["validation_report"]["status"] == "PASSED OK"
    assert result["extracted"]["Account_Number"] == "001234"
    assert progress.await_count == 2
    assert '_extraction_route' not in result and 'slm_usage' not in result
    assert result['genai_usage'] == {'prompt': 0, 'output': 0, 'thinking': 0}


@pytest.mark.asyncio
async def test_accepted_local_candidate_with_strict_mismatch_falls_back_without_correction(monkeypatch):
    _settings(monkeypatch, "library_first")
    candidate = _local_candidate()
    candidate["summary"]["closing_balance"] = Decimal("980.00")
    local = AsyncMock(return_value=candidate)
    ai = AsyncMock(return_value=_legacy_ai_result())
    monkeypatch.setattr(extraction, "apply_saved_ledger_mappings", AsyncMock())
    monkeypatch.setattr(extraction, "_try_local_statement", local)
    monkeypatch.setattr(extraction, "_extract_from_ai", ai)

    result = await extraction.extract_from_saved_pdf("statement.pdf", "Bank", 7, "mismatch")

    local.assert_awaited_once_with("statement.pdf")
    ai.assert_awaited_once()
    assert result["transactions"][0]["Description"] == "AI fallback transfer"
    assert all(row["Amount"] != Decimal("12.34") for row in result["transactions"])


@pytest.mark.asyncio
async def test_rejected_local_candidate_falls_back_to_ai_as_one_whole_document(monkeypatch):
    _settings(monkeypatch, "library_first")
    _stub_job_progress(monkeypatch)
    partial = _local_candidate(accepted=False, reasons=["incomplete table"])
    local = AsyncMock(return_value=partial)
    ai = AsyncMock(return_value=_legacy_ai_result())
    monkeypatch.setattr(extraction, "_try_local_statement", local)
    monkeypatch.setattr(extraction, "_extract_from_ai", ai)

    result = await extraction.extract_from_saved_pdf(
        "statement.pdf", "Requested Bank", 7, "fallback-test", job_id="job-2"
    )

    local.assert_awaited_once_with("statement.pdf")
    ai.assert_awaited_once()
    assert ai.await_args.args[:4] == ("statement.pdf", "Requested Bank", 7, "fallback-test")
    assert ai.await_args.kwargs == {"job_id": "job-2"}
    assert result["transactions"][0]["Description"] == "AI fallback transfer"
    assert all(row["Description"] != "Synthetic transfer" for row in result["transactions"])


@pytest.mark.asyncio
async def test_ai_only_bypasses_local_extractor(monkeypatch):
    _settings(monkeypatch, "ai_only")
    local = AsyncMock(side_effect=AssertionError("ai_only must bypass local extraction"))
    ai = AsyncMock(return_value=_legacy_ai_result())
    monkeypatch.setattr(extraction, "_try_local_statement", local)
    monkeypatch.setattr(extraction, "_extract_from_ai", ai)

    result = await extraction.extract_from_saved_pdf("statement.pdf", "Bank", 7, "ai-only")

    local.assert_not_awaited()
    ai.assert_awaited_once()
    assert result["transactions"][0]["Description"] == "AI fallback transfer"


@pytest.mark.asyncio
async def test_local_timeout_rejection_uses_single_ai_fallback(monkeypatch):
    _settings(monkeypatch, "library_first")
    local = AsyncMock(return_value=_local_candidate(accepted=False, reasons=["local extraction timeout"]))
    ai = AsyncMock(return_value=_legacy_ai_result())
    monkeypatch.setattr(extraction, "_try_local_statement", local)
    monkeypatch.setattr(extraction, "_extract_from_ai", ai)

    result = await extraction.extract_from_saved_pdf("statement.pdf", "Bank", 7, "timeout")

    local.assert_awaited_once_with("statement.pdf")
    ai.assert_awaited_once()
    assert result["transactions"][0]["Description"] == "AI fallback transfer"


@pytest.mark.asyncio
async def test_try_local_statement_timeout_kills_and_reaps_worker(monkeypatch):
    _local_worker_settings(monkeypatch)
    worker = _LocalWorker(returncode=None, communicate=lambda: asyncio.Event().wait())
    launch = AsyncMock(return_value=worker)
    monkeypatch.setattr(extraction.asyncio, "create_subprocess_exec", launch)

    result = await extraction._try_local_statement("statement.pdf")

    assert result["accepted"] is False
    assert result["reasons"] == ["local_timeout"]
    assert len(result["attempts"]) == 4
    assert worker.killed is True
    assert worker.waited is True
    assert "--no-ocr" in launch.await_args.args
    launch.assert_awaited_once()


@pytest.mark.asyncio
async def test_try_local_statement_cancellation_kills_and_reaps_worker(monkeypatch):
    _local_worker_settings(monkeypatch, timeout=30)
    started = asyncio.Event()

    async def communicate():
        started.set()
        await asyncio.Event().wait()

    worker = _LocalWorker(returncode=None, communicate=communicate)
    monkeypatch.setattr(
        extraction.asyncio,
        "create_subprocess_exec",
        AsyncMock(return_value=worker),
    )
    task = asyncio.create_task(extraction._try_local_statement("statement.pdf"))
    await asyncio.wait_for(started.wait(), timeout=1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert worker.killed is True
    assert worker.waited is True


@pytest.mark.asyncio
@pytest.mark.parametrize("stdout", [b"not-json", b"[]", b'{"summary": null}', b'{"accepted": false, "reasons": null}', b'{"accepted": "false", "reasons": []}'])
async def test_try_local_statement_invalid_output_fails_closed(monkeypatch, stdout):
    _local_worker_settings(monkeypatch)
    worker = _LocalWorker(stdout=stdout)
    monkeypatch.setattr(
        extraction.asyncio,
        "create_subprocess_exec",
        AsyncMock(return_value=worker),
    )

    result = await extraction._try_local_statement("statement.pdf")

    assert result["accepted"] is False
    assert result["reasons"] == ["invalid_local_result"]
    assert len(result["attempts"]) == 4
    assert worker.killed is False
    assert worker.waited is True


@pytest.mark.asyncio
async def test_try_local_statement_nonzero_exit_fails_closed(monkeypatch):
    _local_worker_settings(monkeypatch)
    worker = _LocalWorker(stdout=b"{}", returncode=17)
    monkeypatch.setattr(
        extraction.asyncio,
        "create_subprocess_exec",
        AsyncMock(return_value=worker),
    )

    result = await extraction._try_local_statement("statement.pdf")

    assert result["accepted"] is False
    assert result["reasons"] == ["local_worker_failed"]
    assert len(result["attempts"]) == 4
    assert worker.killed is False
    assert worker.waited is True


@pytest.mark.asyncio
async def test_diagnostic_errors_do_not_fail_valid_import_or_expose_text(monkeypatch, tmp_path, caplog):
    _settings(monkeypatch, 'library_first')
    local = AsyncMock(return_value=_local_candidate())
    monkeypatch.setattr(extraction, '_try_local_statement', local)
    monkeypatch.setattr(extraction, '_extract_from_ai', AsyncMock(side_effect=AssertionError('No AI')))
    monkeypatch.setattr(extraction, 'apply_saved_ledger_mappings', AsyncMock())
    monkeypatch.setattr(extraction.extraction_diagnostics, 'create_bundle', lambda *args: tmp_path)
    def failed(*args):
        raise OSError('private account and narration must never appear in logs')
    for name in ('capture_source', 'record_recovery', 'finish_bundle'):
        monkeypatch.setattr(extraction.extraction_diagnostics, name, failed)
    result = await extraction.extract_from_saved_pdf('fixture.pdf', '', 7, 'test')
    assert result['validation_report']['extraction']['method'] == 'local'
    assert 'private account' not in caplog.text
    assert str(tmp_path) not in json.dumps(result, default=str)


@pytest.mark.asyncio
async def test_cancelled_upload_finalizes_private_diagnostics(monkeypatch, tmp_path):
    from unittest.mock import Mock
    _settings(monkeypatch, 'library_first')
    monkeypatch.setattr(extraction.extraction_diagnostics, 'create_bundle', lambda *args: tmp_path)
    monkeypatch.setattr(extraction.extraction_diagnostics, 'capture_source', Mock())
    finish = Mock()
    monkeypatch.setattr(extraction.extraction_diagnostics, 'finish_bundle', finish)
    monkeypatch.setattr(extraction, '_try_local_statement', AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await extraction.extract_from_saved_pdf('fixture.pdf', '', 7, 'test')
    finish.assert_called_once_with(tmp_path, 'undetermined', 'cancelled', 'processing_cancelled')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_field",
    ["meta", "source_rects", "amount", "direction", "date", "description", "page_issues", "row_count", "rect_bounds"],
)
async def test_try_local_statement_rejects_invalid_accepted_candidate(monkeypatch, invalid_field):
    _local_worker_settings(monkeypatch)
    candidate = _local_candidate()
    if invalid_field == "meta":
        candidate["meta"] = []
    elif invalid_field == "source_rects":
        candidate["transactions"][0]["source_rects"] = []
    elif invalid_field == "amount":
        candidate["transactions"][0]["amount"] = Decimal("12.345")
    elif invalid_field == "direction":
        candidate["transactions"][0]["direction"] = "Unknown"
    elif invalid_field == "date":
        candidate["transactions"][0]["date"] = "not a date"
    elif invalid_field == "description":
        candidate["transactions"][0]["description"] = ""
    elif invalid_field == "page_issues":
        candidate["pages"][2]["issues"] = ["unrecognized_page"]
    elif invalid_field == "row_count":
        candidate["pages"][2]["rows"] = 0
    else:
        candidate["transactions"][0]["source_rects"][0]["x"] = 0.8
    worker = _LocalWorker(stdout=json.dumps(candidate, default=str).encode())
    monkeypatch.setattr(
        extraction.asyncio,
        "create_subprocess_exec",
        AsyncMock(return_value=worker),
    )

    result = await extraction._try_local_statement("statement.pdf")

    assert result["accepted"] is False
    assert result["reasons"] == ["invalid_local_result"]
    assert len(result["attempts"]) == 4


@pytest.mark.asyncio
async def test_nullable_local_balances_require_independent_money_check(monkeypatch):
    _settings(monkeypatch, 'library_first')
    candidate = _local_candidate()
    candidate['transactions'][0]['balance'] = None
    monkeypatch.setattr(extraction, '_try_local_statement', AsyncMock(return_value=candidate))
    monkeypatch.setattr(extraction, '_extract_from_ai', AsyncMock(side_effect=AssertionError('No provider call')))
    monkeypatch.setattr(extraction, 'apply_saved_ledger_mappings', AsyncMock())
    result = await extraction.extract_from_saved_pdf('fixture.pdf', '', 1, 'test')
    assert result['transactions'][0]['Balance'] is None
    assert result['genai_usage'] == {'prompt': 0, 'output': 0, 'thinking': 0}
    candidate['summary'] = {}
    assert not extraction._valid_local_candidate(candidate)


@pytest.mark.asyncio
async def test_unsupported_local_document_is_not_sent_to_provider(monkeypatch):
    from accounting.imports import ImportProblem
    _settings(monkeypatch, 'library_first')
    candidate = {'accepted': False, 'unsupported': True, 'reasons': ['unsupported_multiple_accounts']}
    monkeypatch.setattr(extraction, '_try_local_statement', AsyncMock(return_value=candidate))
    ai = AsyncMock(side_effect=AssertionError('Unsupported documents must not reach a provider'))
    monkeypatch.setattr(extraction, '_extract_from_ai', ai)
    with pytest.raises(ImportProblem, match='one INR'):
        await extraction.extract_from_saved_pdf('fixture.pdf', '', 1, 'test')
    ai.assert_not_awaited()


@pytest.mark.parametrize('description,marker,valid', [
    ('', ['description'], True), ('', [], False), (None, ['description'], False),
    (' ', ['description'], False), ('Present text', ['description'], False),
    ('\ufffd', [], False), ('', ['amount'], False),
])
def test_blank_narration_requires_explicit_source_evidence(description, marker, valid):
    candidate = _local_candidate()
    candidate['transactions'][0].update(description=description, source_blank_fields=marker)
    assert extraction._valid_local_candidate(candidate) is valid


def test_empty_ocr_output_is_not_evidence_of_a_blank_source_cell():
    candidate = _local_candidate()
    candidate['transactions'][0].update(description='', source_blank_fields=['description'])
    candidate['pages'][2]['method'] = 'ocr'
    assert not extraction._valid_local_candidate(candidate)


@pytest.fixture(autouse=True)
def mocked_pdf_hash_for_pipeline_boundary(monkeypatch):
    # These boundary tests inject decoded candidates instead of reading real PDFs.
    monkeypatch.setattr(extraction, 'source_digest', lambda path: 'e' * 64)
