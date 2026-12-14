"""Optional, bounded cloud classification followed by the shared native parser."""
import asyncio
import json
import logging
from pathlib import Path
import re
import tempfile
import time

from AI import openrouter
from AI.openrouter import usage_details
from accounting.local_recovery import _run_attempt
from accounting.statement_guidance import (MAX_OUTPUT_TOKENS, MAX_REQUEST_BYTES, bind_compact,
    compact_packet, compact_messages, trim_example, parse_classification, eligible)
from settings import get_settings

NAME = '05-layout-guidance'
PROMPT_VERSION = 'compact-structure-v9'
logger = logging.getLogger(__name__)


def request_body(packet, contract, config):
    limit = 2048 if packet.get('phase') == 'summary' else MAX_OUTPUT_TOKENS
    while True:
        messages = compact_messages(packet)
        schema = openrouter.strict_schema(contract)
        if config.BANK_AI_PROVIDER == 'openrouter':
            body = openrouter.json_request_body(config.OPENROUTER_MODEL, messages, schema, 'StatementStructure')
            body['max_tokens'] = limit
        else:
            body = {'model': config.GEMINI_MODEL, 'contents': messages[1]['content'],
                    'config': {'system_instruction': messages[0]['content'], 'response_mime_type': 'application/json',
                               'response_json_schema': schema, 'temperature': 0,
                               'max_output_tokens': limit,
                               'thinking_config': {'thinking_level': 'MINIMAL'}}}
        size = len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode())
        if size <= MAX_REQUEST_BYTES:
            return body, size
        if not trim_example(packet):
            raise ValueError('guidance_request_budget')


async def generate_structure(packet, contract, record):
    config = get_settings()
    body, size = request_body(packet, contract, config)
    record.update(request_bytes=size, input=packet, request=body)
    attempts = record['attempts']
    if config.BANK_AI_PROVIDER == 'openrouter':
        data = await openrouter.request_json(body, page_numbers=[1], phase=packet.get('phase', 'structure'), max_retries=0,
                                             timeout_seconds=90, retry_connect=False, attempts=attempts)
        if not isinstance(data, dict):
            raise ValueError('guidance_invalid_response')
        record['provider_request_id'] = data.get('id')
        try:
            choice = data['choices'][0]
            if choice.get('finish_reason') != 'stop' or choice['message'].get('refusal'):
                raise ValueError('guidance_incomplete_response')
            raw = choice['message']['content']
        except (KeyError, IndexError, TypeError):
            raise ValueError('guidance_invalid_response') from None
    else:
        from AI.gemini_client import get_client
        from google.genai import types
        current = {'attempt': 1, 'status': 'in_flight'}
        attempts.append(current)
        start = time.monotonic()
        try:
            response = await get_client().aio.models.generate_content(
                model=body['model'], contents=body['contents'], config=types.GenerateContentConfig(**body['config']))
        except Exception as exc:
            code = getattr(exc, 'code', None)
            current.update(status='provider_error' if code is not None else 'transport_error', http_status=code)
            raise
        finally:
            current['elapsed_seconds'] = time.monotonic() - start
        usage = getattr(response, 'usage_metadata', None)
        output, thinking = getattr(usage, 'candidates_token_count', None), getattr(usage, 'thoughts_token_count', 0) or 0
        current.update(status='response_received', http_status=200, usage={
            'prompt_tokens': getattr(usage, 'prompt_token_count', None),
            'completion_tokens': output + thinking if output is not None else None,
            'completion_tokens_details': {'reasoning_tokens': thinking}})
        candidates = getattr(response, 'candidates', None) or []
        if not candidates or str(candidates[0].finish_reason).split('.')[-1] != 'STOP':
            raise ValueError('guidance_incomplete_response')
        raw = response.text
    record['raw_response'] = raw
    classified = parse_classification(raw, contract)
    record['classification'] = classified
    return classified


def public_record(record):
    generated = [attempt for attempt in record['attempts']
                 if attempt.get('http_status') == 200 or attempt.get('status') == 'in_flight'
                 or attempt.get('status') == 'transport_error']
    parts = [usage_details(attempt.get('usage')) for attempt in generated]
    tokens = {key: (sum(part['tokens'][key] for part in parts)
                    if all(part['tokens'][key] is not None for part in parts) else None)
              for key in ('prompt', 'output', 'thinking')}
    return {'provider': record['provider'], 'model': record['model'], 'prompt_version': record.get('prompt_version', PROMPT_VERSION),
            'requests': len(record['attempts']), 'request_bytes': record.get('request_bytes', 0),
            'tokens': tokens, 'usage_complete': all(value is not None for value in tokens.values()),
            'cost_usd': sum(part['cost_usd'] for part in parts) if all(part['cost_usd'] is not None for part in parts) else None,
            'elapsed_seconds': record.get('elapsed_seconds'), 'status': record['status'],
            'reasons': record.get('reasons', [])}


