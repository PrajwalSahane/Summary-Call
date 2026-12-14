"""Paired real-PDF configuration benchmark; --prepare is offline, --run is paid."""
import argparse
import asyncio
import base64
from collections import Counter
from decimal import Decimal
import html
import os
from pathlib import Path
import time

os.environ['PYTHON_DOTENV_DISABLED'] = '1'

from .agent import summarize
from .budget import Budget
from .common import DEFAULT_OUTPUT, ROOT, dumps, file_hash, read_json, write_json
from .gateway import Gateway
from .pdf_tools import PDFTools
from .runner import source_metadata
from .sandbox import Sandbox
from .validation import end_to_end_result

MODELS = [('gemma', 'google/gemma-4-31b-it', 'coreweave/fp4'),
          ('qwen35', 'qwen/qwen3.5-397b-a17b', 'parasail/fp8'),
          ('qwen36', 'qwen/qwen3.6-35b-a3b', 'darkbloom/fp4'),
          ('claude', 'anthropic/claude-sonnet-4.6', 'anthropic')]
HOLD_AUTHORIZATION = 'User: Continue; reserve every interrupted request’s full maximum (original INR 500 ceiling).'


def local(sandbox, path, **arguments):
    code = ('import json\nfrom experiments.pdf_agent_lab.config_tools import configuration\n'
            f'def extract(pdf):\n    return configuration(pdf, **json.loads({dumps(arguments)!r}))\n')
    return sandbox.run(path, code=code)


