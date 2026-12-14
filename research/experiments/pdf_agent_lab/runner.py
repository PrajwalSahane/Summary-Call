"""CLI orchestrator. Application routes never import this package."""
import argparse
import asyncio
import base64
from decimal import Decimal
import importlib.metadata
import os
import shutil
from pathlib import Path
import subprocess
import time
from unittest.mock import patch

# Must precede application imports; the lab never automatically loads .env.
os.environ['PYTHON_DOTENV_DISABLED'] = '1'

from .agent import Agent, SYSTEM, SUMMARY_SYSTEM, finalize, summarize
from .budget import Budget, BudgetStop
from .common import DEFAULT_OUTPUT, ROOT, VERSION, digest, dumps, file_hash, money, read_json, write_json
from .corpus import attach_gold, default_manifests, inventory, load_gold, make_gold_template, select, verify_splits
from .gateway import Gateway, MODEL, PROVIDER
from .pdf_tools import PDFTools
from .registry import RecipeStore, Registry
from .report import report
from .sandbox import IMAGE, Sandbox, build_image, snapshot_sources
from .validation import end_to_end_result, score_result, validate_candidate


async def recipe_baseline(pdf, gateway, sandbox, output, store_root=None):
    from AI import openrouter
    from accounting import recipe_extraction, layout_guidance
    from accounting.local_recovery import decode_candidate
    store = RecipeStore(store_root or output / 'recipe-store')
    async def request(body, **kwargs):
        return await gateway.request(body, stage=kwargs.get('phase', 'recipe'), **kwargs)
    async def local(path, strategy, timeout, **kwargs):
        hints = read_json(kwargs['hints_path']) if kwargs.get('hints_path') else None
        raw = await asyncio.to_thread(sandbox.run, path, request={'operation': 'reader', 'strategy': strategy, 'hints': hints})
        return raw['result'] if strategy == 'evidence' else decode_candidate(dumps(raw['result']))
    with patch.object(recipe_extraction, 'RecipeStore', return_value=store), \
            patch.object(recipe_extraction, 'get_settings', return_value=gateway.config), \
            patch.object(layout_guidance, 'get_settings', return_value=gateway.config), \
            patch.object(openrouter, 'request_json', request), \
            patch.object(recipe_extraction, '_run_attempt', local):
        result = await recipe_extraction.extract(pdf.path, 1, pool=None, job_id='lab')
        if result.get('recipe_extraction', {}).get('blockers'):
            result.update(accepted=False, review_required=True)
        return result


def source_metadata(root, image):
    hashes = snapshot_sources(root / 'source-snapshot')
    versions = {name: importlib.metadata.version(name) for name in ('PyMuPDF', 'pdfplumber', 'pydantic', 'httpx')}
    identifier = subprocess.check_output(['docker', 'image', 'inspect', image, '--format', '{{.Id}}'], text=True).strip()
    label = subprocess.check_output(['docker', 'image', 'inspect', image, '--format',
                                     '{{index .Config.Labels "pdf-agent-lab.source"}}'], text=True).strip()
    if label != digest(hashes):
        raise ValueError('sandbox_image_source_mismatch: rebuild the lab image')
    value = {'version': VERSION, 'source_sha256': digest(hashes), 'source_hashes': hashes, 'packages': versions,
             'image_id': identifier, 'image': image, 'agent_prompt': SYSTEM, 'summary_prompt': SUMMARY_SYSTEM,
             'lock_sha256': file_hash(ROOT / 'experiments/pdf_agent_lab/uv.lock')}
    write_json(root / 'provenance.json', value)
    return value


def charged(records):
    if any(row['actual'] is None for row in records):
        return None
    return str(sum((money(row['actual']) for row in records), Decimal(0)))


