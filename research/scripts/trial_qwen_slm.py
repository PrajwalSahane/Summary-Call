"""Offline Qwen comparison; reuses Spark's prompt, runtime and financial checks.

Run install/start/stop/status just as for local_slm_runtime.py. The run command
accepts the existing benchmark manifests. No application settings are changed.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import resource
import socket
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import local_slm_runtime as runtime

TRIAL_DIR = ROOT / 'var/qwen-trial'
PIN = {**runtime.LOCK, **json.loads((ROOT / 'scripts/fixtures/qwen_slm_runtime.json').read_text())}


def configure():
    """Change model identity in this offline process only, never the app config."""
    from accounting import local_slm
    local_slm.MODEL = PIN['model']
    local_slm.RUNTIME_PIN = PIN
    local_slm.TOKEN_FILE = TRIAL_DIR / 'server.key'
    runtime.LOCK = PIN
    runtime.RUNTIME_DIR = TRIAL_DIR


def block_external_network():
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and address[0] != '127.0.0.1':
            raise RuntimeError('Offline Qwen trial permits only IPv4 loopback connections')

    def guarded_connect(sock, address):
        check(sock, address)
        return connect(sock, address)

    def guarded_connect_ex(sock, address):
        check(sock, address)
        return connect_ex(sock, address)

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex


async def evaluate(args, candidate_factory=None):
    from accounting import local_slm
    from accounting.local_recovery import extract_local_candidates
    from scripts.benchmark_statements import _manifest_records, summarize
    from scripts.statement_scoring import score

    items = _manifest_records(args.manifest)
    if args.id:
        items = [item for item in items if item['id'] in args.id]
    if not items:
        raise ValueError('No matching documents')
    # Validate the complete selection before starting inference, including labels.
    frozen_inputs = []
    for item in items:
        path = Path(item['path'])
        digest = runtime.digest(path)
        if item.get('sha256') != digest:
            raise ValueError(f"Source checksum mismatch: {item['id']}")
        gold_digest = runtime.digest(Path(item['gold_path'])) if item.get('gold_path') else None
        if item.get('gold'):
            gold_digest = hashlib.sha256(json.dumps(item['gold'], sort_keys=True).encode()).hexdigest()
        if item.get('gold_sha256') and item['gold_sha256'] != gold_digest:
            raise ValueError(f"Label checksum mismatch: {item['id']}")
        frozen_inputs.append({'id': item['id'], 'sha256': digest, 'gold_sha256': gold_digest})
    args.output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    run_info = {'model_pin': PIN, 'prompt_version': local_slm.PROMPT_VERSION,
                'prompt_sha256': hashlib.sha256(local_slm.PROMPT.encode()).hexdigest(),
                'thinking': False, 'temperature': 0, 'parallel_documents': 1,
                'input_limit': 6000, 'output_limit': 1536,
                'inference_budget_seconds': 90, 'assisted_worker_seconds': 60,
                'diagnostics': 'source traces and model history; no rendering',
                'code_sha256': {str(path.relative_to(ROOT)): runtime.digest(path)
                               for path in [*sorted((ROOT / 'accounting').glob('*.py')),
                                            ROOT / 'scripts/statement_scoring.py']},
                'inputs': frozen_inputs}
    args.output.with_suffix('.run.json').write_text(json.dumps(run_info, indent=2))
    results = []
    with args.output.open('x') as output:
        for index, item in enumerate(items, 1):
            started = time.monotonic()
            trace_root = args.output.parent / (args.output.stem + '-traces') / str(index)
            candidate = await (candidate_factory(item, trace_root) if candidate_factory else
                               extract_local_candidates(item['path'], slm_url=args.url, trace_root=trace_root))
            gold = item.get('gold') or (json.loads(Path(item['gold_path']).read_text()) if item.get('gold_path') else None)
            actual = 'local' if candidate.get('accepted') else 'reject' if candidate.get('unsupported') else 'ai'
            candidate.update({**item, 'actual_route': actual, 'elapsed_ms': round((time.monotonic() - started) * 1000, 2),
                              'extraction_method': 'local_slm' if candidate.get('selected_strategy') == 'local_slm' else actual,
                              'wrong_route': item.get('expected_route') not in (actual, 'probe', None),
                              'trial_model': PIN['model'],
                              'worker_rss_high_water_kb': resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss})
            if gold and item.get('purpose') != 'routing':
                candidate['score'] = score(candidate, gold)
            candidate['wrong_accepted'] = bool(candidate.get('accepted') and (
                candidate['wrong_route'] or candidate.get('score', {}).get('known_incorrect', False)))
            output.write(json.dumps(candidate, default=str) + '\n')
            output.flush()
            results.append(candidate)
            print(json.dumps({'completed': index, 'total': len(items), 'id': item['id'],
                              'route': actual, 'reasons': candidate['reasons'],
                              'wrong_accepted': candidate['wrong_accepted'], 'elapsed_ms': candidate['elapsed_ms']}), flush=True)
    summary = summarize(results)
    args.output.with_suffix('.summary.json').write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('install', 'start', 'stop', 'status', 'run'))
    parser.add_argument('--manifest', type=Path, action='append', default=[])
    parser.add_argument('--id', action='append')
    parser.add_argument('--output', type=Path, default=TRIAL_DIR / 'results.jsonl')
    parser.add_argument('--url', default='http://127.0.0.1:18081')
    args = parser.parse_args()
    # No dotenv loading or application/provider credentials in the trial process.
    os.environ['PYTHON_DOTENV_DISABLED'] = '1'
    configure()
    if args.command == 'run':
        if not args.manifest:
            parser.error('run requires at least one --manifest')
        if args.output.exists():
            parser.error('output exists; choose a new result filename')
        block_external_network()
        asyncio.run(evaluate(args))
    else:
        sys.argv = [sys.argv[0], args.command]
        runtime.main()


if __name__ == '__main__':
    main()