def prepare(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    metadata = source_metadata(root, 'accounting-pdf-agent-lab:v1')
    sandbox = Sandbox(metadata['image_id'])
    inventory = read_json(DEFAULT_OUTPUT / 'inventory-recheck-2026-10-02.json')['records']
    originals = read_json(ROOT / 'benchmarks/pdf_accuracy_20260914/inventory.json')
    manifest = []
    for original in originals:
        if not any(original['text_chars']):
            continue
        match = next((r for r in inventory if r['sha256'] == original['sha256']), None)
        path = Path(match['path'] if match else original['path'])
        item = {key: original[key] for key in ('id', 'sha256', 'pages')}
        item['path'] = str(path)
        if not path.exists():
            item['unavailable'] = True
        elif file_hash(path) != item['sha256']:
            raise ValueError('source_hash_mismatch')
        manifest.append(item)
    write_json(root / 'manifest.json', manifest)
    for item in manifest:
        if item.get('unavailable'):
            print(item['id'], 'unavailable', flush=True)
            continue
        directory = root / 'inputs' / item['id']
        for operation in ('baseline', 'configuration'):
            try:
                result = sandbox.run(item['path']) if operation == 'baseline' else local(sandbox, item['path'])
                write_json(directory / (operation + '.json'), result)
                brief = result['result']
                print(item['id'], operation, brief.get('accepted', brief.get('layout_count')),
                      len(brief.get('transactions', [])), brief.get('reasons', []), flush=True)
                if operation == 'configuration':
                    for i, crop in enumerate(brief['crops']):
                        (directory / f'layout-{i}.png').write_bytes(base64.b64decode(crop['image_base64']))
            except Exception as exc:
                write_json(directory / (operation + '.json'), {'error': str(exc)[:500]})
                print(item['id'], operation, str(exc)[:150], flush=True)


def financial_spot_score(candidate, item):
    from accounting.statement_fields import parse_date
    gold = read_json(ROOT / 'benchmarks/pdf_accuracy_20260914/gold.json')
    later = read_json(ROOT / 'benchmarks/pdf_accuracy_20260914/later-page-gold.json')
    references = {1: gold[item['id']]}
    references.update({int(k.split(':')[1]): v for k, v in later.items() if k.startswith(item['id'] + ':')})
    def expected(row):
        return (parse_date(row['date']), Decimal(row['debit']), Decimal(row['credit']), Decimal(row['balance']))
    def observed(row):
        amount = Decimal(str(row['amount']))
        return (parse_date(row['date']), amount if row['direction'] == 'Withdrawal' else Decimal(0),
                amount if row['direction'] == 'Deposit' else Decimal(0),
                Decimal(str(row['balance'])) if row.get('balance') is not None else None)
    pages = []
    for page, rows in references.items():
        wanted = [expected(r) for r in rows]
        actual = [observed(r) for r in candidate.get('transactions', []) if r.get('page_number') == page]
        missing, extra = Counter(wanted) - Counter(actual), Counter(actual) - Counter(wanted)
        pages.append({'page': page, 'expected': len(wanted), 'actual': len(actual),
                      'exact_rows': sum((Counter(wanted) & Counter(actual)).values()),
                      'missing_or_wrong': sum(missing.values()), 'extra_or_wrong': sum(extra.values()),
                      'ordered_exact': wanted == actual})
    return {'scope': 'manual financial labels on selected pages only; descriptions unscored',
            'pages': pages, 'expected': sum(p['expected'] for p in pages),
            'exact_rows': sum(p['exact_rows'] for p in pages), 'ordered_exact': all(p['ordered_exact'] for p in pages)}


def attach(candidate, summary):
    from accounting.recipe_extraction import attach_summary
    from accounting.local_recovery import decode_candidate
    candidate = decode_candidate(dumps(candidate))
    metadata = [{'field': k, 'value': v} for k, v in summary.get('meta', {}).items()]
    amounts = []
    for key, value in summary.get('summary', {}).items():
        if key.endswith('_date'):
            metadata.append({'field': key, 'value': [value]})
        else:
            amounts.append({'field': key, 'value': value, 'scope': 'document'})
    result = attach_summary(candidate, {'metadata': metadata, 'summaries': amounts})
    result.update({k: v for k, v in summary.items() if k not in ('meta', 'summary')})
    return result


def hold_unknown(budget, start):
    for record in budget.records()[start:]:
        if record['state'] in ('reserved', 'unknown'):
            budget.hold_unknown(record['id'], authorization=HOLD_AUTHORIZATION)


async def run(root, selected_models=None):
    provenance = read_json(root / 'provenance.json')
    sandbox = Sandbox(provenance['image_id'])
    budget = Budget(DEFAULT_OUTPUT / 'first-experiment-budget.sqlite')
    if (root / 'results.json').exists():
        raise ValueError('paid_run_already_started_use_new_output')
    results = []
    write_json(root / 'budget-before.json', budget.records())
    for alias, model, provider in MODELS:
        if selected_models is not None and alias not in selected_models:
            continue
        gateway = Gateway(budget, root / alias, model=model, provider=provider)
        start = len(budget.records())
        try:
            await gateway.capabilities()
            await gateway.smoke()
        except Exception as exc:
            hold_unknown(budget, start)
            write_json(root / alias / 'smoke-error.json', {'error': str(exc)[:500]})
            print(alias, 'smoke_failed', str(exc)[:100], flush=True)
            continue
        for item in read_json(root / 'manifest.json'):
            if item.get('unavailable'):
                continue
            if file_hash(item['path']) != item['sha256']:
                raise ValueError('source_hash_mismatch')
            directory = root / alias / item['id']
            gateway.owner = alias + ':' + item['id']
            gateway.phase = 'comparison'
            before = len(budget.records())
            started = time.monotonic()
            candidate, summary = {}, {}
            record = {'model': alias, 'id': item['id'], 'pages': item['pages'], 'status': 'failed',
                      'configuration_attempts': [], 'summary_completed': False}
            prepared = read_json(root / 'inputs' / item['id'] / 'configuration.json')
            baseline = read_json(root / 'inputs' / item['id'] / 'baseline.json').get('result', {})
            try:
                if 'error' in prepared:
                    record['configuration_error'] = prepared['error']
                else:
                    prepared = prepared['result']
                    messages = [dict(m) for m in prepared['messages']]
                    messages[0]['content'] += '\nRequired JSON schema: ' + dumps(prepared['schema'])
                    messages[1]['content'] = [{'type': 'text', 'text': messages[1]['content']},
                        *[{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + c['image_base64']}}
                          for c in prepared['crops']]]
                    for attempt in range(2):
                        response = None
                        try:
                            response = await gateway.json(messages, stage='configuration' if attempt == 0 else 'repair', max_tokens=4096)
                            write_json(directory / f'configuration-{attempt}.json', response)
                            execution = local(sandbox, item['path'], response=response)
                            candidate = execution['result']['candidate']
                            write_json(directory / f'extraction-{attempt}.json', execution)
                            write_json(directory / 'recipe.json', execution['result']['recipe'])
                            record['peak_rss_kib'] = max(record.get('peak_rss_kib', 0), execution['peak_rss_kib'])
                            record['configuration_attempts'].append({'valid_configuration': True, 'reasons': candidate.get('reasons', [])})
                            if candidate.get('accepted'):
                                break
                            failure = dumps(candidate.get('reasons', []))
                        except Exception as exc:
                            hold_unknown(budget, before)
                            failure = str(exc)[:500]
                            record['configuration_attempts'].append({'valid_configuration': False, 'error': failure})
                        if response is not None:
                            messages.append({'role': 'assistant', 'content': dumps(response)})
                        messages.append({'role': 'user', 'content': 'One repair is allowed. Local validation failed: ' + failure})
                pdf = PDFTools(item['path'])
                try:
                    summary = await summarize(pdf, gateway)
                    write_json(directory / 'summary.json', summary)
                    record['summary_completed'] = True
                finally:
                    pdf.close()
                if candidate:
                    candidate = attach(candidate, summary)
                baseline_with_summary = attach(baseline, summary) if baseline else {}
                write_json(directory / 'baseline-with-summary.json', baseline_with_summary)
            except Exception as exc:
                record['error'] = str(exc)[:500]
            finally:
                hold_unknown(budget, before)
                charges = budget.records()[before:]
                write_json(directory / 'charges.json', charges)
                write_json(directory / 'candidate.json', candidate)
                record.update(rows=len(candidate.get('transactions', [])), accepted=candidate.get('accepted', False),
                              reasons=candidate.get('reasons', []), elapsed_seconds=round(time.monotonic() - started, 3),
                              requests=len(charges), known_cost_inr=str(sum((Decimal(c['actual']) for c in charges if c['actual'] is not None), Decimal(0))),
                              held_maximum_inr=str(sum((Decimal(c['reserved']) for c in charges if c['state'] == 'held_unknown'), Decimal(0))))
                record['spot_score'] = financial_spot_score(candidate, item)
                record['baseline_spot_score'] = financial_spot_score(baseline, item)
                record['end_to_end'] = end_to_end_result({'arm': 'B', 'status': 'accepted' if record['accepted'] else 'failed'}, candidate, charges)
                record['validation_pass'] = all(v is True for k, v in record['end_to_end']['checks'].items()
                                                if k not in ('verified_reference', 'exact_reference_match'))
                results.append(record)
                write_json(root / 'results.json', results)
                write_json(root / 'budget-after.json', budget.records())
                print(alias, item['id'], 'rows', record['rows'], 'validation_pass', record['validation_pass'],
                      'spot', record['spot_score']['exact_rows'], '/', record['spot_score']['expected'],
                      'cost', record['known_cost_inr'], 'errors', record.get('error', ''), flush=True)
    report(root, results)


