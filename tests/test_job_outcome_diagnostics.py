import asyncio
import json
import uuid
from unittest.mock import AsyncMock, Mock

import fitz
import pytest

from accounting import extraction_diagnostics as diagnostics
from accounting import processing


def _config(monkeypatch, root):
    values = {
        "DOCS_DIR": str(root),
        "EXTRACTION_DIAGNOSTICS_ENABLED": True,
        "EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES": 1 << 20,
        "EXTRACTION_DIAGNOSTICS_MAX_ROOT_BYTES": 1 << 22,
    }
    monkeypatch.setattr(diagnostics, "_cfg", lambda name, default: values.get(name, default))


def _source(tmp_path, name):
    path = tmp_path / name
    document = fitz.open()
    document.new_page(width=400, height=500)
    document.save(path)
    document.close()
    return path


def test_job_outcome_is_scoped_and_additive(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path)
    first_job, sibling_job = uuid.uuid4(), uuid.uuid4()
    first = diagnostics.create_bundle(_source(tmp_path, "first.pdf"), first_job, 1)
    first_sibling = diagnostics.create_bundle(_source(tmp_path, "first-sibling.pdf"), first_job, 1)
    other = diagnostics.create_bundle(_source(tmp_path, "other.pdf"), sibling_job, 1)
    diagnostics.finish_bundle(first, "local", "complete")
    diagnostics.finish_bundle(first_sibling, "ai", "complete")
    diagnostics.finish_bundle(other, "local", "complete")

    diagnostics.record_job_outcome(first_job, "failed", "provider_rate_limited")
    for bundle in (first, first_sibling):
        manifest = json.loads((bundle / "manifest.json").read_text())
        assert manifest["status"] == "complete"
        assert manifest["route"] in {"local", "ai"}
        assert manifest["job_status"] == "failed"
        assert manifest["job_error_code"] == "provider_rate_limited"
    assert "job_status" not in json.loads((other / "manifest.json").read_text())

    diagnostics.record_job_outcome(first_job, "complete")
    manifest = json.loads((first / "manifest.json").read_text())
    assert manifest["status"] == "complete" and manifest["job_status"] == "complete"
    assert "job_error_code" not in manifest


@pytest.mark.asyncio
async def test_processing_records_success_without_allowing_diagnostic_failure(monkeypatch):
    job = {"id": str(uuid.uuid4()), "kind": "bank"}
    monkeypatch.setattr(processing.ent, "finish", AsyncMock(return_value={"status": "complete"}))
    monkeypatch.setattr(processing.asyncio, "to_thread", AsyncMock(side_effect=OSError("private")))
    result = await processing.run(None, job, AsyncMock(return_value=[]))
    assert result["status"] == "complete"


@pytest.mark.asyncio
async def test_processing_records_failed_and_cancelled_outcomes(monkeypatch):
    job = {"id": str(uuid.uuid4()), "kind": "bank"}
    async def fail(*_args, **_kwargs):
        return None
    monkeypatch.setattr(processing.ent, "fail", fail)
    record = AsyncMock()
    monkeypatch.setattr(processing, "_record_job_outcome", record)
    failure = RuntimeError("private source data")
    with pytest.raises(RuntimeError):
        await processing.run(None, job, AsyncMock(side_effect=failure))
    assert record.await_args.args[:2] == (job["id"], "failed")
    assert record.await_args.args[2] == "processing_failed"

    record.reset_mock()
    with pytest.raises(asyncio.CancelledError):
        await processing.run(None, job, AsyncMock(side_effect=asyncio.CancelledError()))
    assert record.await_args.args[:2] == (job["id"], "cancelled")
    assert record.await_args.args[2] == "processing_interrupted"


@pytest.mark.asyncio
async def test_post_persist_cancellation_keeps_durable_complete_status(monkeypatch):
    job = {"id": str(uuid.uuid4()), "kind": "bank"}
    monkeypatch.setattr(processing.ent, "finish", AsyncMock(return_value={"status": "complete"}))
    async def fail(*_args, **_kwargs):
        return None
    monkeypatch.setattr(processing.ent, "fail", fail)
    record = AsyncMock(side_effect=[asyncio.CancelledError(), None])
    monkeypatch.setattr(processing, "_record_job_outcome", record)
    cleanup = Mock()
    monkeypatch.setattr(processing, 'cleanup_bank_sources', cleanup)

    with pytest.raises(asyncio.CancelledError):
        await processing.run(None, job, AsyncMock(return_value=[]))

    assert record.await_args_list[0].args[:2] == (job["id"], "complete")
    assert record.await_args_list[1].args[:2] == (job["id"], "complete")
    cleanup.assert_not_called()