async def run(args):
    if any(arm != 'A' for arm in args.arms) and not os.environ.get('PDF_AGENT_LAB_API_KEY'):
        raise ValueError('PDF_AGENT_LAB_API_KEY_required; application keys are never used')
    root = Path(args.output).resolve()
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    records = read_json(args.manifest)['records']
    verify_splits(records)
    for item in records:
        if file_hash(item['path']) != item['sha256']:
            raise ValueError('PDF_checksum_mismatch')
    write_json(root / 'manifest.json', {'records': records})
    provenance = source_metadata(root, args.image)
    sandbox = Sandbox(provenance['image_id'])
    registry = Registry(args.registry or root / 'parsers')
    gateway, budget = None, None
    if any(arm != 'A' for arm in args.arms):
        budget_path = Path(args.budget_ledger or DEFAULT_OUTPUT / 'first-experiment-budget.sqlite')
        budget_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        budget = Budget(budget_path, limit_inr=args.budget_inr, usd_inr=args.usd_inr)
        gateway = Gateway(budget, root, model=args.model, provider=args.provider)
        await gateway.capabilities()
        await gateway.smoke()
    results, learning = [], {}
    previous = {}
    resume = getattr(args, 'resume_from', None)
    if resume:
        resume = Path(resume).resolve()
        if read_json(resume / 'manifest.json')['records'] != records:
            raise ValueError('resume_manifest_mismatch')
        old_source = read_json(resume / 'provenance.json')['source_hashes']
        allowed = {'experiments/pdf_agent_lab/budget.py', 'experiments/pdf_agent_lab/runner.py'}
        if any(provenance['source_hashes'].get(k) != v for k, v in old_source.items() if k not in allowed):
            raise ValueError('resume_extraction_source_changed')
        for name in ('baseline-recipes', 'parsers'):
            if (resume / name).exists():
                shutil.copytree(resume / name, root / name, dirs_exist_ok=True)
        previous = {(r['arm'], r['id'], r['repeat']): r for r in read_json(resume / 'results.json')
                    if r['status'] != 'not_run_budget' and r.get('cost_inr') is not None
                    and (r['arm'] == 'A' or r.get('requests', 0) > 0)}
        write_json(root / 'continuation.json', {'previous_run': str(resume),
                   'retained_attempts': [r['artifact'] for r in previous.values()]})
    order = {'learn': 0, 'dev': 1, 'document_only': 2, 'holdout': 3}
    queue = [(item, 0) for item in sorted(records, key=lambda r: (order.get(r.get('split'), 2), r['family'], r['sha256']))]
    if args.repeats:
        difficult = sorted((r for r in records if r.get('split') == 'dev'), key=lambda r: (-r['page_count'], r['sha256']))[:6]
        queue += [(item, repeat) for repeat in range(1, 3) for item in difficult]
    try:
        for item, repeat in queue:
            for arm in args.arms:
                if args.mode == 'learn' and item.get('split') not in ('learn', 'dev'):
                    continue
                if args.mode == 'reuse' and item.get('split') in ('learn', 'dev'):
                    continue
                directory = root / f'{arm}-{item["id"]}-r{repeat}'
                prior = previous.get((arm, item['id'], repeat))
                if prior:
                    shutil.copytree(resume / prior['artifact'], directory)
                    if arm == 'D' and item.get('split') == 'learn':
                        saved = directory / 'agent.json'
                        outcome = read_json(saved) if saved.exists() else {}
                        if outcome.get('status') == 'complete':
                            learning[item['family']] = {'code': outcome['code'], 'path': item['path'],
                                                       'sha256': item['sha256'], 'group': item['statement_group']}
                    results.append({**prior, 'retained_from': str(resume)})
                    continue
                directory.mkdir(mode=0o700)
                row = {key: item.get(key) for key in ('id', 'sha256', 'family', 'split')}
                row.update(arm=arm, repeat=repeat, artifact=directory.name, status='started', peak_rss_kib=0)
                started = time.monotonic()
                before = len(budget.records()) if budget else 0
                candidate, pdf = {}, None
                try:
                    if item['classification'] != 'digital':
                        row['status'] = 'unsupported_digital_only'
                        continue
                    pdf = PDFTools(item['path'])
                    if pdf.sha != item['sha256']:
                        raise ValueError('PDF_changed_after_manifest_validation')
                    if gateway:
                        gateway.owner = directory.name
                        gateway.phase = 'repeatability' if repeat else 'comparison'
                    if arm == 'A':
                        execution = await asyncio.to_thread(sandbox.run, pdf.path)
                        candidate = execution['result']
                        row['peak_rss_kib'] = execution['peak_rss_kib']
                    elif arm == 'B':
                        baseline_root = root / 'baseline-recipes'
                        if item.get('split') in ('learn', 'dev') and not repeat:
                            store_root = baseline_root
                        else:
                            store_root = directory / 'recipe-store'
                            if baseline_root.exists():
                                shutil.copytree(baseline_root, store_root)
                        candidate = await recipe_baseline(pdf, gateway, sandbox, directory, store_root)
                    elif arm == 'C' or arm == 'D' and item.get('split') == 'learn' and not repeat and args.mode != 'reuse':
                        agent = Agent(pdf, sandbox, gateway, directory)
                        outcome = await agent.run()
                        write_json(directory / 'agent.json', outcome)
                        candidate = outcome['candidate']
                        row.update(peak_rss_kib=outcome['peak_rss_kib'], agent_status=outcome['status'])
                        if arm == 'D' and outcome['status'] == 'complete':
                            learning[item['family']] = {'code': outcome['code'], 'path': item['path'], 'sha256': item['sha256'], 'group': item['statement_group']}
                        candidate = finalize(pdf, candidate, await summarize(pdf, gateway))
                    else:
                        trained = learning.get(item['family'])
                        if item.get('split') == 'dev' and trained and not repeat and args.mode != 'reuse':
                            execution = await asyncio.to_thread(sandbox.run, pdf.path, code=trained['code'])
                            candidate = execution['result']
                            validation = validate_candidate(pdf, candidate)
                            if validation['valid']:
                                original = PDFTools(trained['path'])
                                try:
                                    parser = registry.save(trained['code'], [original, pdf], family=item['family'], source_hashes=[trained['sha256']], source_groups=[trained['group']])
                                    registry.freeze(parser, development_passes=[item['sha256']], development_groups=[item['statement_group']])
                                    row['parser_id'] = parser
                                finally:
                                    original.close()
                        else:
                            parser = registry.match(pdf, family=item['family'])
                            if parser is None:
                                row['status'] = 'unsupported_no_frozen_parser'
                                candidate = await summarize(pdf, gateway)
                                continue
                            if item.get('split') == 'holdout':
                                used_hashes = [*parser['learning_sources'], *parser.get('development_passes', [])]
                                used_groups = [*parser.get('learning_groups', []), *parser.get('development_groups', [])]
                                if not used_groups or item['sha256'] in used_hashes or item['statement_group'] in used_groups:
                                    raise ValueError('heldout_source_leakage_or_missing_split_provenance')
                            execution = await asyncio.to_thread(sandbox.run, pdf.path, code=parser['code'])
                            candidate, row['parser_id'] = execution['result'], parser['id']
                        row['peak_rss_kib'] = execution['peak_rss_kib']
                        candidate = finalize(pdf, candidate, await summarize(pdf, gateway))
                    row['status'] = 'accepted' if candidate.get('accepted') else 'review' if candidate.get('review_required') else 'failed'
                    try:
                        ids = [identifier for tx in candidate.get('transactions', [])[:3]
                               for entry in tx.get('evidence', {}).values() for identifier in entry.get('ids', [])]
                        dim = pdf.dimensions(1)
                        boxes = [[float(r['x']) * dim['width'], float(r['y']) * dim['height'],
                                  (float(r['x']) + float(r['w'])) * dim['width'], (float(r['y']) + float(r['h'])) * dim['height']]
                                 for tx in candidate.get('transactions', [])[:20]
                                 for r in tx.get('source_rects', []) if r['page'] == 1]
                        overlay = pdf.render(1, word_ids=ids[:150], boxes=boxes[:100])
                        (directory / 'overlay.png').write_bytes(base64.b64decode(overlay['image_base64']))
                    except Exception as exc:
                        row['diagnostic_error'] = f'{type(exc).__name__}: {str(exc)[:160]}'
                except BudgetStop as exc:
                    row.update(status='not_run_budget', reason=str(exc))
                except Exception as exc:
                    row.update(status='error', reason=f'{type(exc).__name__}: {str(exc)[:300]}')
                finally:
                    try:
                        gold, audit = load_gold(item)
                        row['score'] = score_result(candidate, gold, audit)
                    except Exception as exc:
                        row['score'] = {'status': 'unscored', 'exact': None, 'reason': str(exc)[:160]}
                    if pdf:
                        pdf.close()
                    charges = budget.records()[before:] if budget else []
                    authorization = getattr(args, 'hold_unknown_authorization', None)
                    if authorization:
                        for charge in charges:
                            if charge['state'] in ('reserved', 'unknown'):
                                budget.hold_unknown(charge['id'], authorization=authorization)
                        charges = budget.records()[before:] if budget else []
                    row.update(elapsed_seconds=round(time.monotonic() - started, 4), rows=len(candidate.get('transactions', [])),
                               cost_inr=charged(charges), requests=len(charges),
                               summary_cost_inr=charged([v for v in charges if v['stage'].endswith(':summary')]))
                    row.setdefault('score', {'status': 'unscored', 'exact': None})
                    row['end_to_end'] = end_to_end_result(row, candidate, charges)
                    write_json(directory / 'result.json', {'result': row, 'candidate': candidate})
                    results.append(row)
                    report(root, results, budget.records() if budget else [])
                    print(dumps({key: row[key] for key in ('arm', 'id', 'status', 'rows', 'cost_inr')}), flush=True)
    finally:
        report(root, results, budget.records() if budget else [])


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build')
    build.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    build.add_argument('--image', default=IMAGE)
    inv = commands.add_parser('inventory')
    inv.add_argument('--root', type=Path, action='append')
    inv.add_argument('--metadata', type=Path, action='append')
    inv.add_argument('--output', type=Path, default=DEFAULT_OUTPUT / 'inventory.json')
    selection = commands.add_parser('select')
    selection.add_argument('manifest', type=Path)
    selection.add_argument('--limit', type=int, default=30)
    selection.add_argument('--output', type=Path, default=DEFAULT_OUTPUT / 'selection.json')
    gold = commands.add_parser('gold-template')
    gold.add_argument('manifest', type=Path)
    gold.add_argument('--id', required=True)
    gold.add_argument('--output', required=True, type=Path)
    binding = commands.add_parser('bind-gold')
    binding.add_argument('manifest', type=Path)
    binding.add_argument('--id', required=True)
    binding.add_argument('--reference', required=True, type=Path)
    binding.add_argument('--output', required=True, type=Path)
    execution = commands.add_parser('run')
    execution.add_argument('manifest', type=Path)
    execution.add_argument('--output', required=True, type=Path)
    execution.add_argument('--arms', nargs='+', choices=list('ABCD'), default=['A'])
    execution.add_argument('--mode', choices=['compare', 'learn', 'reuse'], default='compare')
    execution.add_argument('--registry', type=Path)
    execution.add_argument('--resume-from', type=Path, help='Retain completed paid attempts and resume interrupted cases in a new output directory')
    execution.add_argument('--image', default=IMAGE)
    execution.add_argument('--model', default=MODEL)
    execution.add_argument('--provider', default=PROVIDER)
    execution.add_argument('--budget-inr', type=Decimal, default=Decimal(500))
    execution.add_argument('--usd-inr', type=Decimal, default=Decimal(100), help='Conservative frozen INR/USD rate; another 10%% reserve applies')
    execution.add_argument('--budget-ledger', type=Path)
    execution.add_argument('--repeats', action='store_true')
    execution.add_argument('--hold-unknown-authorization', help='Explicit user approval to retain full unknown-cost reservations after interrupted cases')
    args = parser.parse_args()
    if args.command == 'build':
        print(build_image(args.output, args.image))
    elif args.command == 'inventory':
        value = inventory(args.root or [ROOT], args.metadata or default_manifests(),
                          previous=ROOT / 'var/statement-audits/2026-10-01/all-pdfs.csv')
        write_json(args.output, value)
        print(dumps({k: value[k] for k in ('files', 'unique_pdfs')}))
    elif args.command == 'select':
        value = select(read_json(args.manifest), args.limit)
        write_json(args.output, value)
        print(dumps({'selected': len(value['records']), 'output': str(args.output)}))
    elif args.command == 'gold-template':
        item = next(item for item in read_json(args.manifest)['records'] if item['id'] == args.id)
        make_gold_template(item, args.output)
    elif args.command == 'bind-gold':
        write_json(args.output, attach_gold(args.manifest, args.id, args.reference))
    else:
        asyncio.run(run(args))


if __name__ == '__main__':
    main()
