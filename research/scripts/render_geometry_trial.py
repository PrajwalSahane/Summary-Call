"""Render provider cells over native PDF pages, without inventing transaction boxes."""
import argparse
import hashlib
import html
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--geometry', type=Path, action='append', required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--id', action='append', required=True)
    parser.add_argument('--page', type=int, default=1)
    args = parser.parse_args()
    if args.page < 1:
        parser.error('--page must be at least 1')
    import fitz
    from accounting.extraction_diagnostics import _paint_image, _html, LEGEND
    from scripts.benchmark_statements import _manifest_records
    evidence = json.loads(args.evidence.read_text())
    items = {r['id']: r for r in _manifest_records([args.manifest])}
    args.output.mkdir(parents=True, mode=0o700, exist_ok=False)
    body = '<h1>Native source and provider geometry</h1><p>' + html.escape(LEGEND) + '</p>'
    def box(rect):
        return {'page': args.page, 'x': rect['x0'], 'y': rect['y0'],
                'w': rect['x1'] - rect['x0'], 'h': rect['y1'] - rect['y0']}
    number = 0
    for path in args.geometry:
        for geometry in map(json.loads, path.read_text().splitlines()):
            if geometry['id'] not in args.id:
                continue
            number += 1
            title = html.escape(geometry['engine'] + ' / ' + geometry['id'])
            if geometry['error']:
                body += '<section><h2>' + title + '</h2><pre>' + html.escape(geometry['error']) + '</pre></section>'
                continue
            item = items[geometry['id']]
            with Path(item['path']).open('rb') as source:
                if hashlib.file_digest(source, 'sha256').hexdigest() != geometry['sha256']:
                    raise ValueError('Geometry source checksum mismatch')
            page = evidence[item['id']]['pages'][args.page - 1]
            events = []
            for table in geometry['tables']:
                if table['page'] != args.page:
                    continue
                events.append({'kind': 'table', 'rect': box(table['rect'])})
                events.extend({'kind': 'column', 'rect': box(c['rect'])} for c in table['cells'])
                uncertain = {i for c in table['cells'] for i in c['ambiguous_word_ids']}
                for word in page['words']:
                    if word['id'] in uncertain:
                        events.append({'kind': 'unresolved', 'rect': box({
                            'x0': word['x0'] / page['width'], 'x1': word['x1'] / page['width'],
                            'y0': word['top'] / page['height'], 'y1': word['bottom'] / page['height']})})
            with fitz.open(item['path']) as pdf:
                native = pdf[args.page - 1]
                scale = 1600 / max(native.rect.width, native.rect.height)
                source = args.output / f'{number}-source.png'
                native.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(source)
            annotated = args.output / f'{number}-annotated.png'
            annotated.write_bytes(_paint_image(source, events))
            count = sum(t['page'] == args.page for t in geometry['tables'])
            body += ('<section><h2>' + title + '</h2><p>Detected tables on this page: ' + str(count) + '.</p>'
                     '<p>Physical cells only. Provider text and confidence are not financial evidence.</p>'
                     '<a href="' + source.name + '">Original page</a><img src="' + annotated.name + '" alt="Table and cell boundaries">'
                     '<details><summary>Provider/native ownership</summary><pre>' + html.escape(json.dumps(geometry, indent=2)) + '</pre></details></section>')
    (args.output / 'index.html').write_text(_html('Geometry evidence', body))


if __name__ == '__main__':
    main()
