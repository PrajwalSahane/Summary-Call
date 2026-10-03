"""Optional bank extraction provider; Gemini stays available through BANK_AI_PROVIDER."""
import asyncio
import base64
from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
import json
import logging
import math
import re
import time
import uuid

import fitz
import httpx
from pydantic import ValidationError

from AI.prompts import _SYSTEM_PROMPT, _USER_PROMPT, _SUMMARY_SYSTEM_PROMPT, _SUMMARY_USER_PROMPT, bank_context
from settings import get_settings
from structured_outputs.structured_output import BankStatement, BalanceSummary

ENDPOINT = 'https://openrouter.ai/api/v1/chat/completions'
FREE_GEMMA_MODEL = 'google/gemma-4-31b-it:free'
_MAX_RETRIES = 3
logger = logging.getLogger(__name__)


def configure_logging():
    """Expose LLM progress under Uvicorn without enabling verbose SDK/root logs."""
    logger.setLevel(logging.INFO)
    if not logger.hasHandlers():
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger.addHandler(handler)


def _log_identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_. /:-]{1,100}', value) else 'unavailable'


class OpenRouterError(RuntimeError):
    """Public-safe failure: provider response bodies can contain financial input."""

    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


class OpenRouterResponseError(OpenRouterError):
    """A completed HTTP response whose body cannot be interpreted."""


class OpenRouterTransportError(TimeoutError):
    """An uncertain request with safe diagnostics, without the original body or URL."""

    def __init__(self, cause, *, summary, page_numbers, elapsed_ms, timeout_seconds, phase=None):
        super().__init__('OpenRouter request failed; provider completion is uncertain')
        kinds = {httpx.ConnectTimeout: 'connect_timeout', httpx.ReadTimeout: 'read_timeout',
                 httpx.WriteTimeout: 'write_timeout', httpx.PoolTimeout: 'pool_timeout',
                 TimeoutError: 'request_timeout'}
        self.kind = next((kind for cls, kind in kinds.items() if isinstance(cause, cls)), 'transport_error')
        self.transport_error = type(cause).__name__
        self.phase = phase or ('summary' if summary else 'transactions')
        self.page_start, self.page_end = min(page_numbers), max(page_numbers)
        self.page_count = len(page_numbers)
        self.elapsed_ms = elapsed_ms
        self.timeout_seconds = timeout_seconds


def validate_configuration():
    config = get_settings()
    if not config.OPENROUTER_API_KEY or not config.OPENROUTER_MODEL:
        raise OpenRouterError('OpenRouter extraction requires OPENROUTER_API_KEY and OPENROUTER_MODEL')
    return config


def strict_schema(model):
    schema = model.model_json_schema()

    def visit(node):
        if isinstance(node, dict):
            node.pop('default', None)
            if node.get('type') == 'object':
                node['additionalProperties'] = False
                node['required'] = list(node.get('properties', {}))
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(schema)
    return schema


def request_payload(pages_bytes, markdowns, page_numbers, *, summary=False,
                    prev_tail_transaction=None, account_holder_hint=None):
    config = get_settings()
    if not config.OPENROUTER_MODEL:
        raise OpenRouterError('OpenRouter extraction requires OPENROUTER_MODEL')
    if not 1 <= len(pages_bytes) <= 16 or len(pages_bytes) != len(markdowns) or len(pages_bytes) != len(page_numbers):
        raise ValueError('Each PDF page requires matching markdown and a source page number')
    if any(type(number) is not int or number < 1 for number in page_numbers):
        raise ValueError('Source page numbers must be positive integers')
    model = BalanceSummary if summary else BankStatement
    content = [{'type': 'text', 'text': value} for value in bank_context(page_numbers, prev_tail_transaction, account_holder_hint)]
    for raw, markdown, number in zip(pages_bytes, markdowns, page_numbers, strict=True):
        with fitz.open(stream=raw, filetype='pdf') as document:
            if len(document) != 1:
                raise ValueError('Expected a single source PDF page')
            page = document[0]
            scale = min(150 / 72, 1800 / max(page.rect.width, page.rect.height))
            pixels = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
            encoded = base64.b64encode(pixels.tobytes('png')).decode('ascii')
        content.extend([
            {'type': 'text', 'text': f'--- PDF Page {number} ---'},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + encoded}},
            {'type': 'text', 'text': f'[Page {number} extracted markdown]\n{markdown}'},
        ])
    content.append({'type': 'text', 'text': _SUMMARY_USER_PROMPT if summary else _USER_PROMPT})
    return json_request_body(config.OPENROUTER_MODEL,
        [{'role': 'system', 'content': _SUMMARY_SYSTEM_PROMPT if summary else _SYSTEM_PROMPT},
         {'role': 'user', 'content': content}], strict_schema(model), model.__name__)


