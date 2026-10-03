"""Bounded local attempts. One complete, validated interpretation or AI fallback."""
import argparse
import asyncio
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import sys
import time
import unicodedata

from accounting.local_contract import _valid_local_candidate

STRATEGIES = ('existing', 'text-tables', 'header-geometry', 'pymupdf')
UNSUPPORTED = frozenset(('unsupported_multiple_accounts', 'unsupported_currency', 'unsupported_credit_card'))


def decode_candidate(stdout):
    candidate = json.loads(stdout, parse_float=Decimal)
    if (not isinstance(candidate, dict) or type(candidate.get('accepted')) is not bool
            or not isinstance(candidate.get('reasons'), list)
            or any(not isinstance(reason, str) for reason in candidate['reasons'])
            or not isinstance(candidate.get('summary', {}), dict)
            or not isinstance(candidate.get('transactions', []), list)):
        raise ValueError('Invalid local result')
    for row in [*candidate.get('transactions', []), *candidate.get('source_activities', [])]:
        for field in ('amount', 'balance'):
            if row[field] is not None:
                row[field] = Decimal(str(row[field]))
                if not row[field].is_finite():
                    raise ValueError('Nonfinite value')
    for key in ('opening_balance', 'closing_balance', 'total_debits', 'total_credits'):
        if candidate.get('summary', {}).get(key) is not None:
            candidate['summary'][key] = Decimal(str(candidate['summary'][key]))
            if not candidate['summary'][key].is_finite():
                raise ValueError('Nonfinite summary')
    if candidate['accepted'] and not _valid_local_candidate(candidate):
        raise ValueError('Invalid accepted candidate')
    return candidate


def _text(value):
    return ' '.join(unicodedata.normalize('NFC', value or '').split())


def candidate_identity(candidate):
    """Do not erase punctuation, reference digits, duplicates or source ordering."""
    rows = tuple((row['date'], row['direction'], row['amount'], row['balance'],
                  _text(row['description']), _text(row.get('reference_number')),
                  row['page_number'], tuple(sorted({r['page'] for r in row['source_rects']})),
                  tuple(sorted((key, _text(str(value))) for key, value in row.get('source_reversal', {}).items())))
                 for row in candidate['transactions'])
    meta = tuple(sorted((key, _text(value)) for key, value in candidate['meta'].items()
                        if isinstance(value, str) or value is None))
    return rows, meta, candidate['summary']


