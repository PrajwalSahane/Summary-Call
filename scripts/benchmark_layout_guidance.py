"""Offline packet audit or explicitly budgeted live comparison; never uses app keys.

Live runs require ACCOUNTING_GUIDANCE_TEST_API_KEY and --max-spend-usd.
Manifests must bind each PDF and its labels to checksums. Outputs are private.
"""
import argparse
import asyncio
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# Must precede imports of application settings.
os.environ['PYTHON_DOTENV_DISABLED'] = '1'

from scripts.benchmark_statements import _manifest_records, _sha256
from scripts.statement_scoring import score, gold_rows, FIELDS, METADATA_FIELDS


class SpendLimit(RuntimeError):
    pass


class SpendBudget:
    """Reserve context input and the enforced output ceiling before every attempt."""
    def __init__(self, limit, context_length):
        self.limit = Decimal(str(limit))
        if not self.limit.is_finite() or self.limit <= 0 or type(context_length) is not int or context_length <= 0:
            raise ValueError('A positive budget and verified model context length are required')
        self.context_length = context_length
        self.used = Decimal(0)
        self.measured = Decimal(0)
        self.records = []

    async def request(self, send, body, **kwargs):
        from accounting.layout_guidance import usage_details
        ceiling = body.get('provider', {}).get('max_price', {})
        if (not ceiling or ceiling.get('prompt', 2) > 1 or ceiling.get('completion', 3) > 2
                or ceiling.get('request', 1) != 0 or ceiling.get('image', 1) != 0):
            raise ValueError('Benchmark requires the application price ceilings')
        attempts = kwargs.setdefault('attempts', [])
        output_limit = body.get('max_tokens', self.context_length)
        if type(output_limit) is not int or output_limit <= 0:
            raise ValueError('Benchmark requires a positive integer output token limit')
        reservation = (Decimal(self.context_length) * Decimal('0.000001')
                       + Decimal(min(output_limit, self.context_length)) * Decimal('0.000002'))
        reserved = Decimal(0)
        def reserve():
            nonlocal reserved
            if self.used + reservation > self.limit:
                raise SpendLimit('Benchmark spending reservation exhausted')
            self.used += reservation
            reserved += reservation
        kwargs['before_attempt'] = reserve
        try:
            return await send(body, **kwargs)
        finally:
            parts = [usage_details(item.get('usage')) for item in attempts]
            known = all(part['cost_usd'] is not None for part in parts)
            measured = sum((Decimal(str(part['cost_usd'])) for part in parts if part['cost_usd'] is not None), Decimal(0))
            if known:
                self.used += measured - reserved
            self.measured += measured
            self.records.append({'phase': kwargs.get('phase', 'summary' if kwargs.get('summary') else 'transactions'),
                                 'attempts': len(attempts), 'usage': parts, 'cost_complete': known,
                                 'measured_cost_usd': str(measured), 'reservation_usd': str(reserved)})


