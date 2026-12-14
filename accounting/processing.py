"""Private batch processing shared by synchronous imports, jobs and held releases."""
import asyncio
import hashlib
import logging
import os
from settings import get_settings
import threading
from contextvars import ContextVar
from pathlib import Path

import fitz
from fastapi import HTTPException

from accounting import entitlements as ent
from accounting import extraction_diagnostics
from accounting.imports import MAX_FILE_BYTES, MAX_RECORDS
from accounting.storage import write_source
from accounting.processing_errors import describe_failure, log_failure

MAX_REQUEST_BYTES = 100 * 1024 * 1024
SUPPORTED_SUFFIXES = frozenset(('.pdf', '.xlsx', '.xls', '.csv'))

cancellation = ContextVar("processing_cancellation", default=None)


async def _record_job_outcome(job_id, status, reason=None):
    try:
        await asyncio.to_thread(extraction_diagnostics.record_job_outcome, job_id, status, reason)
    except Exception:
        logging.getLogger(__name__).warning('processing_diagnostics_outcome_failed')


def _authenticate_pdf(pdf, password):
    if len(password) > 1024:
        raise HTTPException(422, 'PDF password is too long')
    if pdf.needs_pass and not pdf.authenticate(password):
        code = 'pdf_password_incorrect' if password else 'pdf_password_required'
        message = 'Incorrect PDF password. Enter the correct password and retry.' if password else 'Enter the PDF password and retry.'
        raise HTTPException(422, detail={'code': code, 'message': message, 'action': 'enter_password'})


def _unlock_pdf(raw, password):
    with fitz.open(stream=raw, filetype='pdf') as pdf:
        if not pdf.needs_pass:
            return raw
        _authenticate_pdf(pdf, password)
        unlocked = pdf.tobytes(encryption=fitz.PDF_ENCRYPT_NONE, deflate=True, no_new_id=True)
    if len(unlocked) > MAX_FILE_BYTES:
        raise HTTPException(413, 'File exceeds 25 MiB')
    return unlocked


def source_pages(raw, filename, pdf_password=''):
    if len(raw) > MAX_FILE_BYTES:
        raise HTTPException(413, 'File exceeds 25 MiB')
    if not raw:
        raise HTTPException(422, 'File is empty')
    extension = Path(filename).suffix.lower()
    if extension == '.pdf':
        try:
            with fitz.open(stream=raw, filetype='pdf') as pdf:
                _authenticate_pdf(pdf, pdf_password)
                pages = len(pdf)
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(422, 'Invalid PDF') from exc
        if pages < 1 or pages > 500:
            raise HTTPException(413, 'Limit each PDF to 500 pages')
        return pages
    return 1 if extension in ('.png', '.jpg', '.jpeg') else 0


async def read_files(files, pdf_password=''):
    if not 1 <= len(files) <= 10:
        raise HTTPException(413, 'Upload between one and ten files')
    result, size, pages = [], 0, 0
    for file in files:
        raw = await file.read(MAX_FILE_BYTES+1)
        filename = Path((file.filename or 'upload').replace('\\', '/')).name
        if Path(filename).suffix.lower() not in SUPPORTED_SUFFIXES:
            raise HTTPException(422, 'Upload a PDF, XLSX, XLS or CSV bank statement')
        pages += await asyncio.to_thread(source_pages, raw, filename, pdf_password)
        size += len(raw)
        if size > MAX_REQUEST_BYTES:
            raise HTTPException(413, 'Request exceeds 100 MiB')
        result.append((filename, raw))
    return result, size, pages


def source_fingerprint(files, options):
    return ent.digest([options, [(name, hashlib.sha256(raw).hexdigest()) for name, raw in files]])