def json_request_body(model_name, messages, schema, name):
    body = {
        'model': model_name,
        'messages': messages,
        'temperature': 0, 'stream': False,
        'reasoning': {'enabled': False},
        'response_format': {'type': 'json_schema', 'json_schema': {
            'name': name, 'strict': True, 'schema': schema}},
        # Paid limits are prices per million tokens, not a total dollar budget.
        'provider': {'require_parameters': True, 'allow_fallbacks': False, 'data_collection': 'deny',
                     'sort': 'throughput',
                     'max_price': {'prompt': 1, 'completion': 2, 'request': 0, 'image': 0}},
    }
    if model_name == FREE_GEMMA_MODEL:
        # This endpoint supports JSON mode but not provider-enforced JSON schema.
        schema = body['response_format']['json_schema']['schema']
        body['response_format'] = {'type': 'json_object'}
        body['messages'][0]['content'] += '\nReturn a JSON object matching this schema: ' + json.dumps(schema)
    if model_name.endswith(':free'):
        body['provider']['max_price'] = dict(prompt=0, completion=0, request=0, image=0)
    return body


def usage_details(usage):
    """Retain unknown counts so neither guidance nor fallback reports false savings."""
    usage = usage if isinstance(usage, dict) else {}
    def count(value):
        return value if type(value) is int and value >= 0 else None
    prompt = count(usage.get('prompt_tokens'))
    completion = count(usage.get('completion_tokens'))
    details = usage.get('completion_tokens_details') or {}
    thinking = count(details.get('reasoning_tokens', 0)) if isinstance(details, dict) else None
    output = completion - thinking if completion is not None and thinking is not None and thinking <= completion else None
    cost = usage.get('cost')
    cost = cost if type(cost) in (int, float) and math.isfinite(cost) and cost >= 0 else None
    tokens = {'prompt': prompt, 'output': output, 'thinking': thinking}
    return {'tokens': tokens, 'complete': all(value is not None for value in tokens.values()), 'cost_usd': cost}


def parse_response(data, *, summary=False):
    try:
        if not isinstance(data, dict) or data.get('error'):
            raise ValueError('Provider error')
        choice = data['choices'][0]
        if choice.get('finish_reason') != 'stop' or choice['message'].get('refusal'):
            raise ValueError('Incomplete response')
        raw = json.loads(choice['message']['content'], parse_float=Decimal)
        if not summary and (not isinstance(raw, dict) or 'transactions' not in raw):
            raise ValueError('Missing transactions')
        result = (BalanceSummary if summary else BankStatement).model_validate(raw).model_dump()
        return result, usage_details(data.get('usage'))['tokens']
    except (KeyError, IndexError, TypeError, ValueError, ValidationError):
        raise OpenRouterError('OpenRouter returned incomplete or invalid statement data; nothing was committed') from None


