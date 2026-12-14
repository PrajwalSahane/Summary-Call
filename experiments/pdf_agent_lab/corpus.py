"""Hash-bound inventory, leakage-safe selection and independent label loading."""
from collections import defaultdict
import csv
import os
import re
from pathlib import Path

from .common import ROOT, digest, file_hash, read_json, write_json
from .pdf_tools import PDFTools

SKIP = {'.git', '.venv', '.venv-sec', 'node_modules', '__pycache__', '.cache', 'pdf-agent-lab'}


def inventory(roots, manifests, *, previous=None):
    metadata = {}
    for manifest in manifests:
        data = read_json(manifest)
        for item in data if isinstance(data, list) else data.get('records', data.get('cases', [])):
            if item.get('sha256'):
                checked = dict(item)
                if checked.get('gold_path'):
                    checked['gold_path'] = str((Path(manifest).parent / checked['gold_path']).resolve())
                metadata.setdefault(item['sha256'], {}).update(checked)
    previous_rows = {}
    if previous and Path(previous).exists():
        with Path(previous).open() as stream:
            for item in csv.DictReader(stream):
                previous_rows[item.get('sha256', '')] = item
    unique = {}
    for root in roots:
        for directory, dirs, names in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not (Path(directory) / d).is_symlink())
            for name in sorted(names):
                path = Path(directory) / name
                if path.suffix.lower() != '.pdf' or path.is_symlink():
                    continue
                sha = file_hash(path)
                if sha in unique:
                    if str(path.resolve()) not in unique[sha]['copies']:
                        unique[sha]['copies'].append(str(path.resolve()))
                    continue
                known = metadata.get(sha, {})
                item = {key: known[key] for key in ('family', 'statement_group', 'synthetic', 'expected_route',
                        'source', 'source_url', 'url', 'gold', 'gold_path', 'gold_sha256', 'audit') if key in known}
                family = known.get('family', known.get('layout_family', 'unclassified:' + str(path.parent.relative_to(root))))
                # Unknown related variants are conservatively kept in one group until audited.
                item.update(id=sha[:16], sha256=sha, path=str(path.resolve()), copies=[str(path.resolve())],
                            family=family, statement_group=known.get('statement_group', 'unverified:' + family),
                            grouping_verified=bool(known.get('statement_group')), bytes=path.stat().st_size,
                            previous=previous_rows.get(sha))
                try:
                    pdf = PDFTools(path)
                    report = pdf.inventory()
                    pdf.close()
                    item.update(page_count=report['page_count'], classification=report['classification'],
                                page_features=report['pages'])
                except Exception as exc:
                    item.update(classification='unreadable', error=type(exc).__name__)
                unique[sha] = item
    return {'version': 1, 'files': sum(len(v['copies']) for v in unique.values()),
            'unique_pdfs': len(unique), 'records': list(unique.values())}


def select(manifest, maximum=30):
    if not 1 <= maximum <= 30:
        raise ValueError('initial_comparison_limit_is_30')
    by_family = defaultdict(list)
    for item in manifest['records']:
        if item['classification'] == 'digital':
            by_family[item['family']].append(item)
    singles = [items[0] for family, items in sorted(by_family.items())
               if family.startswith('AyonPal_')][:min(3, maximum)]
    queues = {}
    # Reserve room for three independent statements per reusable family.
    families = sorted(((f, rows) for f, rows in by_family.items() if not f.startswith('AyonPal_')), key=lambda pair: (
        -len({r['statement_group'] for r in pair[1]}), pair[0]))[:max(1, (maximum - len(singles)) // 3)]
    for family, items in families:
        ordered = sorted(items, key=lambda item: (item['page_count'], item['sha256']))
        preferred = [ordered[0], ordered[len(ordered) // 2], ordered[-1], *ordered]
        groups, queue = set(), []
        for item in preferred:
            if item['statement_group'] not in groups:
                queue.append(item)
                groups.add(item['statement_group'])
        queues[family] = queue
    selected = [dict(item) for item in singles]
    # Round robin covers families before spending on additional members.
    for index in range(3):
        for queue in queues.values():
            if index < len(queue) and len(selected) < maximum:
                selected.append(dict(queue[index]))
    groups_by_family = defaultdict(list)
    for item in selected:
        groups_by_family[item['family']].append(item)
    for items in groups_by_family.values():
        for index, item in enumerate(items):
            item['split'] = ('learn', 'dev', 'holdout')[index] if len(items) >= 3 else 'document_only'
    verify_splits(selected)
    return {'version': 1, 'selection_sha256': digest([(i['sha256'], i['split']) for i in selected]),
            'records': selected, 'note': 'Existing corpus, held out prospectively from this lab, not externally unseen data.'}


def verify_splits(items):
    groups, hashes = {}, set()
    for item in items:
        if 'id' in item and not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', item['id']):
            raise ValueError('invalid_document_id')
        if item['sha256'] in hashes:
            raise ValueError('duplicate_pdf_in_evaluation')
        hashes.add(item['sha256'])
        group = item['statement_group']
        if group in groups and groups[group] != item['split']:
            raise ValueError('statement_group_crosses_splits')
        groups[group] = item['split']


def load_gold(item):
    if item.get('gold_path'):
        path = Path(item['gold_path'])
        if not path.exists():
            return None, {'unavailable': True}
        if file_hash(path) != item.get('gold_sha256'):
            raise ValueError('reference_checksum_mismatch')
        return read_json(path), item.get('audit', {})
    if item.get('gold') is not None:
        if digest(item['gold']) != item.get('gold_sha256'):
            raise ValueError('reference_checksum_mismatch')
        return item['gold'], item.get('audit', {})
    return None, {}


def make_gold_template(item, output):
    """Empty audit sidecar, never prefilled from a candidate parser."""
    write_json(output, {'pdf_sha256': item['sha256'], 'audit': {'reviewer': '', 'verified_at': '',
               'rendered_pages_verified': False, 'geometry_verified': False, 'ambiguous_fields': []},
               'gold': {'transactions': [], 'meta': {}, 'summary': {}},
               'instructions': 'Transcribe from rendered PDF. Do not use extraction output as the reference.'})


def default_manifests():
    return sorted((ROOT / 'scripts/fixtures').glob('*manifest*.json')) + [ROOT / 'scripts/fixtures/independent_statement_labels.json']


def attach_gold(manifest, identifier, reference):
    result = read_json(manifest)
    item = next(r for r in result['records'] if r['id'] == identifier)
    sidecar = read_json(reference)
    if sidecar['pdf_sha256'] != item['sha256']:
        raise ValueError('reference_PDF_checksum_mismatch')
    item.pop('gold_path', None)
    item.update(gold=sidecar['gold'], gold_sha256=digest(sidecar['gold']), audit=sidecar['audit'])
    return result