async def persist(job, payload):
    import db as database
    from Database.supabasedb import _get_pool
    if job['kind'] == 'bank':
        from Database.supabasedb import _transaction_insert_tuple
        identities = []
        for item in payload:
            rows = [_transaction_insert_tuple(0, job['company_id'], job['firm_id'], tx, 0) for tx in item['transactions']]
            canonical = [dict(zip(('tx_date','narration','cheque_no','tx_type','direction','amount','balance'), row[3:10])) for row in rows]
            identities.extend(ent.bank_row_keys(job['company_id'], item['bank_name'], item['account_no'], canonical))
        async with ent.connection(await _get_pool()) as conn:
            await ent.consume(conn, job['firm_id'], identities)
        results = []
        for item in payload:
            result = await database.create_statement(job['company_id'], **item)
            manifest = ent.json_value(job.get('input_manifest')) or {}
            source = (manifest.get('files') or [])[len(results)] if manifest.get('files') else None
            if source:
                async with ent.connection(await _get_pool()) as conn:
                    await conn.execute('UPDATE statements SET original_source=$2,original_source_sha256=$3,processing_job_id=$4 WHERE id=$1',
                        result['id'],source.get('original_path',source['path']),source.get('original_sha256',source['sha256']),job['id'])
                    await conn.execute('UPDATE provider_attempts SET statement_id=$2 WHERE job_id=$1 AND statement_id IS NULL',job['id'],result['id'])
            results.append(dict(result, status='complete', file=item['file_name']))
        return results
    raise HTTPException(409, 'Unsupported job type')


async def run(pool, job, extract):
    if job['kind'] != 'bank':
        raise HTTPException(409, 'Only bank statement processing is available')
    stop = threading.Event()
    token = cancellation.set(stop)
    durably_complete = False
    try:
        async with asyncio.timeout(30*60):
            payload = await extract()
            count = sum(len(item['transactions']) for item in payload)
            if count > MAX_RECORDS:
                raise HTTPException(413, 'Limit each import to 10,000 records')
            result = await ent.finish(pool, job['id'], payload, persist)
            durably_complete = result.get('status') == 'complete'
            await _record_job_outcome(job['id'], result.get('status', 'complete'), result.get('error_code'))
            if result['status'] == 'failed' and job['kind'] == 'bank':
                await cleanup_unreferenced_sources(pool, job['id'])
            return result
    except BaseException as exc:
        stop.set()
        failure = describe_failure(exc)
        failed_job = None
        try:
            failed_job = await ent.fail(pool, job['id'], uncertain=failure['error_code'] == 'processing_interrupted', failure=failure)
        except Exception as status_error:
            log_failure(job, status_error, describe_failure(status_error), event='processing_failure_status_write_failed')
        log_failure(failed_job or job, exc, failure)
        durable_state = failed_job.get('state') if isinstance(failed_job, dict) else None
        if durable_state is None and pool is not None:
            try:
                async with pool.acquire() as conn:
                    durable_state = await conn.fetchval('SELECT state FROM billing_jobs WHERE id=$1', job['id'])
            except Exception as status_error:
                log_failure(job, status_error, describe_failure(status_error), event='processing_state_unknown_source_retained')
        if durably_complete or durable_state == 'complete':
            await _record_job_outcome(job['id'], 'complete')
        else:
            await _record_job_outcome(job['id'], 'cancelled' if isinstance(exc, asyncio.CancelledError) else 'failed',
                                      failure.get('error_code'))
        if job['kind'] == 'bank' and not job.get('input_manifest') and not durably_complete and durable_state in ('failed', 'expired', 'cancelled'):
            try:
                await cleanup_unreferenced_sources(pool, job['id'])
            except OSError as cleanup_error:
                log_failure(job, cleanup_error, describe_failure(cleanup_error), event='processing_source_cleanup_failed')
        raise
    finally:
        stop.set()
        cancellation.reset(token)


async def background(pool, job, extract):
    try:
        await run(pool, job, extract)
    except Exception:
        # run() records the failure for both synchronous and background callers.
        pass


