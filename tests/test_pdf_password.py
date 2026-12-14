"""Protected uploads unlock locally; no model, production DB or Tally calls."""
from unittest.mock import AsyncMock
import hashlib

import fitz
import pytest
from fastapi import HTTPException

from accounting import processing
from accounting.local_statement import extract_local_statement
from test_auth_api import auth_api as auth_api
from test_local_statement import statement_pdf

PASSWORD = ' bank-password '


def protected_pdf(tmp_path):
    path = statement_pdf(tmp_path)
    with fitz.open(path) as source:
        return source.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256,
                              user_pw=PASSWORD, owner_pw='synthetic-owner')


@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['upload', 'upload-async'])
async def test_password_retry_unlocks_before_extraction_and_keeps_original(auth_api, tmp_path, monkeypatch, route, caplog):
    client, main, _ = auth_api
    raw = protected_pdf(tmp_path)
    monkeypatch.setattr(main, 'DOCS_DIR', str(tmp_path))
    monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'firm_id': 7, 'user_id': 11}))
    monkeypatch.setattr(main, '_require_company_owned', AsyncMock())
    monkeypatch.setenv('DOCS_DIR',str(tmp_path))
    from accounting import bank_extraction,durable_jobs
    pool=await main.accounting_pool()
    admit = AsyncMock(wraps=main.entitlements.admit)
    monkeypatch.setattr(main.entitlements, 'admit', admit)

    async def extractor(path, bank, company, stored, **kwargs):
        with fitz.open(path) as unlocked, fitz.open(stream=raw, filetype='pdf') as original:
            assert not unlocked.needs_pass
            assert original.authenticate(PASSWORD)
            assert unlocked[0].get_text('words') == original[0].get_text('words')
            assert unlocked[0].get_pixmap().samples == original[0].get_pixmap().samples
        result = extract_local_statement(path)
        assert result['accepted'], result['reasons']
        return dict(extracted={}, transactions=result['transactions'], validation_report={})

    monkeypatch.setattr(bank_extraction, 'extract_from_saved_pdf', extractor)
    url = f'/api/statements/{route}?company_id=10'
    headers = {'Idempotency-Key': 'same-protected-upload'}
    for password, code in [('', 'pdf_password_required'), ('wrong-password', 'pdf_password_incorrect')]:
        response = await client.post(url, files={'files': ('bank.pdf', raw)}, data={'pdf_password': password}, headers=headers)
        assert response.status_code == 422
        assert response.json()['detail']['code'] == code
        assert 'wrong-password' not in response.text
        admit.assert_not_called()
        assert not list(tmp_path.glob('billing-*'))
    response = await client.post(url, files={'files': ('bank.pdf', raw)}, data={'pdf_password': PASSWORD}, headers=headers)
    assert response.status_code == 202, response.text
    admit.assert_awaited_once()
    assert admit.await_args.args[5] == processing.source_fingerprint([('bank.pdf', raw)], [10, ''])
    assert admit.await_args.args[-2:] == (1, len(raw))
    assert response.json()['status']=='queued'
    await durable_jobs.worker_once(pool)
    async with pool.acquire() as conn:
        job=await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1',response.json()['job_id'])
        assert job['state']=='complete'
        manifest=main.entitlements.json_value(job['input_manifest'])
        source=manifest['files'][0]
        assert (tmp_path/source['original_path']).read_bytes()==raw
        saved=await conn.fetchrow('SELECT * FROM statements WHERE processing_job_id=$1',job['id'])
        assert saved['original_source_sha256']==hashlib.sha256(raw).hexdigest()
        assert await conn.fetchval('SELECT count(*) FROM transactions WHERE statement_id=$1',saved['id'])==1
        assert PASSWORD not in str(job)+response.text+caplog.text


def test_unprotected_files_and_encrypted_page_limits(tmp_path):
    path = statement_pdf(tmp_path)
    raw = path.read_bytes()
    assert processing.source_pages(raw, 'bank.pdf', 'unneeded') == 1
    assert processing._unlock_pdf(raw, 'unneeded') is raw
    with fitz.open() as doc:
        for _ in range(501):
            doc.new_page()
        oversized = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=PASSWORD)
    with pytest.raises(HTTPException) as error:
        processing.source_pages(oversized, 'large.pdf', PASSWORD)
    assert error.value.status_code == 413


@pytest.mark.asyncio
async def test_failed_extraction_removes_both_protected_and_unlocked_files(tmp_path):
    raw = protected_pdf(tmp_path)
    extractor = AsyncMock(side_effect=ValueError('synthetic extraction failure'))
    with pytest.raises(ValueError, match='synthetic extraction failure'):
        await processing.extract_bank([('bank.pdf', raw)], 10, '', str(tmp_path), extractor,
                                      None, None, 'synthetic-job', pdf_password=PASSWORD)
    assert not list(tmp_path.glob('billing-*'))