def checked_records(manifests):
    items = _manifest_records(manifests)
    seen = set()
    for item in items:
        if not item.get('sha256') or _sha256(Path(item['path'])) != item['sha256']:
            raise ValueError('Missing or mismatched PDF checksum')
        if item['sha256'] in seen:
            raise ValueError('Duplicate PDF in evaluation')
        seen.add(item['sha256'])
        gold = item.get('gold')
        if gold is None and item.get('gold_path'):
            raw = Path(item['gold_path']).read_bytes()
            if hashlib.sha256(raw).hexdigest() != item.get('gold_sha256'):
                raise ValueError('Missing or mismatched label checksum')
            gold = json.loads(raw)
        elif gold is not None:
            digest = hashlib.sha256(json.dumps(gold, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            if digest != item.get('gold_sha256'):
                raise ValueError('Missing or mismatched label checksum')
        else:
            if item.get('purpose') != 'routing':
                raise ValueError('Missing checksum-bound labels')
        item['gold'] = gold
    return items


def independent(item):
    audit = item.get('audit') or {}
    return bool(item.get('split') == 'independent' and item.get('synthetic') is False
                and item.get('previously_used') is False and item.get('source_url') and item.get('family')
                and audit.get('reviewer') and audit.get('verified_at') and audit.get('rendered_pages_verified') is True
                and set(audit.get('verified_fields', [])) >= set(FIELDS) | set(METADATA_FIELDS) | {'page_number', 'source_rects'}
                and item.get('gold') and all(set(row) >= set(FIELDS) for row in gold_rows(item['gold'])))


def scored(candidate, gold):
    value = score(candidate, gold) if gold else None
    exact = bool(candidate.get('accepted') and value and value['scorable'] and not value['known_incorrect']
                 and not any(value['unverified_fields'].values()) and not value['unverified_metadata'])
    return {'accepted': bool(candidate.get('accepted')), 'exact': exact,
            'labelled_exact': bool(candidate.get('accepted') and value and value['scorable'] and not value['known_incorrect']),
            'incorrect_accepted': bool(candidate.get('accepted') and value and value['known_incorrect']),
            'score': value}


def token_total(records):
    parts = [part for record in records for part in record['usage']]
    return sum(sum(part['tokens'].values()) for part in parts) if all(part['complete'] for part in parts) else None


def summarize(results, live):
    valid = [item for item in results if item['independent'] and item.get('expected_route') == 'local']
    baseline_tokens = [item.get('baseline', {}).get('tokens') for item in results]
    guided_tokens = [item.get('guided', {}).get('tokens') for item in results]
    measured = bool(live and results and all(value is not None for value in baseline_tokens + guided_tokens))
    long_recoveries = [1 - item['guided']['tokens'] / item['baseline']['tokens'] for item in results
                       if live and item.get('pages', 0) >= 10 and item.get('guided', {}).get('recovered')
                       and item['guided'].get('exact') and item.get('baseline', {}).get('tokens')
                       and item['guided'].get('tokens') is not None]
    rate = sum(item.get('guided', {}).get('exact', False) for item in valid) / len(valid) if valid and live else None
    incorrect = [item['id'] for item in results if item.get('guided', {}).get('incorrect_accepted')]
    regressions = [item['id'] for item in results if item.get('baseline', {}).get('native') and
                   item.get('baseline', {}).get('identity') != item.get('guided', {}).get('identity')]
    gains = statistics.median(long_recoveries) if long_recoveries else None
    gates = {'independent_corpus': len(valid) >= 20 and len({v['family'] for v in valid}) >= 5,
             'exact_acceptance': rate is not None and rate >= .9,
             'no_incorrect_acceptance': bool(live and results) and not incorrect,
             'native_regression': bool(live and any(item.get('baseline', {}).get('native') for item in results)) and not regressions,
             'aggregate_tokens': measured and sum(guided_tokens) < sum(baseline_tokens),
             'long_document_savings': gains is not None and gains >= .8}
    return {'mode': 'live' if live else 'offline', 'documents': len(results),
            'independent_valid_documents': len(valid), 'required_independent_documents': 20,
            'independent_families': len({v['family'] for v in valid}), 'required_independent_families': 5,
            'exact_acceptance_rate': rate, 'incorrect_accepted_ids': incorrect, 'native_regression_ids': regressions,
            'baseline_tokens': sum(baseline_tokens) if measured else None,
            'guided_tokens': sum(guided_tokens) if measured else None,
            'long_document_median_reduction': gains, 'gates': gates, 'release_ready': all(gates.values())}


async def evaluate(items, *, live, budget=None, on_result=None, guidance_only=False, trace_root=None):
    import fitz
    from accounting import bank_extraction, layout_guidance
    from accounting.local_recovery import extract_local_candidates
    from accounting.statement_hints import read_evidence
    from accounting.statement_guidance import compact_packet, eligible
    from settings import get_settings
    from AI import openrouter

    original = openrouter.request_json
    async def metered(body, **kw):
        return await budget.request(original, body, **kw)
    async def no_ledger_mapping(*_):
        pass
    async def no_company_lookup(*_):
        return None
    if live:
        openrouter.request_json = metered
    original_mapping = bank_extraction.apply_saved_ledger_mappings
    original_company_lookup = bank_extraction.database.get_company_display_name
    bank_extraction.apply_saved_ledger_mappings = no_ledger_mapping
    bank_extraction.database.get_company_display_name = no_company_lookup
    original_flag = os.environ.get('BANK_LAYOUT_GUIDANCE_ENABLED')
    results = []
    try:
        for item in items:
            with fitz.open(item['path']) as document:
                pages = len(document)
            result = {'id': item['id'], 'sha256': item['sha256'], 'family': item.get('family'),
                      'independent': independent(item), 'expected_route': item.get('expected_route'), 'pages': pages}
            if guidance_only:
                start = time.monotonic()
                native = await extract_local_candidates(item['path'])
                native_seconds = time.monotonic() - start
                result['baseline'] = {**scored(native, item.get('gold')), 'elapsed_seconds': native_seconds,
                                      'tokens': 0, 'calls': [], 'native': bool(native.get('accepted'))}
                before = len(budget.records)
                try:
                    guided = await layout_guidance.assist_candidate(item['path'], native,
                        trace_root=trace_root / str(len(results) + 1) if trace_root else None)
                    result['guided'] = {**scored(guided, item.get('gold')),
                        'route': 'local' if guided.get('accepted') else 'review' if guided.get('review_required')
                                 else 'reject' if guided.get('unsupported') else 'ai',
                        'recovered': guided.get('selected_strategy') == 'layout_guidance' and bool(guided.get('accepted')),
                        'reasons': guided.get('reasons', []), 'guidance': guided.get('guidance'),
                        'transactions': guided.get('transactions', []), 'meta': guided.get('meta', {}),
                        'summary': guided.get('summary', {})}
                except SpendLimit:
                    result['guided'] = {'accepted': False, 'exact': False, 'error_type': 'SpendLimit'}
                    result['incomplete'] = True
                except Exception as exc:
                    result['guided'] = {'accepted': False, 'exact': False, 'error_type': type(exc).__name__,
                                        'http_status': getattr(exc, 'status', None)}
                    if getattr(exc, 'status', None) in (401, 402, 403, 404):
                        result['incomplete'] = True
                calls = budget.records[before:]
                result['guided'].update(elapsed_seconds=time.monotonic() - start, tokens=token_total(calls), calls=calls)
            elif not live:
                candidate = await extract_local_candidates(item['path'])
                result['native'] = scored(candidate, item.get('gold'))
                if eligible(candidate):
                    try:
                        packet, contract = compact_packet(await asyncio.to_thread(read_evidence, item['path']))
                        _, size = layout_guidance.request_body(packet, contract, get_settings())
                        result.update(request_bytes=size, layouts=len(packet['layouts']), document_fields=len(packet['documents']))
                    except (ValueError, KeyError, TypeError) as exc:
                        result['packet_failure'] = str(exc) if type(exc) is ValueError else type(exc).__name__
            else:
                for enabled, key in ((False, 'baseline'), (True, 'guided')):
                    os.environ['BANK_LAYOUT_GUIDANCE_ENABLED'] = str(enabled).lower()
                    start, before = time.monotonic(), len(budget.records)
                    try:
                        output = await bank_extraction._extract_pdf(item['path'], '', 0, 'guidance-benchmark')
                        report = output['validation_report']
                        data = output['extracted']
                        summary = dict(report.get('extracted_summary', {}),
                                       statement_start_date=data['Statement_from_date'], statement_end_date=data['Statement_to_date'])
                        candidate = {'accepted': report['status'] in ('PASSED OK', 'RECONCILED'),
                                     'transactions': output['transactions'], 'summary': summary,
                                     'meta': {'account_number': data['Account_Number'], 'bank_name': data['Account_Branch']}}
                        identity = hashlib.sha256(json.dumps(candidate, sort_keys=True, default=str).encode()).hexdigest()
                        extraction = report.get('extraction', {})
                        stage = extraction.get('guidance', {})
                        result[key] = {**scored(candidate, item.get('gold')), 'identity': identity,
                                       'native': extraction.get('method') == 'local' and not stage,
                                       'recovered': stage.get('status') == 'accepted'}
                    except SpendLimit:
                        result[key] = {'accepted': False, 'exact': False, 'error_type': 'SpendLimit'}
                    except Exception as exc:
                        result[key] = {'accepted': False, 'exact': False, 'error_type': type(exc).__name__,
                                       'http_status': getattr(exc, 'status', None)}
                        if getattr(exc, 'status', None) in (401, 402, 403, 404):
                            result['incomplete'] = True
                    calls = budget.records[before:]
                    result[key].update(elapsed_seconds=time.monotonic() - start, tokens=token_total(calls), calls=calls)
                    if result[key].get('error_type') == 'SpendLimit' or result.get('incomplete'):
                        result['incomplete'] = True
                        break
            results.append(result)
            if on_result:
                on_result(result)
            if result.get('incomplete'):
                break
    finally:
        openrouter.request_json = original
        bank_extraction.apply_saved_ledger_mappings = original_mapping
        bank_extraction.database.get_company_display_name = original_company_lookup
        if original_flag is None:
            os.environ.pop('BANK_LAYOUT_GUIDANCE_ENABLED', None)
        else:
            os.environ['BANK_LAYOUT_GUIDANCE_ENABLED'] = original_flag
    return results


def stage_summary(results):
    """Comparable to historical labelled-field scores; not a full-pipeline savings gate."""
    valid = [r for r in results if r.get('expected_route') == 'local']
    negative = [r for r in results if r.get('expected_route') in ('ai', 'reject')]
    exact = sum(bool(r.get('guided', {}).get('labelled_exact')) for r in valid)
    times = [r['guided']['elapsed_seconds'] for r in results if r.get('guided', {}).get('guidance')]
    tokens = [r.get('guided', {}).get('tokens') for r in results]
    return {'mode': 'live_guidance_stage', 'documents': len(results), 'valid_documents': len(valid),
            'exact_on_labelled_fields': exact, 'labelled_exact_rate': exact / len(valid) if valid else None,
            'fully_labelled_exact_documents': sum(bool(r.get('guided', {}).get('exact')) for r in valid),
            'negative_documents': len(negative),
            'correct_negative_routes': sum(r.get('guided', {}).get('route') == r['expected_route']
                                          or (r['expected_route'] == 'ai' and r.get('guided', {}).get('route') == 'review')
                                          for r in negative),
            'incorrect_accepted_ids': [r['id'] for r in results if r.get('guided', {}).get('incorrect_accepted')
                                       or (r.get('expected_route') in ('ai', 'reject') and r.get('guided', {}).get('accepted'))],
            'median_assisted_document_seconds': statistics.median(times) if times else None,
            'guidance_requests': sum(sum(c['attempts'] for c in r.get('guided', {}).get('calls', [])) for r in results),
            'guidance_tokens': sum(tokens) if tokens and all(t is not None for t in tokens) else None,
            'full_document_fallback_executed': False, 'release_ready': False,
            'note': 'Exact on labelled fields matches the earlier trial metric; absent labels remain unverified. Fallback is a routing decision, not successful extraction.'}


async def run(args):
    import httpx
    os.environ.update(BANK_AI_PROVIDER='openrouter', OPENROUTER_MODEL=args.model,
                      BANK_LOCAL_SLM_ENABLED='false', BANK_LOCAL_OCR_ENABLED='false',
                      BANK_EXTRACTION_STRATEGY='library_first', PDF_TEXT_EXTRACTION='library',
                      EXTRACTION_DIAGNOSTICS_ENABLED='false')
    for key in ('DATABASE_URL', 'DATABASE_PASSWORD', 'GOOGLE_API_KEY', 'MISTRAL_API_KEY', 'OPENROUTER_API_KEY'):
        os.environ.pop(key, None)
    items = checked_records(args.manifest)
    if args.live:
        key = os.environ.get('ACCOUNTING_GUIDANCE_TEST_API_KEY')
        if not key or args.max_spend_usd is None:
            raise ValueError('Live evaluation requires a test-only key and --max-spend-usd')
        os.environ['OPENROUTER_API_KEY'] = key
        async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
            response = await client.get('https://openrouter.ai/api/v1/models')
            response.raise_for_status()
            model = next(item for item in response.json()['data'] if item['id'] == args.model)
        budget = SpendBudget(args.max_spend_usd, model['context_length'])
    else:
        budget = None
    args.output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    frozen = args.output.with_suffix('.manifest.json')
    with frozen.open('x') as handle:
        json.dump({'model': args.model, 'manifests': [{'path': str(p), 'sha256': _sha256(p)} for p in args.manifest],
                   'cases': items}, handle, default=str)
    os.chmod(frozen, 0o600)
    with args.output.open('x') as handle:
        os.chmod(args.output, 0o600)
        def save(result):
            handle.write(json.dumps(result, default=str) + '\n')
            handle.flush()
        results = await evaluate(items, live=args.live, budget=budget, on_result=save,
                                 guidance_only=args.guidance_only, trace_root=args.output.parent / (args.output.stem + '-traces'))
    summary = stage_summary(results) if args.guidance_only else summarize(results, args.live)
    complete = len(results) == len(items) and not any(r.get('incomplete') for r in results)
    if args.guidance_only:
        summary['complete_run'] = complete
    else:
        summary['gates']['complete_run'] = complete
        summary['release_ready'] = all(summary['gates'].values())
    summary['model'] = args.model
    if budget:
        summary.update(measured_cost_usd=str(budget.measured), charged_or_reserved_usd=str(budget.used))
    args.output.with_suffix('.summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--model', default='google/gemma-4-31b-it')
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--guidance-only', action='store_true', help='Live native-plus-guidance score; record full-AI fallback decisions without executing them')
    parser.add_argument('--max-spend-usd', type=Decimal)
    args = parser.parse_args()
    if args.guidance_only and not args.live:
        parser.error('--guidance-only requires --live')
    if args.output.exists() or args.output.with_suffix('.manifest.json').exists():
        parser.error('Choose a fresh output path; frozen evaluations are never overwritten')
    asyncio.run(run(args))


if __name__ == '__main__':
    main()
