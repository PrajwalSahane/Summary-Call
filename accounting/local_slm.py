"""Bounded local interpretation; financial extraction stays in the native worker."""
import asyncio
import json
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit

import httpx

from accounting.statement_hints import validated_hints, region_cells
from accounting.statement_guidance import PROMPT, classification_model, request_payload, bind_classification, parse_classification, eligible

PROMPT_VERSION = 'fixed-cells-v1'
MODEL = 'Spark-X2.5-4B-Q4_K_M'
TOKEN_FILE = Path(__file__).resolve().parents[1] / 'var/local-slm/server.key'
NAME = '05-local-slm'
RUNTIME_PIN = json.loads((Path(__file__).resolve().parents[1] / 'scripts/fixtures/local_slm_runtime.json').read_text())


def validate_endpoint(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or parsed.username or parsed.password
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment or not parsed.port):
        raise ValueError('SLM endpoint must be an explicit IPv4 loopback HTTP port')
    return url.rstrip('/')


def guidance_events(evidence, source_page, page, hints, history):
    """Show fixed source cells even when a proposed interpretation is rejected."""
    from accounting.local_statement import _rect
    by_id = {w['id']: w for w in source_page['words']}
    events = []
    for region in evidence['headers']:
        if region['page'] != source_page['page']:
            continue
        cells = region_cells(by_id.values(), region)
        roles = (hints or {}).get('layouts', {}).get(region['signature'], {}).get('roles', [])
        proposed = next((h.get('classification', {}) for h in history
                         if h['input']['bindings'].get('region_id') == region['region_id']), {})
        columns = {}
        for i, cell in enumerate(cells):
            role = roles[i] if i < len(roles) else proposed.get(f'c{i}', 'unresolved')
            columns[f'c{i}: {role}'] = _rect([by_id[j] for j in cell['word_ids']], page, region['page'])
        events.append({'kind': 'column' if roles else 'unresolved', 'classification': 'source_heading_cells',
                       'region_id': region['region_id'], 'word_ids': region['header_ids'],
                       'rect': _rect([by_id[j] for j in region['header_ids']], page, region['page']),
                       'columns': columns, 'interpretation_validated': bool(roles)})
    return events


async def interpret(client, payload, history):
    started = time.monotonic()
    # Bindings stay in the application. The model only classifies fixed cells.
    model_payload = {k: v for k, v in payload.items() if k != 'bindings'}
    messages = [{'role': 'system', 'content': PROMPT},
                {'role': 'user', 'content': json.dumps(model_payload, ensure_ascii=False, separators=(',', ':'))}]
    contract = classification_model(payload)
    schema = contract.model_json_schema()
    response_format = {'type': 'json_schema', 'json_schema': {'name': 'statement_hints', 'strict': True, 'schema': schema}}
    template = await client.post('/apply-template', json={'messages': messages, 'response_format': response_format,
                                                         'chat_template_kwargs': {'enable_thinking': False}})
    template.raise_for_status()
    tokens = await client.post('/tokenize', json={'content': template.json()['prompt'], 'add_special': True})
    tokens.raise_for_status()
    if len(tokens.json()['tokens']) > 6000:
        # Keep heading/summary evidence; remove complete optional example lines.
        if any(c.get('examples') for c in payload['cells']):
            smaller = {**payload, 'cells': [{**c, 'examples': []} for c in payload['cells']]}
            return await interpret(client, smaller, history)
        raise ValueError('slm_context_limit')
    record = {'input': payload, 'input_tokens': len(tokens.json()['tokens'])}
    history.append(record)
    response = await client.post('/v1/chat/completions', json={
        'model': MODEL, 'messages': messages, 'temperature': 0, 'max_tokens': 1536,
        'chat_template_kwargs': {'enable_thinking': False},
        'response_format': response_format})
    response.raise_for_status()
    body = response.json()
    record['elapsed_seconds'] = round(time.monotonic() - started, 4)
    record['usage'] = body.get('usage', {})
    choice = body['choices'][0]
    record['raw_response'] = choice.get('message', {}).get('content')
    if choice.get('finish_reason') != 'stop':
        raise ValueError('slm_incomplete_response')
    classified = parse_classification(choice['message']['content'], contract)
    record['classification'] = classified
    hint = bind_classification(payload, classified)
    record['response'] = hint
    return hint




