"""Freeze the 24 development and 10 public-control geometry inputs, offline."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slm-manifest', type=Path, default=ROOT / 'var/slm-evaluation/generated/manifest.json')
    parser.add_argument('--public-manifest', type=Path, default=ROOT / 'scripts/fixtures/interpretation_public_manifest.json')
    parser.add_argument('--output', type=Path, required=True, help='New directory; inputs must already be restored')
    args = parser.parse_args()
    from scripts.benchmark_statements import _manifest_records
    from scripts.trial_statement_geometry import block_external_network
    from accounting.statement_hints import read_evidence
    block_external_network()
    items = [r for r in _manifest_records([args.slm_manifest]) if r['id'].endswith(('-00', '-06'))]
    items += _manifest_records([args.public_manifest])
    if len(items) != 34 or len({r['id'] for r in items}) != 34:
        raise ValueError('Expected 24 original development documents and 10 distinct public controls')
    args.output.mkdir(parents=True, mode=0o700, exist_ok=False)
    evidence = {}
    for item in items:
        with Path(item['path']).open('rb') as source:
            if hashlib.file_digest(source, 'sha256').hexdigest() != item['sha256']:
                raise ValueError('Source checksum mismatch: ' + item['id'])
        if item.get('gold_path'):
            with Path(item['gold_path']).open('rb') as gold:
                item['gold_sha256'] = hashlib.file_digest(gold, 'sha256').hexdigest()
        try:
            evidence[item['id']] = read_evidence(item['path'])
        except (OSError, ValueError) as exc:
            evidence[item['id']] = {'_error': str(exc)}
    (args.output / 'trial-manifest.json').write_text(json.dumps({'records': items}, indent=2))
    (args.output / 'evidence.json').write_text(json.dumps(evidence))
    print(json.dumps({'documents': len(items), 'native_preflight_skips': sum('_error' in e for e in evidence.values())}))


if __name__ == '__main__':
    main()
