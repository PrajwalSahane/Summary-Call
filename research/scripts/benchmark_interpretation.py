"""Compare fixed-cell interpretation using frozen source labels and local models.

The oracle is a development-only worksheet for the ORIGINAL 120 synthetic cases.
It is never available to uploads, external sources or fresh holdouts.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import trial_qwen_slm as trial
from scripts import local_slm_runtime as runtime

# Manually checked meanings of the original synthetic source headings, not bank templates.
ORACLE = {'Booked on': 'date', 'Transaction explanation': 'description', 'Bank trace': 'reference',
          'Funds withdrawn': 'debit', 'Funds received': 'credit', 'Running position': 'balance',
          'Posting Date': 'posting_date', 'Value Date': 'value_date', 'Movement': 'amount', 'Dr/Cr': 'direction'}


async def oracle_candidate(item, trace_root):
    from accounting.local_recovery import _run_attempt, extract_local_candidates
    from accounting.local_slm import eligible
    from accounting.statement_hints import validated_hints, heading_cells, summary_cells
    from accounting.statement_layout import _resolve_columns
    from accounting.statement_fields import parse_money
    import re
    from accounting.statement_metadata import LABELS, _tokens
    frozen = json.loads((ROOT / 'scripts/fixtures/slm_cases_manifest.json').read_text())
    records = frozen.get('records', frozen.get('cases', []))
    if not any(r['id'] == item['id'] and r['sha256'] == item['sha256'] for r in records):
        raise ValueError('Oracle is restricted to the frozen original development fixtures')
    native = await extract_local_candidates(item['path'])
    if not eligible(native):
        return native
    evidence = await _run_attempt(item['path'], 'evidence', 60)
    if 'pages' not in evidence:
        return evidence
    try:
        response = {'layouts': [], 'summaries': [], 'unresolved': []}
        for header in {h['signature']: h for h in evidence['headers']}.values():
            words = evidence['pages'][header['page'] - 1]['words']
            cells = heading_cells(words, header['header_ids'])
            columns = [{'role': ORACLE[c['text']], 'word_ids': c['word_ids']} for c in cells]
            mode = _resolve_columns({c['role']: i for i, c in enumerate(columns)})[1]
            response['layouts'].append({'region_id': header['region_id'], 'columns': columns,
                'convention': mode, 'evidence_word_ids': [w['id'] for w in words
                    if w['id'] in header['example_ids'] and parse_money(w['text']) is not None
                    and re.search(r'^[+\-−]|\b(?:CR|DR)\b', w['text'], re.I)][:12] if mode == 'signed' else []})
        for cell in summary_cells(evidence, evidence['summaries']):
            label = ' '.join(_tokens(cell['label']))
            field = next(key for key, aliases in LABELS.items() if label in aliases)
            response['summaries'].append({'field': field, 'scope': 'document',
                'label_ids': cell['label_ids'], 'value_ids': cell['value_ids']})
        responses = [response]
        hints = validated_hints(evidence, responses)
        with tempfile.TemporaryDirectory(prefix='oracle-hints-') as directory:
            path = Path(directory) / 'hints.json'
            path.write_text(json.dumps(hints))
            result = await _run_attempt(item['path'], 'pymupdf', 60, hints_path=path, trace_dir=trace_root)
        result['oracle'] = True
        return result
    except (ValueError, KeyError, StopIteration) as exc:
        return {'accepted': False, 'reasons': ['oracle_' + str(exc)], 'oracle': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', choices=('spark', 'qwen', 'oracle'), required=True)
    parser.add_argument('--manifest', type=Path, action='append', required=True)
    parser.add_argument('--id', action='append')
    parser.add_argument('--parser-root', type=Path, help='Frozen checkout for oracle ablation only')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--url', default='http://127.0.0.1:18081')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('output exists; choose a fresh filename')
    if args.parser_root:
        if args.model != 'oracle':
            parser.error('--parser-root requires oracle mode')
        sys.path.insert(0, str(args.parser_root.resolve()))
    os.environ['PYTHON_DOTENV_DISABLED'] = '1'
    if args.model == 'qwen':
        trial.configure()
    else:
        trial.PIN = runtime.LOCK if args.model == 'spark' else {'model': 'manual-development-oracle'}
    trial.block_external_network()
    asyncio.run(trial.evaluate(args, oracle_candidate if args.model == 'oracle' else None))
    # Preserve this runner/worksheet identity alongside the shared parser fingerprints.
    meta = args.output.with_suffix('.run.json')
    data = json.loads(meta.read_text())
    data['interpretation_runner_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    data['evaluation_mode'] = args.model
    meta.write_text(json.dumps(data, indent=2))


if __name__ == '__main__':
    main()
