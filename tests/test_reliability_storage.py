from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fitz
import pytest

from accounting import storage, processing, extraction_diagnostics as diagnostics
from test_auth_api import auth_api as auth_api


def test_source_headroom_and_concurrent_writes_preserve_siblings(tmp_path, monkeypatch):
    import shutil
    monkeypatch.setenv('DOCUMENT_STORAGE_HEADROOM_BYTES', '100')
    sibling = tmp_path / 'existing.pdf'
    sibling.write_bytes(b'existing')
    monkeypatch.setattr(shutil, 'disk_usage', lambda _: SimpleNamespace(free=210-sum(p.stat().st_size for p in tmp_path.glob('new*'))))
    def write(index):
        try:
            storage.write_source(tmp_path / f'new{index}.pdf', b'x' * 70)
            return True
        except storage.StorageUnavailable:
            return False
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sum(executor.map(write, range(2))) == 1
    assert sibling.read_bytes() == b'existing'


def test_diagnostics_stop_with_headroom_reason_and_keep_manifest(tmp_path, monkeypatch):
    import shutil
    monkeypatch.setenv('DOCS_DIR', str(tmp_path))
    monkeypatch.setenv('DOCUMENT_STORAGE_HEADROOM_BYTES', '1073741824')
    source = tmp_path / 'source.pdf'
    with fitz.open() as pdf:
        pdf.new_page().insert_text((40, 40), 'Synthetic source')
        pdf.save(source)
    bundle = diagnostics.create_bundle(source, job_id='synthetic-job', company_id=1)
    assert bundle is not None
    monkeypatch.setattr(shutil, 'disk_usage', lambda _: SimpleNamespace(free=10000000))
    diagnostics.capture_source(bundle, source)
    manifest = json.loads((bundle / 'manifest.json').read_text())
    assert manifest['incomplete'] and 'disk_headroom' in manifest['incomplete_codes']
    assert not list((bundle / 'source').glob('*.png'))
    assert source.exists()


@pytest.mark.asyncio
async def test_failed_source_write_does_not_remove_sibling_upload(tmp_path, monkeypatch):
    source = tmp_path / 'billing-another-upload.pdf'
    source.write_bytes(b'keep')
    def fail(path, raw):
        Path(path).write_bytes(raw[:2])
        raise OSError('disk full')
    monkeypatch.setattr(processing, 'write_source', fail)
    with pytest.raises(OSError):
        await processing.extract_bank([('new.pdf', b'new bytes')], 1, '', str(tmp_path), AsyncMock(), AsyncMock(), AsyncMock(), 'new-job')
    assert source.read_bytes() == b'keep'
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.asyncio
async def test_admission_rejects_storage_failure_before_starting_job(auth_api, monkeypatch):
    client, main, _ = auth_api
    monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'firm_id': 1, 'user_id': 1}))
    monkeypatch.setattr(main, '_require_company_owned', AsyncMock())
    admit = AsyncMock()
    monkeypatch.setattr(main.entitlements, 'admit', admit)
    def fail(*args):
        raise storage.StorageUnavailable('Document storage is temporarily unavailable. Please try again later.')
    monkeypatch.setattr(storage, 'ensure_capacity', fail)
    response = await client.post('/api/statements/upload-async?company_id=1', files={'files': ('test.csv', b'date,amount\n2026-04-01,10')}, headers={'Idempotency-Key': 'new-upload'})
    assert response.status_code == 503 and response.json()['detail']['code'] == 'storage_unavailable'
    admit.assert_not_called()


@pytest.mark.asyncio
async def test_source_admission_refuses_near_full_disk(tmp_path, monkeypatch):
    import shutil
    monkeypatch.setenv('DOCUMENT_STORAGE_HEADROOM_BYTES', '100')
    monkeypatch.setattr(shutil, 'disk_usage', lambda _: SimpleNamespace(free=50))
    parser = lambda *_: {'transactions': [], 'extracted': {}, 'validation_report': {}}
    with pytest.raises(OSError):
        await processing.extract_bank([('new.csv', b'synthetic')], 1, '', str(tmp_path), AsyncMock(), parser, AsyncMock(), 'synthetic-job')
    assert not list(tmp_path.glob('*.csv'))


def test_diagnostic_cap_defaults_to_two_gib():
    from settings import get_settings
    assert get_settings().EXTRACTION_DIAGNOSTICS_MAX_ROOT_BYTES == 2 << 30