async def assist_candidate(path, native, url, *, trace_root=None, on_attempt=None, inference_budget=90, worker_budget=60):
    if not eligible(native):
        return native
    from accounting.local_recovery import _run_attempt

    started = time.monotonic()
    history = []
    evidence = None
    hints = None
    result = {'accepted': False, 'reasons': ['slm_unavailable']}
    trace_dir = Path(trace_root) / NAME if trace_root else None
    try:
        async with asyncio.timeout(inference_budget):
            auth = {'Authorization': 'Bearer ' + TOKEN_FILE.read_text().strip()} if TOKEN_FILE.exists() else {}
            async with httpx.AsyncClient(base_url=validate_endpoint(url), timeout=inference_budget, trust_env=False,
                                         follow_redirects=False, headers=auth) as client:
                health = await client.get('/health', timeout=2)
                health.raise_for_status()
                evidence = await _run_attempt(path, 'evidence', inference_budget)
                if 'source_sha256' not in evidence:
                    raise ValueError('slm_evidence_unavailable')
                headers = list({r['signature']: r for r in reversed(evidence['headers'])}.values())
                headers.sort(key=lambda r: (r['page'], r['region_id']))
                if not headers:
                    raise ValueError('slm_no_heading_evidence')
                summaries = sorted(evidence['summaries'], key=lambda r: (r['page'] <= len(evidence['pages']) - 2, -r['page']))
                batches = [([headers[0]], [])]
                if summaries:
                    batches.append(([], summaries))
                batches.extend(([header], []) for header in headers[1:])
                if len(batches) > 4:
                    raise ValueError('slm_layout_budget')
                responses = []
                for h, s in batches:
                    response = await interpret(client, request_payload(evidence, h, s), history)
                    responses.append(response)
                hints = validated_hints(evidence, responses)
        with tempfile.TemporaryDirectory(prefix='statement-hints-') as temporary:
            hint_file = Path(temporary) / 'hints.json'
            hint_file.write_text(json.dumps(hints))
            result = await _run_attempt(path, 'pymupdf', worker_budget, hints_path=hint_file, trace_dir=trace_dir)
        if result.get('accepted'):
            result['selected_strategy'] = 'local_slm'
    except asyncio.CancelledError:
        result = {'accepted': False, 'reasons': ['slm_cancelled']}
        raise
    except TimeoutError:
        result = {'accepted': False, 'reasons': ['slm_timeout']}
    except httpx.HTTPError:
        result = {'accepted': False, 'reasons': ['slm_unavailable']}
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError) as exc:
        reason = str(exc) if type(exc) is ValueError and re.fullmatch(r'[a-z_]+', str(exc)) else 'slm_invalid_evidence_or_response'
        result = {'accepted': False, 'reasons': [reason]}
    finally:
        elapsed = round(time.monotonic() - started, 4)
        if trace_dir is not None:
            try:
                from accounting import extraction_diagnostics as diag
                diag._mkdir(trace_dir)
                written = diag._write(trace_dir / 'guidance.json', json.dumps({'model': MODEL, 'runtime_pin': RUNTIME_PIN, 'prompt_version': PROMPT_VERSION,
                    'system_prompt': PROMPT, 'applied_hints': hints,
                    'history': history, 'reasons': result.get('reasons'), 'elapsed_seconds': elapsed}, ensure_ascii=False))
                if not written and (bundle := diag._bundle_from_path(trace_dir)):
                    diag._incomplete(bundle, 'slm_guidance_write_failed')
                # Source-only trace for every page even if interpretation failed before assembly.
                if evidence and 'pages' in evidence:
                    from accounting.local_statement import _PyMuPDFPage, _trace_words
                    from types import SimpleNamespace
                    for p in evidence['pages']:
                        target = trace_dir / f'page-{p["page"]:04d}.jsonl'
                        page = _PyMuPDFPage(SimpleNamespace(rect=SimpleNamespace(width=p['width'], height=p['height'])))
                        page._source_rotation = p['rotation']
                        events = guidance_events(evidence, p, page, hints, history)
                        if target.exists():
                            payloads = [json.loads(line) for line in target.read_text().splitlines() if line.strip()]
                            payloads[0].setdefault('events', []).extend(events)
                            diag._write(target, ''.join(json.dumps(payload) + '\n' for payload in payloads))
                        else:
                            diag.write_trace(trace_dir, p['page'], {'page': p['page'], 'words': _trace_words(p['words'], page, p['page']),
                                'events': events, 'issues': result.get('reasons', []), 'status': 'read_for_guidance'})
            except Exception:
                import logging
                logging.getLogger(__name__).warning('local_slm_diagnostics_failed')
                try:
                    if bundle := diag._bundle_from_path(trace_dir):
                        diag._incomplete(bundle, 'slm_guidance_write_failed')
                except Exception:
                    pass  # Diagnostics never change an extraction result.
        if on_attempt:
            status = 'cancelled' if result.get('reasons') == ['slm_cancelled'] else 'accepted' if result.get('accepted') else 'rejected'
            await on_attempt(NAME, result, status, elapsed)
    result['slm_usage'] = {'requests': len(history), 'input_tokens': sum(h.get('usage', {}).get('prompt_tokens', 0) for h in history),
                           'output_tokens': sum(h.get('usage', {}).get('completion_tokens', 0) for h in history)}
    result['attempts'] = [*native.get('attempts', []), {'strategy': 'local_slm', 'elapsed_seconds': elapsed,
        'status': 'accepted' if result.get('accepted') else 'rejected', 'reasons': result.get('reasons', [])}]
    result['local_elapsed_seconds'] = native.get('local_elapsed_seconds', 0) + elapsed
    return result