async def extract_bank(files, company, bank_name, directory, extractor, parser, match, job_id, *, pdf_password=''):
    batch = []
    records = 0
    try:
        for filename, raw in files:
            # Leave room for the job/hash prefix within filesystem byte limits.
            source = Path(filename)
            short_name = source.stem.encode('utf-8')[:72].decode('utf-8', errors='ignore') + source.suffix.lower()
            stored = f'{hashlib.sha256(raw).hexdigest()}_{short_name}'
            # Include a random suffix to avoid races between equal uploads.
            import uuid
            stored = f'billing-{job_id}-{uuid.uuid4().hex}_{stored}'
            path = os.path.join(directory, stored)
            prepared = await asyncio.to_thread(_unlock_pdf, raw, pdf_password) if pdf_password and filename.lower().endswith('.pdf') else raw
            if prepared is not raw:
                # Retain the exact encrypted upload; downstream tools use the unlocked copy.
                await asyncio.to_thread(write_source, path + '.encrypted', raw)
            await asyncio.to_thread(write_source, path, prepared)
            if filename.lower().endswith('.pdf'):
                payload = await extractor(path, bank_name, company, stored, job_id=job_id)
            else:
                parsed = await asyncio.to_thread(parser, raw, filename)
                payload = dict(parsed, ocr_page_count=0, genai_usage={})
            records += len(payload['transactions'])
            if records > MAX_RECORDS:
                raise HTTPException(413, 'Limit each import to 10,000 records')
            if not filename.lower().endswith('.pdf'):
                await match(payload['transactions'], company)
            extracted = payload['extracted']
            usage = payload.get('genai_usage') or {}
            batch.append({'bank_name': extracted.get('Account_Branch') or bank_name,
                'account_no': extracted.get('Account_Number', ''), 'from_date': extracted.get('Statement_from_date', ''),
                'to_date': extracted.get('Statement_to_date', ''), 'file_name': stored,
                'raw_json': extracted, 'transactions': payload['transactions'], 'validation_report': payload['validation_report'],
                'ocr_page_count': payload.get('ocr_page_count', 0), 'genai_prompt_tokens': usage.get('prompt', 0),
                'genai_output_tokens': usage.get('output', 0), 'genai_thinking_tokens': usage.get('thinking', 0),
                'odl_layout': payload.get('odl_layout')})
        return batch
    except BaseException:
        from accounting.durable_jobs import current_job
        if current_job.get():
            raise
        sources = [Path(directory, item['file_name']) for item in batch]
        if 'path' in locals():
            sources.append(Path(path))
        for source in sources:
            try:
                source.unlink(missing_ok=True)
                Path(str(source) + '.encrypted').unlink(missing_ok=True)
            except OSError as cleanup_error:
                log_failure({'id': job_id, 'company_id': company}, cleanup_error,
                            describe_failure(cleanup_error), event='processing_source_cleanup_failed')
        raise

def cleanup_bank_sources(job_id):
    import uuid
    try:
        canonical = str(uuid.UUID(job_id))
    except ValueError:
        # Pre-job legacy IDs never name managed source files.
        return
    directory = Path(get_settings().DOCS_DIR)
    for path in directory.glob(f'billing-{canonical}-*'):
        if path.is_file():
            path.unlink(missing_ok=True)


async def cleanup_unreferenced_sources(pool, job_id):
    """Delete only terminal-job files after checking durable references under lock."""
    if pool is None:
        return False
    async with pool.acquire() as conn, conn.transaction():
        job = await conn.fetchrow('SELECT state FROM billing_jobs WHERE id=$1 FOR UPDATE', job_id)
        if not job or job['state'] not in ('failed', 'expired', 'cancelled', 'complete'):
            return False
        if job['state']=='complete' and not await conn.fetchval("SELECT 1 FROM statements WHERE starts_with(file_name,$1) AND source_purged_at IS NOT NULL LIMIT 1",f'billing-{job_id}-'):
            return False
        if await conn.fetchval("SELECT EXISTS(SELECT 1 FROM statements WHERE (starts_with(file_name,$1) OR starts_with(original_source,$1)) AND source_purged_at IS NULL) OR EXISTS(SELECT 1 FROM billing_jobs WHERE id<>$2 AND state IN ('queued','processing','held','retry_required') AND position($1 in input_manifest::text)>0)", f'billing-{job_id}-',job_id):
            return False
        await asyncio.to_thread(cleanup_bank_sources, job_id)
        return True