async def _run_attempt(file_path, strategy, timeout, *, allow_ocr=False, trace_dir=None, hints_path=None, config_path=None):
    command = [sys.executable, '-m', 'accounting.local_statement', str(file_path),
               '--strategy', strategy, '--ocr' if allow_ocr else '--no-ocr']
    if trace_dir is not None:
        command += ['--trace-dir', str(trace_dir)]
    if hints_path is not None:
        command += ['--hints-file', str(hints_path)]
    if config_path is not None:
        command += ['--config-file', str(config_path)]
    if strategy == 'config-evidence':
        command = [sys.executable, '-m', 'accounting.statement_config', str(file_path)]
    if strategy == 'evidence':
        command = [sys.executable, '-m', 'accounting.statement_hints', str(file_path)]
    environment = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL', 'TMPDIR') if key in os.environ}
    environment['PYTHON_DOTENV_DISABLED'] = '1'
    if trace_dir is not None:
        environment.update({key: value for key, value in os.environ.items() if key.startswith('EXTRACTION_DIAGNOSTICS_')})
    try:
        worker = await asyncio.create_subprocess_exec(
            *command, cwd=str(Path(__file__).resolve().parents[1]), env=environment,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return {'accepted': False, 'reasons': ['local_worker_unavailable']}
    try:
        async with asyncio.timeout(timeout):
            stdout, _ = await worker.communicate()
        if worker.returncode != 0:
            return {'accepted': False, 'reasons': ['local_worker_failed']}
        return json.loads(stdout) if strategy in ('evidence', 'config-evidence') else decode_candidate(stdout)
    except TimeoutError:
        return {'accepted': False, 'reasons': ['local_timeout']}
    except (ValueError, KeyError, TypeError, InvalidOperation):
        return {'accepted': False, 'reasons': ['invalid_local_result']}
    finally:
        if worker.returncode is None:
            try:
                worker.kill()
            except ProcessLookupError:
                pass
        await worker.wait()


async def extract_local_candidates(file_path, *, trace_root=None, timeout=180,
                                   attempt_timeout=60, allow_ocr=False, on_attempt=None, slm_url=None):
    attempts, accepted, failures = [], [], []
    spent = 0.0
    terminal = None
    for number, strategy in enumerate(STRATEGIES, 1):
        name = f'{number:02d}-{strategy}'
        if terminal is not None or spent >= timeout:
            attempts.append({'strategy': strategy, 'status': 'skipped', 'elapsed_seconds': 0,
                             'reasons': ['earlier_terminal_result' if terminal is not None else 'local_budget_exhausted']})
            continue
        trace_dir = Path(trace_root) / name if trace_root else None
        started = time.monotonic()
        try:
            candidate = await _run_attempt(file_path, strategy, min(attempt_timeout, timeout - spent),
                                           allow_ocr=allow_ocr, trace_dir=trace_dir)
        except asyncio.CancelledError:
            if on_attempt:
                await on_attempt(name, {'accepted': False, 'reasons': ['local_cancelled']}, 'cancelled', time.monotonic() - started)
            raise
        elapsed = time.monotonic() - started
        spent += elapsed
        status = 'accepted' if candidate.get('accepted') else 'rejected'
        attempts.append({'strategy': strategy, 'status': status, 'elapsed_seconds': round(elapsed, 4),
                         'reasons': candidate.get('reasons', [])})
        if on_attempt:
            # Rendering has its own budget; it must not consume parser time.
            await on_attempt(name, candidate, status, elapsed)
        reasons = candidate.get('reasons', [])
        if candidate.get('unsupported') and UNSUPPORTED.intersection(reasons):
            terminal = candidate
        elif 'needs_ocr' in reasons:
            terminal = candidate
        elif _valid_local_candidate(candidate, for_review=True):
            candidate['review_required'] = True
            terminal = candidate
        elif candidate.get('accepted'):
            accepted.append((strategy, candidate))
            if strategy == 'existing':
                terminal = candidate
        else:
            failures.append(candidate)
    if terminal is not None:
        result = terminal
    elif accepted:
        identity = candidate_identity(accepted[0][1])
        if any(candidate_identity(candidate) != identity for _, candidate in accepted[1:]):
            result = {'accepted': False, 'reasons': ['conflicting_local_candidates']}
        else:
            result = accepted[0][1]
    else:
        result = dict(failures[0]) if failures else {'accepted': False, 'reasons': ['local_budget_exhausted']}
    result['attempts'] = attempts
    result['local_elapsed_seconds'] = round(spent, 4)
    if result.get('accepted'):
        result['selected_strategy'] = next(strategy for strategy, candidate in accepted if candidate is result)
    if slm_url is not None and not result.get('accepted') and not result.get('review_required'):
        from accounting.local_slm import assist_candidate
        result = await assist_candidate(file_path, result, slm_url, trace_root=trace_root, on_attempt=on_attempt)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('path')
    parser.add_argument('--timeout', type=float, default=180)
    parser.add_argument('--attempt-timeout', type=float, default=60)
    parser.add_argument('--trace-root')
    parser.add_argument('--slm-url')
    args = parser.parse_args()
    result = asyncio.run(extract_local_candidates(args.path, timeout=args.timeout,
                         attempt_timeout=args.attempt_timeout, trace_root=args.trace_root, slm_url=args.slm_url))
    print(json.dumps(result, default=str))


if __name__ == '__main__':
    main()
