"""Offline geometry ablation using frozen Qwen meanings and the shared assembler.

Provider cells are compared with the same source-backed classifications, never
provider text. This experiment does not install a new application acceptance path.
It isolates boundary quality on documents whose column meanings were classified
in the development run; missing classifications remain an explicit limitation.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def provider_layouts(page, words, number, hints, geometry):
    from accounting.statement_hints import page_layouts, regions, heading_cells
    from accounting.statement_layout import _resolve_columns
    from accounting.statement_fields import lines

    native = page_layouts(page, words, number, hints)
    headers = regions(words, page.width, number)
    result = []
    for layout, header in zip(native, headers, strict=True):
        ids = set(header['header_ids'])
        tables = [t for t in geometry['tables'] if t['page'] == number
                  and ids <= {i for c in t['cells'] for i in c['word_ids']}]
        if len(tables) != 1:
            raise ValueError('geometry_missing_or_overlapping_table')
        table = tables[0]
        fields = {}
        for cell, role in zip(heading_cells(words, ids), hints['layouts'][header['signature']]['roles'], strict=True):
            matches = [c for c in table['cells'] if set(cell['word_ids']) <= set(c['word_ids'])]
            if len(matches) != 1 or matches[0]['ambiguous_word_ids']:
                raise ValueError('geometry_ambiguous_header_cell')
            rect = matches[0]['rect']
            fields[role] = (rect['x0'] * page.width, rect['x1'] * page.width)
        columns, mode = _resolve_columns(fields)
        ordered = sorted(columns.values())
        if any(a[1] > b[0] + .01 for a, b in zip(ordered, ordered[1:])):
            raise ValueError('geometry_overlapping_columns')
        bottom = table['rect']['y1'] * page.height
        body = [w for w in words if layout['top'] < (w['top'] + w['bottom']) / 2 < bottom]
        # A word crossing a predicted cell border has uncertain source ownership.
        for word in body:
            owners = [c for c in table['cells'] if word['id'] in c['word_ids']]
            crossing = [c for c in table['cells'] if word['id'] in c['ambiguous_word_ids']]
            if len(owners) != 1 or crossing:
                raise ValueError('geometry_ambiguous_body_word')
        # Retain original words and the existing continuation/row assembly logic.
        result.append({**layout, 'columns': columns, 'mode': mode, 'bottom': bottom,
                       'x0': table['rect']['x0'] * page.width, 'x1': table['rect']['x1'] * page.width,
                       'row_bounds': [], 'borderless': True})
        if not lines(body):
            raise ValueError('geometry_empty_body')
    return result


def worker(path, hints_path, geometry_path):
    import resource
    from accounting import statement_hints
    from accounting.local_statement import extract_local_statement
    hints = json.loads(Path(hints_path).read_text())
    geometry = json.loads(Path(geometry_path).read_text())
    original = statement_hints.page_layouts
    # Scoped offline adapter; uploads never import this module.
    def adapted(page, words, number, source_hints):
        statement_hints.page_layouts = original
        try:
            return provider_layouts(page, words, number, source_hints, geometry)
        finally:
            statement_hints.page_layouts = adapted
    statement_hints.page_layouts = adapted
    result = extract_local_statement(path, strategy='pymupdf', hints=hints)
    result['worker_rss_kb'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps(result, default=str))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--geometry', type=Path)
    parser.add_argument('--manifest', type=Path, default=ROOT / 'var/geometry-trial/trial-manifest.json')
    parser.add_argument('--classifications', type=Path, default=ROOT / 'var/interpretation-trial/qwen-fixed-v1.jsonl')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--worker', nargs=3, metavar=('PDF', 'HINTS', 'GEOMETRY'))
    args = parser.parse_args()
    from scripts.trial_qwen_slm import block_external_network
    block_external_network()
    if args.worker:
        worker(*args.worker)
        return
    from scripts.benchmark_statements import _manifest_records
    from scripts.statement_scoring import score
    items = {r['id']: r for r in _manifest_records([args.manifest])}
    classifications = {r['id']: (index, r) for index, r in enumerate(
        map(json.loads, args.classifications.read_text().splitlines()), 1)}
    counts = Counter()
    with args.output.open('x') as output, tempfile.TemporaryDirectory(prefix='geometry-score-') as tmp:
        for geometry in map(json.loads, args.geometry.read_text().splitlines()):
            item = items[geometry['id']]
            start = time.monotonic()
            result = {'accepted': False, 'reasons': ['geometry_adapter_error']}
            if not geometry['error'] and item['id'] in classifications:
                index, prior = classifications[item['id']]
                trace = args.classifications.parent / (args.classifications.stem + '-traces') / str(index) / '05-local-slm/guidance.json'
                guidance = json.loads(trace.read_text()) if trace.exists() else {}
                hints = guidance.get('applied_hints')
                if hints and hints['source_sha256'] == geometry['sha256'] == item['sha256']:
                    hp, gp = Path(tmp) / 'hints.json', Path(tmp) / 'geometry.json'
                    hp.write_text(json.dumps(hints)); gp.write_text(json.dumps(geometry))
                    try:
                        proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--worker', item['path'], str(hp), str(gp)],
                                              capture_output=True, text=True, timeout=60)
                        result = json.loads(proc.stdout) if proc.returncode == 0 else {'accepted': False, 'reasons': ['geometry_worker_error'], 'error': proc.stderr[-2000:]}
                    except subprocess.TimeoutExpired:
                        result = {'accepted': False, 'reasons': ['geometry_worker_timeout']}
                else:
                    result['reasons'] = ['geometry_no_verified_classification']
            result.update(id=item['id'], engine=geometry['engine'], geometry_error=geometry['error'],
                          geometry_ms=geometry['elapsed_ms'], assembler_ms=round((time.monotonic() - start) * 1000, 2),
                          expected_route=item.get('expected_route'), family=item.get('family'))
            gold = item.get('gold') or (json.loads(Path(item['gold_path']).read_text()) if item.get('gold_path') else None)
            if result.get('accepted') and gold:
                result['score'] = score(result, gold)
            result['wrong_accepted'] = bool(result.get('accepted') and (
                item.get('expected_route') != 'local' or result.get('score', {}).get('known_incorrect')))
            counts['accepted' if result.get('accepted') else 'not_accepted'] += 1
            counts['incorrect_accepted'] += result['wrong_accepted']
            output.write(json.dumps(result) + '\n'); output.flush()
    print(json.dumps(counts))


if __name__ == '__main__':
    main()
