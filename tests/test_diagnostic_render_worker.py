import asyncio
import json

import fitz
import pytest

from accounting import extraction_diagnostics as diagnostics


def _config(monkeypatch, root, budget=0.01):
    values = {
        "DOCS_DIR": str(root),
        "EXTRACTION_DIAGNOSTICS_ENABLED": True,
        "EXTRACTION_DIAGNOSTICS_RENDER_BUDGET_SECONDS": budget,
        "EXTRACTION_DIAGNOSTICS_RENDER_TIMEOUT_SECONDS": budget,
        "EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES": 1 << 20,
        "EXTRACTION_DIAGNOSTICS_MAX_ROOT_BYTES": 1 << 22,
    }
    monkeypatch.setattr(diagnostics, "_cfg", lambda name, default: values.get(name, default))


def _source(tmp_path):
    path = tmp_path / "worker.pdf"
    document = fitz.open()
    document.new_page(width=400, height=500)
    document.save(path)
    document.close()
    return path


class _HangingProcess:
    def __init__(self):
        self.returncode = None
        self.killed = False
        self.waited = False
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def communicate(self, _payload):
        self.started.set()
        await self.release.wait()
        return b"", b""

    def kill(self):
        self.killed = True
        self.returncode = -9
        self.release.set()

    async def wait(self):
        self.waited = True
        return self.returncode


def _exhaust_bundle(bundle, budget):
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["render_elapsed_seconds"] = budget
    (bundle / "manifest.json").write_text(json.dumps(manifest))


@pytest.mark.asyncio
async def test_render_worker_hard_timeout_kills_and_reaps(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path, budget=0.01)
    source = _source(tmp_path)
    bundle = diagnostics.create_bundle(source, "worker-timeout", 1)
    process = _HangingProcess()
    async def spawn(*_args, **_kwargs):
        return process
    monkeypatch.setattr(diagnostics.asyncio, "create_subprocess_exec", spawn)

    await diagnostics.run_render("capture_source", bundle, source)

    assert process.killed and process.waited
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["incomplete"] is True
    assert "render_budget" in manifest["incomplete_codes"]


@pytest.mark.asyncio
async def test_render_worker_cancellation_kills_reaps_and_records_status(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path, budget=10)
    source = _source(tmp_path)
    bundle = diagnostics.create_bundle(source, "worker-cancel", 1)
    process = _HangingProcess()
    async def spawn(*_args, **_kwargs):
        return process
    monkeypatch.setattr(diagnostics.asyncio, "create_subprocess_exec", spawn)

    task = asyncio.create_task(diagnostics.run_render("capture_source", bundle, source))
    await asyncio.wait_for(process.started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert process.killed and process.waited
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["incomplete"] is True
    assert "render_cancelled" in manifest["incomplete_codes"]


@pytest.mark.asyncio
async def test_render_worker_spawn_failure_marks_bundle_incomplete(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path, budget=10)
    source = _source(tmp_path)
    bundle = diagnostics.create_bundle(source, "worker-spawn-failure", 1)

    async def spawn(*_args, **_kwargs):
        raise OSError("worker unavailable")
    monkeypatch.setattr(diagnostics.asyncio, "create_subprocess_exec", spawn)
    await diagnostics.run_render("capture_source", bundle, source)

    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["incomplete"] is True
    assert "render_worker_unavailable" in manifest["incomplete_codes"]


@pytest.mark.asyncio
async def test_exhausted_budget_skips_worker_and_renderer_but_retains_attempt(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path, budget=1)
    source = _source(tmp_path)
    bundle = diagnostics.create_bundle(source, "worker-exhausted", 1)
    _exhaust_bundle(bundle, 1)
    spawned = []
    async def spawn(*_args, **_kwargs):
        spawned.append(True)
        raise AssertionError("exhausted render budget must not launch a worker")
    monkeypatch.setattr(diagnostics.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(diagnostics, "capture_source", lambda *_: (_ for _ in ()).throw(
        AssertionError("exhausted render budget must not call capture_source")))

    await diagnostics.run_render("capture_source", bundle, source)
    assert spawned == []

    candidate = {"accepted": False, "reasons": ["local_timeout"], "readable_text": "kept"}
    await diagnostics.run_render("finish_attempt", bundle, "01-existing", candidate, "rejected", 2.5)
    attempt = bundle / "attempts/01-existing"
    assert spawned == []
    assert json.loads((attempt / "candidate.json").read_text())["reasons"] == ["local_timeout"]
    assert "Image capture incomplete" in (attempt / "viewer.html").read_text()
