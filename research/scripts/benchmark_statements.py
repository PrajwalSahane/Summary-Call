"""Acquire and measure public statement fixtures without provider calls.

The cache is deliberately outside the repository.  Acquisition is resumable,
bounded, and records SHA-256 after each successful file; parsing delegates to
the layered ``accounting.local_recovery`` worker.  ``--single-strategy`` retains
the existing-reader path for frozen baseline comparisons.
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import signal
import threading
import sys
import time
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SOURCE_MANIFEST = ROOT / "scripts" / "fixtures" / "public_statement_sources.json"
CACHE = Path("/tmp/accounting-statement-corpus")
REVISION = "e921370fcd61cdeeb25a55fa34e476dfabf18be8"
AYONPAL_REVISION = "c781b5fd41126dedc124dd9e5bc80016038bea5b"
BANKSTATEMENTLY_REVISION = "dd6803b3e9e4d827a54ebbdbb3bee801dade5547"
MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
AGAMI_FAMILIES = ("Digital_Type1", "Digital_Type2", "Scanned_Type1", "Scanned_Type2")
AYONPAL = (
    "astra-premier-checking-jan-2026.pdf",
    "meridian-salary-account-feb-2026.pdf",
    "northstar-business-current-mar-2026.pdf",
)
BANKSTATEMENTLY = tuple(f"bsb-{n:03d}" for n in range(1, 6))


def _source_url(repo: str, path: str, revision: str = "main") -> str:
    return f"https://raw.githubusercontent.com/{repo}/{revision}/{path}"


def _agami_url(path: str) -> str:
    return f"https://huggingface.co/datasets/AgamiAI/Indian-Bank-Statements/resolve/{REVISION}/{path}?download=true"


def records() -> list[dict]:
    result = []
    for family in AGAMI_FAMILIES:
        source_family = f"Agami_Type{family[-1]}"
        for n in range(1, 101):
            ident = f"{n:05d}"
            stem = f"agami/train/India_Bank_Statement_{family}"
            base = f"train/India_Bank_Statement_{family}/{ident}"
            result.append(_record(f"agami-{family}-{ident}", Path(stem) / f"{ident}.pdf", source_family,
                                  f"agami:Type{family[-1]}:{ident}", "ai" if family.startswith("Scanned") else "local",
                                  _agami_url(f"{base}.pdf"), str(Path(stem) / f"{ident}.json"), base + ".json"))
    for name in AYONPAL:
        stem = Path("ayonpal/samples/pdfs") / name
        item = _record(f"ayonpal-{name[:-4]}", stem, "AyonPal_" + name.split("-")[0], f"ayonpal:{name}", "probe",
                       _source_url("AyonPal/bank-statement-pdf-parser", f"samples/pdfs/{name}", AYONPAL_REVISION), None, None)
        item["split"] = "holdout"
        result.append(item)
    for ident in BANKSTATEMENTLY:
        stem = Path("bankstatemently/datasets/basic") / ident / f"{ident}-statement.pdf"
        item = _record(f"bankstatemently-{ident}", stem, "Bankstatemently_" + ident, f"bankstatemently:{ident}", "probe",
                       _source_url("bankstatemently/bank-statement-parsing-benchmark", f"datasets/basic/{ident}/{ident}-statement.pdf", BANKSTATEMENTLY_REVISION), None, None)
        item["split"] = "holdout"
        result.append(item)
    agami_groups = {item['statement_group'] for item in result if item['source'] == 'agami' and not item['statement_group'].endswith(':00001')}
    frozen_groups = set(sorted(agami_groups, key=lambda group: hashlib.sha256(group.encode()).hexdigest())[:40])
    for item in result:
        if item['source'] == 'agami':
            item['split'] = 'holdout' if item['statement_group'] in frozen_groups else 'dev'
    labels_path = ROOT / 'scripts' / 'fixtures' / 'independent_statement_labels.json'
    if labels_path.exists():
        labels = _gold(labels_path)['cases']
        for item in result:
            match = next((label for label in labels if Path(label['path']).name == Path(item['path']).name), None)
            if match:
                item['expected_route'] = match['expected_route']
                item['expectation_reason'] = match.get('route_reasons')
                item['sha256'] = match['sha256']
                item['gold'] = {'rows': match.get('transactions', []), 'meta': {key: match[key] for key in ('bank_name', 'account_number') if key in match}}
                if item['expected_route'] == 'reject':
                    item['purpose'] = 'routing'
    return result


def _record(ident: str, path: Path, family: str, group: str, expected: str, url: str,
            gold_path: str | None, gold_url_path: str | None) -> dict:
    number = int(hashlib.sha256(group.encode()).hexdigest()[:8], 16)
    return {"id": ident, "path": str(CACHE / path), "source": family.split("_")[0].lower(), "family": family,
            "statement_group": group, "split": "dev" if group.endswith(":00001") else "holdout" if number % 5 == 0 else "dev",
            "expected_route": expected, "gold_path": str(CACHE / gold_path) if gold_path else None,
            "url": url, "gold_url": (_agami_url(gold_url_path) if gold_url_path else None)}


def _load_records() -> list[dict]:
    return records()


def _manifest_records(paths: list[Path]) -> list[dict]:
    result = []
    for manifest in paths:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        cases = payload if isinstance(payload, list) else payload.get("cases", payload.get("records", []))
        for item in cases:
            item = dict(item)
            item["path"] = str((manifest.parent / item["path"]).resolve())
            if item.get("gold_path"):
                item["gold_path"] = str((manifest.parent / item["gold_path"]).resolve())
            result.append(item)
    return result


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(item: dict, *, root: Path = CACHE, max_pdf_bytes: int = MAX_PDF_BYTES, budget=None) -> dict:
    destination = Path(item["path"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")
    existing = partial.stat().st_size if partial.exists() else 0
    request = Request(item["url"], headers={"Range": f"bytes={existing}-"} if existing else {})
    response = None
    try:
        response = urlopen(request, timeout=60)
    except HTTPError as exc:
        if existing and exc.code == 416:
            # A 416 is resumable only when the server tells us the total and
            # the partial is exactly that size.  Never promote an arbitrary
            # partial merely because the server rejected the range.
            content_range = exc.headers.get("Content-Range", "")
            match = re.fullmatch(r"bytes \*/(\d+)", content_range.strip())
            total = int(match.group(1)) if match else None
            if total != existing:
                return {"id": item["id"], "status": "incomplete_range", "bytes": existing}
        else:
            return {"id": item["id"], "status": "error", "error": f"HTTP {exc.code}"}
    except URLError as exc:
        return {"id": item["id"], "status": "error", "error": str(exc.reason)}
    try:
        append = bool(existing and response is not None and response.status == 206)
        headers = getattr(response, "headers", {}) if response is not None else {}
        if response is not None and response.status == 206 and not existing:
            return {"id": item["id"], "status": "unexpected_partial_response"}
        if append:
            content_range = headers.get("Content-Range", "")
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", content_range.strip())
            if not match or int(match.group(1)) != existing:
                return {"id": item["id"], "status": "range_mismatch", "bytes": existing}
            if match.group(3) == "*":
                return {"id": item["id"], "status": "unverified_range_total", "bytes": existing}
        if not append:
            existing = 0
        content_length = headers.get("Content-Length") if response is not None else None
        try:
            expected_total = existing + int(content_length) if content_length is not None else None
            if append:
                expected_total = int(match.group(3))
        except ValueError:
            expected_total = None
        if destination.suffix.lower() == ".pdf" and expected_total is not None and expected_total > max_pdf_bytes:
            partial.unlink(missing_ok=True)
            return {"id": item["id"], "status": "oversize", "bytes": expected_total}
        total = existing
        mode = "ab" if append else "wb"
        if response is not None:
            with partial.open(mode) as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if destination.suffix.lower() == ".pdf" and total > max_pdf_bytes:
                        partial.unlink(missing_ok=True)
                        return {"id": item["id"], "status": "oversize", "bytes": total}
                    if budget is not None:
                        with budget['lock']:
                            if budget['used'] + len(chunk) > MAX_TOTAL_BYTES:
                                return {'id': item['id'], 'status': 'budget_exceeded', 'bytes': total - len(chunk)}
                            budget['used'] += len(chunk)
                    handle.write(chunk)
        if expected_total is not None and total != expected_total:
            return {"id": item["id"], "status": "incomplete_download", "bytes": total, "expected_bytes": expected_total}
    finally:
        if response is not None:
            response.close()
    if not partial.exists():
        return {"id": item["id"], "status": "error", "error": "missing download"}
    if destination.suffix.lower() == ".pdf" and partial.stat().st_size > max_pdf_bytes:
        size = partial.stat().st_size
        partial.unlink(missing_ok=True)
        return {"id": item["id"], "status": "oversize", "bytes": size}
    if destination.suffix.lower() == ".pdf":
        with partial.open("rb") as handle:
            data = handle.read()
            if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
                size = len(data)
                partial.unlink(missing_ok=True)
                return {"id": item["id"], "status": "invalid_pdf", "bytes": size}
    os.replace(partial, destination)
    return {"id": item["id"], "status": "downloaded", "bytes": destination.stat().st_size, "sha256": _sha256(destination), "path": str(destination)}


def download_all(items: list[dict], workers: int = 4) -> list[dict]:
    CACHE.mkdir(parents=True, exist_ok=True)
    known = sum(p.stat().st_size for p in CACHE.rglob("*") if p.is_file())
    if known > MAX_TOTAL_BYTES:
        raise SystemExit("cache already exceeds 2 GiB")
    jobs = list(items)
    for item in items:
        if item.get("gold_path") and item.get("gold_url"):
            jobs.append({**item, "id": f"{item['id']}-gold", "path": item["gold_path"], "url": item["gold_url"]})
    todo = [item for item in jobs if not Path(item["path"]).exists()]
    budget = {'used': known, 'lock': threading.Lock()}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as pool:
        results = list(pool.map(lambda item: _download(item, budget=budget), todo))
    checksums = {item["id"]: {"path": item["path"], "sha256": _sha256(Path(item["path"]))}
                 for item in jobs if Path(item["path"]).exists()}
    (CACHE / "checksums.json").write_text(json.dumps({"revision": REVISION,
        "revisions": {"agami": REVISION, "ayonpal": AYONPAL_REVISION, "bankstatemently": BANKSTATEMENTLY_REVISION},
        "files": checksums}, indent=2) + "\n", encoding="utf-8")
    used = sum(p.stat().st_size for p in CACHE.rglob("*") if p.is_file())
    if used > MAX_TOTAL_BYTES:
        raise SystemExit(f"cache exceeds 2 GiB after download: {used}")
    return results


def _gold(path):
    return json.loads(Path(path).read_text(encoding='utf-8'), parse_float=Decimal)


def inventory(items):
    import fitz
    sources = {source['id']: source for source in _gold(SOURCE_MANIFEST)['sources']}
    enriched = []
    for original in items:
        item = dict(original)
        path = Path(item['path'])
        provenance = sources.get(item.get('source'), {})
        item.setdefault('license', provenance.get('license', 'Private; authorized testing only' if item.get('source') == 'private' else 'Project-generated fixture'))
        item.setdefault('source_revision', provenance.get('revision'))
        item['available'] = path.is_file()
        if item['available']:
            observed_hash = _sha256(path)
            if item.get('sha256') and item['sha256'] != observed_hash:
                raise ValueError('Corpus hash changed: ' + item['id'])
            item['sha256'] = observed_hash
            item['bytes'] = path.stat().st_size
            try:
                with fitz.open(path) as doc:
                    text_pages = sum(bool(p.get_text().strip()) for p in doc)
                    item['page_count'] = len(doc)
                    item['classification'] = 'digital' if text_pages == len(doc) else 'scanned' if not text_pages else 'mixed'
            except Exception as exc:
                item['classification'] = 'unreadable'
                item['inventory_error'] = type(exc).__name__
        item['labelled'] = bool(item.get('gold') or (item.get('gold_path') and Path(item['gold_path']).is_file()))
        item.setdefault('purpose', 'routing' if item.get('classification') in ('scanned', 'mixed') else 'extraction')
        if item['labelled'] and item.get('source') == 'agami' and item['purpose'] == 'extraction':
            from scripts.statement_scoring import score
            audit = score({'transactions': []}, _gold(item['gold_path']))
            item['source_label_defects'] = audit.get('label_defects', [])
            if item['source_label_defects']:
                item['expected_route'] = 'ai'
                item['expectation_reason'] = 'Independent source-label arithmetic or zero-amount defect'
        enriched.append(item)
    available = [r for r in enriched if r['available']]
    return {'records': enriched, 'summary': {'expected': len(items), 'present': len(available),
            'unique_pdf_sha': len({r['sha256'] for r in available}),
            'families': len({r['family'] for r in available}),
            'statement_groups': len({r['statement_group'] for r in available}),
            'bytes': sum(r['bytes'] for r in available), 'unavailable': [r['id'] for r in enriched if not r['available']]}}


def _private_records(inventory_path):
    from datetime import datetime
    inventory_path = Path(inventory_path)
    directory = CACHE / 'private-labels'
    directory.mkdir(parents=True, exist_ok=True)
    result = []
    for item in _gold(inventory_path):
        reference = inventory_path.parent / 'full' / (item['id'] + '-pymupdf-coordinates.json')
        gold_path = directory / (item['id'] + '.json')
        rows = []
        if reference.exists():
            for table in _gold(reference)['tables']:
                for source_row in table['cells'][1:]:
                    raw_date = source_row[0]
                    for fmt in ('%d/%m/%Y', '%d.%m.%Y', '%d-%m-%Y', '%d/%m/%y', '%d-%m-%y', '%d %b %Y', '%d-%b-%Y', '%d-%b-%y', '%d %b %y'):
                        try:
                            date = datetime.strptime(raw_date, fmt).strftime('%d/%m/%Y')
                            break
                        except ValueError:
                            continue
                    else:
                        raise ValueError('Unrecognized independent reference date')
                    values = []
                    for value in source_row[1:]:
                        text = str(value).strip().replace(',', '')
                        values.append(Decimal(0) if text in ('', '-', '—') else -Decimal(text[:-3]) if text.endswith(' DR') else Decimal(text[:-3]) if text.endswith(' CR') else Decimal(text))
                    debit, credit, balance = values
                    rows.append({'date': date, 'amount': credit or debit, 'direction': 'Deposit' if credit else 'Withdrawal', 'balance': balance})
            gold_path.write_text(json.dumps({'rows': rows}, default=str, indent=2) + '\n')
        result.append({'id': item['id'], 'path': item['path'], 'sha256': item.get('sha256'), 'source': 'private',
                       'family': 'private-' + item['id'], 'statement_group': 'private-' + item['id'], 'split': 'baseline',
                       'expected_route': 'local' if reference.exists() else 'ai', 'gold_path': str(gold_path) if rows else None})
    return result

def _worker(item, timeout, *, debug=False, attempt_timeout=60, trace_root=None,
            single_strategy=None, parser_root=None, slm_url=None):
    started = time.monotonic()
    worker_root = Path(parser_root) if parser_root else ROOT
    if single_strategy:
        command = [sys.executable, '-m', 'accounting.local_statement', '--no-ocr']
        # The frozen checkout predates selectable strategies and defaults to
        # the existing reader; current workers accept the explicit strategy.
        if parser_root is None or worker_root == ROOT:
            command += ['--strategy', single_strategy]
        command.append(item['path'])
        if debug:
            command.append('--debug')
    else:
        command = [sys.executable, '-m', 'accounting.local_recovery', item['path'],
                   '--timeout', str(timeout), '--attempt-timeout', str(attempt_timeout)]
        if trace_root:
            command += ['--trace-root', str(trace_root)]
        if slm_url:
            command += ['--slm-url', slm_url]
    command = ['/usr/bin/time', '-f', '__BENCH_RSS_KB=%M', *command]
    # The worker is local-only; provider and database credentials are never inherited.
    environment = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL') if key in os.environ}
    environment['PYTHON_DOTENV_DISABLED'] = '1'
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               cwd=worker_root, env=environment, start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=timeout + (155 if slm_url else 0))
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        stdout, stderr = process.communicate()
        result = {'accepted': False, 'reasons': ['worker_timeout'], 'transactions': []}
    else:
        try:
            result = json.loads(stdout)
        except json.JSONDecodeError:
            result = {'accepted': False, 'reasons': ['worker_invalid_json'], 'transactions': []}
    rss = re.search(r'__BENCH_RSS_KB=(\d+)', stderr)
    result['elapsed_ms'] = round((time.monotonic() - started) * 1000, 2)
    result['worker_rss_kb'] = int(rss[1]) if rss else None
    result['exit_code'] = process.returncode
    return result


def _evaluate(item, timeout, *, attempt_timeout=60, trace_root=None,
              single_strategy=None, parser_root=None, slm_url=None):
    from scripts.statement_scoring import score
    if not item.get('available', Path(item['path']).is_file()):
        return {**item, 'actual_route': 'unavailable', 'accepted': False, 'reasons': ['source_unavailable']}
    result = _worker(item, timeout, attempt_timeout=attempt_timeout, trace_root=trace_root,
                     single_strategy=single_strategy, parser_root=parser_root, slm_url=slm_url)
    result.update({key: item.get(key) for key in ('id', 'path', 'sha256', 'source', 'family', 'statement_group',
                                                 'split', 'expected_route', 'purpose', 'source_label_defects', 'license', 'source_revision')})
    result['actual_route'] = 'local' if result.get('accepted') else 'reject' if result.get('unsupported') else 'ai'
    result['extraction_method'] = 'local_slm' if result.get('selected_strategy') == 'local_slm' else result['actual_route']
    gold = item.get('gold') or (_gold(item['gold_path']) if item.get('gold_path') and Path(item['gold_path']).is_file() else None)
    if gold and item.get('purpose') != 'routing':
        result['score'] = score(result, gold)
    result['wrong_route'] = item.get('expected_route') not in (result['actual_route'], 'probe', None)
    result['wrong_accepted'] = bool(result.get('accepted') and (result['wrong_route'] or result.get('score', {}).get('known_incorrect', False)))
    return result


def summarize(results):
    from collections import Counter
    summary = {'documents': len(results), 'routes': dict(Counter(r['actual_route'] for r in results)),
               'extraction_methods': dict(Counter(r.get('extraction_method', r['actual_route']) for r in results)),
               'wrong_route_ids': [r['id'] for r in results if r.get('wrong_route')],
               'incorrect_accepted_ids': [r['id'] for r in results if r.get('wrong_accepted')],
               'accepted_unlabelled_ids': [r['id'] for r in results if r.get('accepted') and not r.get('score', {}).get('scorable')],
               'by_source': {}, 'by_family': {}, 'by_split': {}, 'reasons': dict(Counter(reason for r in results for reason in r.get('reasons', [])))}
    for field in ('source', 'family', 'split'):
        for value in sorted({r.get(field) or 'unknown' for r in results}):
            group = [r for r in results if (r.get(field) or 'unknown') == value]
            summary['by_' + field][value] = {'documents': len(group), 'routes': dict(Counter(r['actual_route'] for r in group)),
                                             'incorrect_accepted': sum(bool(r.get('wrong_accepted')) for r in group)}
    return summary


def run(items, output, timeout=180, workers=2, *, attempt_timeout=60, trace_root=None,
        single_strategy=None, parser_root=None, slm_url=None):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, 4))) as pool, output.open('w') as handle:
        for result in pool.map(lambda item: _evaluate(item, timeout, attempt_timeout=attempt_timeout,
                                                       trace_root=trace_root, single_strategy=single_strategy,
                                                       parser_root=parser_root, slm_url=slm_url), items):
            handle.write(json.dumps(result, default=str) + '\n')
            handle.flush()
            results.append(result)
    summary = summarize(results)
    output.with_suffix('.summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps({'output': str(output), **summary}))
    return summary


async def _debug_recovery(path, output, timeout, attempt_timeout, slm_url=None):
    """Run recovery in-process while rendering evidence in bounded workers."""
    from accounting import extraction_diagnostics as diagnostics
    from accounting.local_recovery import extract_local_candidates

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    os.environ['DOCS_DIR'] = str(output)
    bundle = diagnostics.create_bundle(path, None, 0)
    if bundle:
        # The renderer owns source/attempt capture and its independent 120s
        # budget.  Keep traces beside each attempt so the viewer can consume
        # the words/events emitted by the parser worker.
        await diagnostics.run_render('capture_source', bundle, path)

    async def on_attempt(name, candidate, status, elapsed):
        if bundle:
            await diagnostics.run_render('finish_attempt', bundle, name, candidate, status, elapsed)

    started = time.monotonic()
    result = await extract_local_candidates(
        path, trace_root=bundle / 'attempts' if bundle else None,
        timeout=timeout, attempt_timeout=attempt_timeout, allow_ocr=False,
        on_attempt=on_attempt, slm_url=slm_url)
    result['elapsed_ms'] = round((time.monotonic() - started) * 1000, 2)
    result['worker_rss_kb'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if bundle:
        diagnostics.record_recovery(bundle, result)
        route = 'local' if result.get('accepted') else 'reject' if result.get('unsupported') else 'ai'
        if result.get('selected_strategy') == 'local_slm':
            route = 'local_slm'
        diagnostics.finish_bundle(bundle, route, reason=';'.join(result.get('reasons', [])))
        result['diagnostics_bundle'] = str(bundle)
    return result


def debug_document(path, output, pages, timeout, *, attempt_timeout=60, single_strategy=None,
                   parser_root=None, slm_url=None):
    import fitz
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if single_strategy or parser_root:
        result = _worker({'path': str(path)}, timeout, debug=True, attempt_timeout=attempt_timeout,
                         single_strategy=single_strategy, parser_root=parser_root)
    else:
        result = asyncio.run(_debug_recovery(str(path), output, timeout, attempt_timeout, slm_url))
    (output / 'candidate.json').write_text(json.dumps(result, indent=2, default=str) + '\n')
    with fitz.open(path) as doc:
        for number in pages or [1]:
            if not 1 <= number <= len(doc):
                raise ValueError('Debug page outside document')
            page = doc[number - 1]
            # Rectangles are normalized to the original displayed page.
            for entry in result.get('trace', []):
                if entry.get('page') != number or entry.get('kind') != 'table':
                    continue
                rect = entry['rect']
                displayed = fitz.Rect(float(rect['x']) * page.rect.width, float(rect['y']) * page.rect.height,
                                      (float(rect['x']) + float(rect['w'])) * page.rect.width,
                                      (float(rect['y']) + float(rect['h'])) * page.rect.height)
                page.draw_rect(displayed * page.derotation_matrix, color=(.9, .5, .1), width=1)
            rects = [rect for row in result.get('transactions', []) for rect in row.get('source_rects', []) if rect['page'] == number]
            for rect in rects:
                displayed = fitz.Rect(float(rect['x']) * page.rect.width, float(rect['y']) * page.rect.height,
                                      (float(rect['x']) + float(rect['w'])) * page.rect.width,
                                      (float(rect['y']) + float(rect['h'])) * page.rect.height)
                page.draw_rect(displayed * page.derotation_matrix, color=(.2, .4, .9), width=.6)
            page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False).save(output / f'page-{number:03d}.png')
    print(json.dumps({'output': str(output), 'accepted': result.get('accepted'), 'reasons': result.get('reasons')}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('inventory', 'download', 'run', 'score', 'debug'))
    parser.add_argument('--manifest', type=Path, action='append', default=[])
    parser.add_argument('--public', action='store_true', help='include public sources alongside manifests')
    parser.add_argument('--private-inventory', type=Path, help='authorized private inventory with independent full/ financial references')
    parser.add_argument('--path', type=Path)
    parser.add_argument('--gold', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--id')
    parser.add_argument('--split', choices=('dev', 'holdout', 'baseline'))
    parser.add_argument('--family')
    parser.add_argument('--limit', type=int)
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--timeout', type=float, default=180)
    parser.add_argument('--attempt-timeout', type=float, default=60)
    parser.add_argument('--trace-root', type=Path)
    parser.add_argument('--slm-url', help='Explicit local-model benchmark; external providers are never called')
    parser.add_argument('--single-strategy', choices=('existing', 'text-tables', 'header-geometry', 'pymupdf'),
                        help='run one local parser strategy instead of the layered recovery coordinator')
    parser.add_argument('--parser-root', type=Path,
                        help='worker checkout; useful for frozen baseline comparisons')
    parser.add_argument('--page', type=int, action='append', default=[])
    args = parser.parse_args()
    items = records() if args.public or not (args.manifest or args.private_inventory) else []
    items += _manifest_records(args.manifest)
    if args.private_inventory:
        items += _private_records(args.private_inventory)
    if args.id:
        items = [item for item in items if item['id'] == args.id]
    if args.split:
        items = [item for item in items if item.get('split') == args.split]
    if args.family:
        items = [item for item in items if item.get('family') == args.family]
    if args.limit is not None:
        items = items[:max(0, args.limit)]
    if args.command == 'download':
        print(json.dumps(download_all(items, args.workers), indent=2))
    elif args.command == 'inventory':
        payload = inventory(items)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(payload, default=str, indent=2) + '\n')
            print(json.dumps(payload['summary']))
        else:
            print(json.dumps(payload, default=str, indent=2))
    elif args.command == 'run':
        run(inventory(items)['records'], args.output or CACHE / 'results.jsonl', args.timeout, args.workers,
            attempt_timeout=args.attempt_timeout, trace_root=args.trace_root,
            single_strategy=args.single_strategy, parser_root=args.parser_root, slm_url=args.slm_url)
    elif args.command == 'score':
        if not args.path:
            parser.error('score requires --path')
        if args.path.suffix == '.jsonl':
            payload = summarize([json.loads(line) for line in args.path.read_text().splitlines() if line.strip()])
        else:
            from scripts.statement_scoring import score
            if not args.gold:
                parser.error('single-document score requires --gold')
            payload = score(_gold(args.path), _gold(args.gold))
        print(json.dumps(payload, default=str, indent=2))
    elif args.command == 'debug':
        path = args.path or (Path(items[0]['path']) if args.id and items else None)
        if path is None:
            parser.error('debug requires --path or --id')
        debug_document(path, args.output or CACHE / 'debug', args.page, args.timeout,
                       attempt_timeout=args.attempt_timeout, single_strategy=args.single_strategy,
                       parser_root=args.parser_root, slm_url=args.slm_url)


if __name__ == '__main__':
    main()
