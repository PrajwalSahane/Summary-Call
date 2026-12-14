"""Public processing failures and traceback locations, without financial input."""
import asyncio
import logging
from pathlib import Path
import traceback

import asyncpg
import httpx
from fastapi import HTTPException
from google.genai.errors import APIError
from mistralai.models.sdkerror import SDKError as MistralSDKError
from pydantic import ValidationError

from AI.openrouter import OpenRouterError, OpenRouterTransportError
from accounting.imports import ImportProblem

class FullAIExtractionDisabled(ImportProblem):
    pass


logger = logging.getLogger(__name__)
MESSAGES = {
    'full_ai_extraction_disabled': 'Local extraction needs review. Whole-document AI is off or over its page cap, so no full-document request was sent.',
    'processing_failed': 'Processing failed unexpectedly. Use the job reference to check the server logs.',
    'previous_processing_failure': 'This earlier attempt failed before error details were recorded. Retry to start a new attempt.',
    'provider_rate_limited': 'The AI provider rate limit was reached. Wait before retrying.',
    'provider_auth_failed': 'The AI provider rejected the API credentials or permissions. Check the server configuration.',
    'provider_payment_required': 'The AI provider requires credits. Check the provider account.',
    'provider_model_unavailable': 'The configured AI model is unavailable. Check its model name and access.',
    'provider_request_invalid': 'The AI provider rejected the request settings. Check model compatibility.',
    'provider_unavailable': 'The AI provider is temporarily unavailable. Try again later.',
    'provider_response_invalid': 'The AI response could not be validated. No statement was saved.',
    'processing_interrupted': 'Processing was interrupted or timed out. Completion is uncertain; wait five minutes before retrying.',
    'source_unavailable': 'The source file or extraction dependency could not be found. Check document storage and extraction setup.',
    'storage_unavailable': 'Document storage could not be accessed. Check directory permissions and available disk space.',
    'database_unavailable': 'The database operation failed. Check database connectivity and migrations in the server logs.',
    'invalid_import': 'The document could not be parsed or validated. Check its format and required fields.',
    'processing_access_denied': 'Company or membership access changed during processing. Check your access before retrying.',
    'processing_record_limit': 'The import exceeds the processing size or record limit.',
    'processing_storage_limit': 'There is insufficient space to hold the extracted batch. Add capacity before uploading again.',
    'processing_configuration': 'AI extraction is not configured. Check the selected provider key and model on the server.',
}
OPENROUTER_INTERRUPTION_MESSAGES = {
    'full_ai_extraction_disabled': 'Local extraction needs review. Whole-document AI is off or over its page cap, so no full-document request was sent.',
    'connect_timeout': 'Timed out connecting to OpenRouter.',
    'read_timeout': 'Timed out waiting for response data from OpenRouter.',
    'write_timeout': 'Timed out sending the request to OpenRouter.',
    'pool_timeout': 'Timed out waiting for an HTTP connection to OpenRouter.',
    'request_timeout': 'OpenRouter did not complete within the configured request deadline.',
    'transport_error': 'The connection to OpenRouter failed.',
}


def public_failure(details):
    """Whitelist persisted codes; never expose arbitrary JSON or exception messages."""
    details = details if isinstance(details, dict) else {}
    code = details.get('error_code')
    if not isinstance(code, str) or code not in MESSAGES:
        code = 'previous_processing_failure'
    result = {'error_code': code, 'error': MESSAGES[code]}
    provider = details.get('provider')
    if provider in ('google_ai_studio', 'openrouter', 'mistral'):
        result['provider'] = provider
    kind = details.get('provider_failure_kind')
    if (code == 'processing_interrupted' and provider == 'openrouter' and
            isinstance(kind, str) and kind in OPENROUTER_INTERRUPTION_MESSAGES):
        result['provider_failure_kind'] = kind
        result['error'] = OPENROUTER_INTERRUPTION_MESSAGES[kind] + ' Completion is uncertain; wait five minutes before retrying.'
        transport = details.get('provider_transport_error')
        if transport in ('ConnectTimeout', 'ReadTimeout', 'WriteTimeout', 'PoolTimeout', 'TimeoutError',
                         'ConnectError', 'ReadError', 'WriteError', 'CloseError', 'RemoteProtocolError',
                         'LocalProtocolError', 'ProxyError', 'UnsupportedProtocol'):
            result['provider_transport_error'] = transport
        elapsed = details.get('provider_elapsed_ms')
        if type(elapsed) is int and 0 <= elapsed <= 30 * 60 * 1000:
            result['provider_elapsed_ms'] = elapsed
    status = details.get('provider_status')
    if type(status) is int and 400 <= status <= 599:
        result['provider_status'] = status
        result['error'] += f' (HTTP {status})'
    return result