def _retry_delay(header, attempt):
    delay = 5 * 2 ** attempt
    if header:
        try:
            requested = float(header)
        except ValueError:
            try:
                requested = (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return delay
        if math.isfinite(requested):
            delay = max(delay, requested)
    return delay


async def request_json(body, *, summary=False, page_numbers, phase=None, max_retries=None,
                       timeout_seconds=None, retry_connect=True, attempts=None, before_attempt=None):
    config = validate_configuration()
    retries = _MAX_RETRIES if max_retries is None else max_retries
    phase = phase or ('summary' if summary else 'transactions')
    label = (f'request={uuid.uuid4().hex} phase={phase}'
             f' page_start={min(page_numbers)} page_end={max(page_numbers)} page_count={len(page_numbers)}')
    # An async HTTP request is cancellable when the durable job deadline expires.
    timeout = config.OPENROUTER_REQUEST_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=30), trust_env=False) as client:
        for attempt in range(retries + 1):
            if before_attempt is not None:
                before_attempt()
            start = time.monotonic()
            attempt_record = {'attempt': attempt + 1, 'status': 'in_flight'}
            if attempts is not None:
                attempts.append(attempt_record)
            generation = 'unavailable'
            received_headers = False
            logger.info('openrouter_request_start %s attempt=%d model=%s timeout_seconds=%s output_token_limit=%s',
                        label, attempt + 1, _log_identifier(body['model']), timeout, body.get('max_tokens', 'provider_default'))
            try:
                async with asyncio.timeout(timeout):
                    async with client.stream('POST', ENDPOINT,
                                             headers={'Authorization': 'Bearer ' + config.OPENROUTER_API_KEY}, json=body) as response:
                        received_headers = True
                        attempt_record.update(status='response_received', http_status=response.status_code)
                        generation = _log_identifier(response.headers.get('x-generation-id'))
                        logger.info('openrouter_response_headers %s generation=%s http_status=%d elapsed_ms=%d',
                                    label, generation, response.status_code, round((time.monotonic() - start) * 1000))
                        raw = bytearray()
                        last_progress = start
                        if response.status_code == 200:
                            async for chunk in response.aiter_bytes():
                                raw.extend(chunk)
                                if len(raw) > 2 * 1024 * 1024:
                                    logger.error('openrouter_response_too_large %s generation=%s', label, generation)
                                    raise OpenRouterResponseError('OpenRouter response exceeded the safe size limit')
                                now = time.monotonic()
                                if now - last_progress >= 15:
                                    logger.info('openrouter_waiting %s generation=%s elapsed_ms=%d received_bytes=%d',
                                                label, generation, round((now - start) * 1000), len(raw))
                                    last_progress = now
            except (httpx.TransportError, TimeoutError) as exc:
                attempt_record.update(status='transport_error', elapsed_seconds=time.monotonic() - start)
                if (retry_connect and not received_headers and isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                        and attempt < retries):
                    delay = _retry_delay(None, attempt)
                    logger.warning('openrouter_connect_retry transport_error=%s retry=%d max_retries=%d delay_seconds=%.1f phase=%s',
                                   type(exc).__name__, attempt + 1, retries, delay,
                                   phase)
                    await asyncio.sleep(delay)
                    continue
                logger.error('openrouter_request_failed %s generation=%s transport_error=%s elapsed_ms=%d',
                             label, generation, type(exc).__name__, round((time.monotonic() - start) * 1000))
                # A dropped connection may happen after the provider accepts work.
                raise OpenRouterTransportError(
                    exc, summary=summary, page_numbers=page_numbers,
                    elapsed_ms=round((time.monotonic() - start) * 1000), timeout_seconds=timeout, phase=phase,
                ) from None
            attempt_record['elapsed_seconds'] = time.monotonic() - start
            if response.status_code in (429, 503) and attempt < retries:
                delay = _retry_delay(response.headers.get('retry-after'), attempt)
                if delay > 60:
                    raise OpenRouterError(f'OpenRouter requires a longer wait; retry later (HTTP {response.status_code})',
                                          status=response.status_code)
                logger.warning('openrouter_retry status=%d retry=%d max_retries=%d delay_seconds=%.1f phase=%s',
                               response.status_code, attempt + 1, retries, delay,
                               phase)
                await asyncio.sleep(delay)
                continue
            if response.status_code != 200:
                logger.error('openrouter_request_rejected %s generation=%s http_status=%d', label, generation, response.status_code)
                raise OpenRouterError(f'OpenRouter request rejected (HTTP {response.status_code})', status=response.status_code)
            try:
                data = json.loads(raw)
            except ValueError:
                logger.error('openrouter_response_invalid %s generation=%s reason=invalid_json', label, generation)
                raise OpenRouterResponseError('OpenRouter returned an invalid response') from None
            if isinstance(data, dict):
                attempt_record['usage'] = data.get('usage')
            error = data.get('error') if isinstance(data, dict) else None
            status = error.get('code') if isinstance(error, dict) else None
            if type(status) is int and 400 <= status <= 599:
                logger.error('openrouter_provider_error %s generation=%s provider_status=%d', label, generation, status)
                raise OpenRouterError(f'OpenRouter provider reported a failure (HTTP {status})', status=status)
            return data


async def _generate(pages_bytes, markdowns, page_numbers, *, summary=False,
                    prev_tail_transaction=None, account_holder_hint=None):
    validate_configuration()
    body = await asyncio.to_thread(request_payload, pages_bytes, markdowns, page_numbers, summary=summary,
                                  prev_tail_transaction=prev_tail_transaction, account_holder_hint=account_holder_hint)
    started = time.monotonic()
    data = await request_json(body, summary=summary, page_numbers=page_numbers)
    result, usage = parse_response(data, summary=summary)
    logger.info('openrouter_complete generation=%s provider=%s transactions=%d prompt_tokens=%s output_tokens=%s thinking_tokens=%s elapsed_ms=%d',
                _log_identifier(data.get('id')), _log_identifier(data.get('provider')),
                len(result.get('transactions', [])), usage['prompt'], usage['output'], usage['thinking'],
                round((time.monotonic() - started) * 1000))
    return result, usage


async def generate_response(pages_bytes, markdowns, page_numbers, prev_tail_transaction=None, account_holder_hint=None):
    return await _generate(pages_bytes, markdowns, page_numbers,
                           prev_tail_transaction=prev_tail_transaction, account_holder_hint=account_holder_hint)


async def generate_summary(pages_bytes, markdowns, page_numbers):
    if not pages_bytes:
        return {}, {'prompt': 0, 'output': 0, 'thinking': 0}
    return await _generate(pages_bytes, markdowns, page_numbers, summary=True)
