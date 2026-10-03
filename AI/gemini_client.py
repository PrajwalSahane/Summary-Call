"""Shared, lazy Gemini connection and token accounting; no network work at import."""
from functools import lru_cache
import asyncio
import logging
import math

from google import genai
from google.genai import types

from settings import get_settings

logger = logging.getLogger(__name__)


def retry_delay(exc, attempt):
    """Respect Google's structured RetryInfo without logging its response body."""
    delay = 5 * 2 ** attempt
    body = getattr(exc, 'details', None)
    error = body.get('error', {}) if isinstance(body, dict) else {}
    for detail in error.get('details', []) if isinstance(error, dict) else []:
        if not isinstance(detail, dict) or detail.get('@type') != 'type.googleapis.com/google.rpc.RetryInfo':
            continue
        value = detail.get('retryDelay')
        if isinstance(value, str) and value.endswith('s'):
            try:
                seconds = float(value[:-1])
            except ValueError:
                continue
            if math.isfinite(seconds):
                delay = max(delay, seconds)
    return delay


async def retry_rejection(exc, attempt, phase):
    if getattr(exc, 'code', None) not in (429, 503) or attempt >= 2:
        raise exc
    delay = retry_delay(exc, attempt)
    if delay > 120:
        raise exc
    logger.warning('google_ai_retry status=%s retry=%s max_retries=2 delay_seconds=%.2f phase=%s',
                   exc.code, attempt + 1, delay, phase)
    await asyncio.sleep(delay)


@lru_cache(maxsize=1)
def get_client():
    config = get_settings()
    if not config.GOOGLE_API_KEY or not config.GEMINI_MODEL:
        raise RuntimeError('PDF extraction requires GOOGLE_API_KEY and GEMINI_MODEL')
    return genai.Client(api_key=config.GOOGLE_API_KEY,
                        http_options=types.HttpOptions(timeout=config.GEMINI_REQUEST_TIMEOUT_SECONDS * 1000,
                                                       retry_options=types.HttpRetryOptions(attempts=1)))


def usage_from_response(response):
    usage = getattr(response, 'usage_metadata', None)
    result = {}
    for key, field in (('prompt', 'prompt_token_count'), ('output', 'candidates_token_count'), ('thinking', 'thoughts_token_count')):
        value = getattr(usage, field, None)
        if key == 'thinking' and usage is not None and value is None:
            value = 0
        result[key] = value if type(value) is int and value >= 0 else None
    return result