def log_record(record):
    stage = public_record(record)
    tokens = stage['tokens']
    openrouter.logger.info(
        'statement_model_usage phase=%s provider=%s model=%s cached=%s requests=%s '
        'prompt_tokens=%s output_tokens=%s thinking_tokens=%s cost_usd=%s status=%s',
        record.get('phase', 'guidance'), stage['provider'], stage['model'], record.get('cached', False),
        stage['requests'], *(tokens[key] if tokens[key] is not None else 'unknown'
                             for key in ('prompt', 'output', 'thinking')),
        stage['cost_usd'] if stage['cost_usd'] is not None else 'unknown', stage['status'])


async def assist_candidate(path, native, *, trace_root=None, on_attempt=None, inference_budget=90, worker_budget=60):
    if not eligible(native):
        return native
    config = get_settings()
    record = {'provider': config.BANK_AI_PROVIDER,
              'model': config.OPENROUTER_MODEL if config.BANK_AI_PROVIDER == 'openrouter' else config.GEMINI_MODEL,
              'prompt_version': PROMPT_VERSION, 'attempts': [], 'status': 'preparing'}
    started = time.monotonic()
    result = {'accepted': False, 'reasons': ['guidance_unavailable']}
    trace_dir = Path(trace_root) / NAME if trace_root else None
    try:
        async with asyncio.timeout(inference_budget):
            evidence = await _run_attempt(path, 'evidence', inference_budget)
            if 'source_sha256' not in evidence:
                raise ValueError('guidance_evidence_unavailable')
            packet, contract = compact_packet(evidence)
            ids = {i for payload in packet['layouts'].values() for cell in payload['bindings']['cells'] for i in cell['word_ids']}
            ids.update(i for pairs in packet['documents'].values() for pair in pairs for i in pair['label_ids'] + pair['value_ids'])
            ids.update(i for header in evidence['headers'] for i in header['example_ids'])
            record['source_sha256'] = evidence['source_sha256']
            record['source_bindings'] = [word for page in evidence['pages'] for word in page['words'] if word['id'] in ids]
            classified = await generate_structure(packet, contract, record)
            hints = bind_compact(evidence, packet, classified)
            record['applied_hints'] = hints
        with tempfile.TemporaryDirectory(prefix='statement-guidance-') as temporary:
            hint_file = Path(temporary) / 'hints.json'
            hint_file.write_text(json.dumps(hints))
            result = await _run_attempt(path, 'pymupdf', worker_budget, hints_path=hint_file, trace_dir=trace_dir)
        from accounting.local_contract import _valid_local_candidate
        if _valid_local_candidate(result, for_review=True):
            result['review_required'] = True
        if result.get('accepted') or result.get('review_required'):
            result['selected_strategy'] = 'layout_guidance'
        record['status'] = ('accepted' if result.get('accepted') else 'review_required' if result.get('review_required')
                            else 'rejected' if result.get('unsupported') else 'fallback')
    except asyncio.CancelledError:
        record['status'] = 'cancelled'
        raise
    except TimeoutError:
        if record['attempts']:
            record['status'] = 'uncertain'
            raise
        result['reasons'] = ['guidance_preparation_timeout']
        record['status'] = 'fallback'
    except openrouter.OpenRouterResponseError:
        result['reasons'] = ['guidance_invalid_response']
        record['status'] = 'fallback'
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        reason = str(exc) if type(exc) is ValueError and re.fullmatch(r'[a-z_]+', str(exc)) else 'guidance_invalid_response'
        result['reasons'] = [reason]
        result['unsupported'] = reason.startswith('unsupported_')
        record['status'] = 'rejected' if result['unsupported'] else 'fallback'
    except Exception:
        record['status'] = 'provider_error'
        raise
    finally:
        record.update(elapsed_seconds=round(time.monotonic() - started, 4), reasons=result.get('reasons', []))
        result['guidance'] = public_record(record)
        if trace_dir is not None:
            try:
                from accounting import extraction_diagnostics as diag
                diag._mkdir(trace_dir)
                if not diag._write(trace_dir / 'guidance.json', json.dumps(record, ensure_ascii=False, default=str)):
                    if bundle := diag._bundle_from_path(trace_dir):
                        diag._incomplete(bundle, 'layout_guidance_write_failed')
            except Exception:
                logger.warning('layout_guidance_diagnostics_failed')
        if on_attempt:
            await on_attempt(NAME, result, record['status'], record['elapsed_seconds'])
    result['attempts'] = [*native.get('attempts', []), {'strategy': 'layout_guidance', 'status': record['status'],
                         'elapsed_seconds': record['elapsed_seconds'], 'reasons': result.get('reasons', [])}]
    result['local_elapsed_seconds'] = native.get('local_elapsed_seconds', 0) + record['elapsed_seconds']
    return result