def describe_failure(exc):
    details = {}
    code = 'processing_failed'
    if isinstance(exc, OpenRouterTransportError):
        details = {'provider': 'openrouter', 'provider_failure_kind': exc.kind,
                   'provider_transport_error': exc.transport_error, 'provider_elapsed_ms': exc.elapsed_ms}
        code = 'processing_interrupted'
    elif isinstance(exc, (APIError, OpenRouterError, MistralSDKError)):
        if isinstance(exc, APIError):
            details['provider'], status = 'google_ai_studio', exc.code
        elif isinstance(exc, MistralSDKError):
            details['provider'], status = 'mistral', exc.raw_response.status_code
        else:
            details['provider'], status = 'openrouter', exc.status
        details['provider_status'] = status
        code = {400: 'provider_request_invalid', 401: 'provider_auth_failed', 402: 'provider_payment_required',
                403: 'provider_auth_failed', 404: 'provider_model_unavailable', 429: 'provider_rate_limited'}.get(
                    status, 'provider_unavailable' if type(status) is int and status >= 500 else 'provider_response_invalid')
        if isinstance(exc, OpenRouterError) and str(exc).startswith('OpenRouter extraction requires '):
            code = 'processing_configuration'
    elif isinstance(exc, (asyncio.CancelledError, TimeoutError, httpx.TransportError)):
        code = 'processing_interrupted'
    elif isinstance(exc, FileNotFoundError):
        code = 'source_unavailable'
    elif isinstance(exc, OSError):
        code = 'storage_unavailable'
    elif isinstance(exc, (asyncpg.PostgresError, asyncpg.InterfaceError)):
        code = 'database_unavailable'
    elif isinstance(exc, ValidationError):
        code = 'provider_response_invalid'
    elif isinstance(exc, FullAIExtractionDisabled):
        code = 'full_ai_extraction_disabled'
    elif isinstance(exc, ImportProblem):
        code = 'invalid_import'
    elif isinstance(exc, HTTPException):
        code = {403: 'processing_access_denied', 404: 'processing_access_denied',
                413: 'processing_record_limit', 422: 'invalid_import', 503: 'database_unavailable'}.get(exc.status_code, code)
    elif isinstance(exc, RuntimeError) and str(exc) == 'PDF extraction requires GOOGLE_API_KEY and GEMINI_MODEL':
        code = 'processing_configuration'
    return public_failure(dict(details, error_code=code))


def log_failure(job, exc, details, *, event='processing_job_failed'):
    # No exception text, source lines, frame locals, filenames of uploaded files,
    # provider bodies, or Pydantic inputs. Locations still identify the failing code.
    frames = traceback.extract_tb(exc.__traceback__)
    frames = frames if len(frames) <= 8 else frames[:3] + frames[-5:]
    locations = ' > '.join(f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}' for frame in frames)
    transport = ''
    if isinstance(exc, OpenRouterTransportError):
        transport = (f' transport_error={exc.transport_error} phase={exc.phase}'
                     f' page_start={exc.page_start} page_end={exc.page_end} page_count={exc.page_count}'
                     f' elapsed_ms={exc.elapsed_ms} request_timeout_seconds={exc.timeout_seconds}')
    logger.error('%s job=%s firm=%s company=%s stage=%s error_type=%s code=%s provider=%s http_status=%s sqlstate=%s reason=%s traceback=%s%s',
                 event, job['id'], job.get('firm_id'), job.get('company_id'), job.get('stage', 'processing'),
                 type(exc).__name__, details['error_code'], details.get('provider'), details.get('provider_status'),
                 getattr(exc, 'sqlstate', None) if isinstance(exc, asyncpg.PostgresError) else None,
                 details['error'], locations or 'unavailable', transport)