def report(root, results):
    import csv
    with (root / 'results.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=['model', 'id', 'pages', 'rows', 'accepted', 'validation_pass', 'known_cost_inr', 'held_maximum_inr', 'requests', 'elapsed_seconds'])
        writer.writeheader()
        writer.writerows({k: r[k] for k in writer.fieldnames} for r in results)
    body = '<h1>Real PDF configuration comparison</h1><p>Full-document validation and partial independently labelled financial accuracy are separate. No whole-document exact accuracy claim.</p>'
    body += '<table border="1"><tr><th>Model</th><th>Document</th><th>Pages</th><th>Rows</th><th>Validation pass</th><th>Labelled rows exact</th><th>Reasons</th></tr>'
    for r in results:
        reason = dumps({'attempts': r['configuration_attempts'], 'failed_checks': r['end_to_end']['failed_checks'], 'error': r.get('error')})
        values = [r['model'], r['id'], r['pages'], r['rows'], r['validation_pass'],
                  f"{r['spot_score']['exact_rows']}/{r['spot_score']['expected']}", reason]
        body += '<tr>' + ''.join('<td>' + html.escape(str(v)) + '</td>' for v in values) + '</tr>'
    body += '</table><h2>Representative source crops</h2>'
    for path in sorted((root / 'inputs').glob('*/layout-*.png')):
        body += f'<p>{html.escape(path.parent.name)}</p><img style="max-width:100%" src="{html.escape(str(path.relative_to(root)))}">'
    (root / 'report.html').write_text('<!doctype html><meta charset="utf-8"><title>Qwen real PDF trial</title><style>body{font:16px system-ui;margin:2rem}td,th{padding:.5rem;vertical-align:top}table{border-collapse:collapse}</style>' + body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--models', nargs='+', choices=[row[0] for row in MODELS])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--prepare', action='store_true')
    action.add_argument('--run', action='store_true')
    args = parser.parse_args()
    prepare(args.output) if args.prepare else asyncio.run(run(args.output, args.models))


if __name__ == '__main__':
    main()
