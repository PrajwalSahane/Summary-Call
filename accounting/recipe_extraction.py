"""Local transaction extraction with reusable recipes and one bounded summary request."""
import asyncio
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import time

from accounting import layout_guidance
from accounting.imports import ImportProblem
from accounting.local_contract import _valid_local_candidate
from accounting.local_recovery import _run_attempt
from accounting.local_statement import _canonical_summary, _summary_checks
from accounting.statement_guidance import bind_compact, compact_packet
from accounting.statement_hints import merge_metadata, merge_summaries, summary_context
from accounting.statement_recipes import ENGINE_VERSION, RecipeStore, bind_recipe, make_recipe
from settings import get_settings


async def classify(store, evidence, packet, contract, phase, records, *, cache_tag=''):
    config = get_settings()
    model = config.OPENROUTER_MODEL if config.BANK_AI_PROVIDER == 'openrouter' else config.GEMINI_MODEL
    record = {'provider': config.BANK_AI_PROVIDER, 'model': model, 'prompt_version': ENGINE_VERSION,
              'attempts': [], 'status': 'preparing', 'phase': phase}
    records.append(record)
    started = time.monotonic()
    try:
        # Build and bound the request before reserving a paid attempt.
        layout_guidance.request_body(packet, contract, config)
        async def generate():
            async with asyncio.timeout(90):
                response = await layout_guidance.generate_structure(packet, contract, record)
                bound_evidence = evidence if phase == 'summary' else {**evidence, 'summaries': []}
                bind_compact(bound_evidence, packet, response)
                return response
        from accounting.extraction_review import digest
        from accounting.statement_guidance import SUMMARY_PROMPT, COMPACT_PROMPT
        identity = digest([packet, contract.model_json_schema(), SUMMARY_PROMPT if phase == 'summary' else COMPACT_PROMPT])
        response = await store.call(evidence['source_sha256'],
            f'{ENGINE_VERSION}:{config.BANK_AI_PROVIDER}:{model}:{phase}:{identity}:{cache_tag}', generate, record)
        bind_compact(evidence if phase == 'summary' else {**evidence, 'summaries': []}, packet, response)
        record['status'] = 'complete'
        return contract.model_validate(response).model_dump()
    except asyncio.CancelledError:
        record['status'] = 'cancelled'
        raise
    except Exception:
        record['status'] = 'failed'
        raise
    finally:
        record['elapsed_seconds'] = round(time.monotonic() - started, 4)
        layout_guidance.log_record(record)


def attach_summary(candidate, hints):
    """Bind this document's summary without replacing contradictory native evidence."""
    candidate = deepcopy(candidate)
    if not candidate.get('transactions'):
        return candidate
    printed = candidate.get('summary_evidence', {}).get('printed_summary')
    summary = dict(printed or candidate.get('summary', {}))
    summary = {key: Decimal(str(value)) if value is not None and key in (
        'opening_balance', 'closing_balance', 'total_debits', 'total_credits') else value for key, value in summary.items()}
    meta = {**candidate.get('meta', {}), 'summary': summary}
    reasons = set(candidate.get('reasons', [])) - {'running_balance_mismatch', 'printed_summary_mismatch',
                                                   'missing_independent_monetary_check', 'unverified_balance_span'}
    rows = sorted([*candidate['transactions'], *candidate.get('source_activities', [])], key=lambda row: row.get('source_order', 0))
    try:
        merge_metadata(meta, hints)
        merge_summaries(meta, rows, hints)
    except ValueError as exc:
        reasons.add(str(exc))
    if meta.pop('conflicts', []):
        reasons.add('conflicting_statement_metadata')
    summary = meta.pop('summary')
    if meta.get('account_number'):
        reasons.discard('missing_account_number')
    if any(row.get('source_reversal') for row in candidate['transactions']):
        candidate.setdefault('summary_evidence', {}).update(printed_summary=dict(summary), normalization='signed_column_reversals')
        summary = _canonical_summary(rows, summary)
    reasons.update(_summary_checks(rows, summary))
    candidate.update(meta=meta, summary=summary, reasons=sorted(reasons), accepted=not reasons)
    candidate['review_required'] = _valid_local_candidate(candidate, for_review=True)
    return candidate


def complete(candidate):
    return _valid_local_candidate(candidate) or _valid_local_candidate(candidate, for_review=True)


async def assemble(path, hints, budget, trace_root):
    with tempfile.TemporaryDirectory(prefix='statement-recipe-') as directory:
        hint_file = Path(directory) / 'hints.json'
        hint_file.write_text(json.dumps(hints))
        return await _run_attempt(path, 'pymupdf', budget, hints_path=hint_file, trace_dir=trace_root)


def combine(layouts, summary):
    return {**summary, 'layouts': layouts['layouts']}


def reason(exc, default):
    value = str(exc)
    return value if isinstance(exc, ValueError) and value.replace('_', '').isascii() and value.replace('_', '').isalpha() else default


def summary_fields(hints, *, failed=False):
    fields = {name: {'status': 'request_failed' if failed else 'ambiguous' if hints.get('uncertain_fields') else 'not_found', 'evidence': []} for name in (
        'account_number', 'account_holder', 'bank_name', 'branch', 'ifsc', 'currency',
        'statement_start_date', 'statement_end_date', 'opening_balance', 'closing_balance',
        'total_debits', 'total_credits', 'transaction_count', 'debit_count', 'credit_count')}
    for item in [*hints.get('metadata', []), *hints.get('summaries', [])]:
        if item.get('scope', 'document') != 'document':
            continue
        names = ('statement_start_date', 'statement_end_date') if item['field'] == 'period' else (item['field'],)
        for name in names:
            if name in fields:
                fields[name]['status'] = 'found'
                fields[name]['evidence'].append(item)
    return fields


async def extract(path, company, *, pool, trace_root=None, job_id=None):
    budget = get_settings().BANK_LOCAL_TIMEOUT_SECONDS
    evidence = await _run_attempt(path, 'evidence', budget)
    if not evidence.get('source_sha256'):
        raise ImportProblem('This PDF needs a readable digital text layer and one supported account. No paid extraction was attempted.')
    store = RecipeStore(pool, company)
    store.run_id = job_id
    records, blockers = [], []
    summary = {'source_sha256': evidence['source_sha256'], 'layouts': {}, 'summaries': []}
    try:
        summary_evidence = summary_context(evidence)
        packet, contract = compact_packet(summary_evidence, include_layouts=False)
        packet['phase'] = 'summary'
        classified = await classify(store, summary_evidence, packet, contract, 'summary', records)
        summary = bind_compact(summary_evidence, packet, classified)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        blockers.append(reason(exc, 'summary_request_failed'))

    selected = await store.find(evidence)
    if selected:
        layouts = bind_recipe(evidence, selected['recipe'])
        candidate = await assemble(path, combine(layouts, summary), budget, trace_root)
    else:
        candidate = await _run_attempt(path, 'existing', budget, trace_dir=trace_root)
    candidate = attach_summary(candidate, summary)

    if not complete(candidate) and not candidate.get('unsupported') and not blockers:
        try:
            async with store.learning(evidence):
                # Another upload may have finished learning while this document read its pages.
                current = await store.find(evidence)
                if current and (not selected or current['id'] != selected['id']):
                    selected = current
                    candidate = attach_summary(await assemble(path, combine(bind_recipe(evidence, current['recipe']), summary),
                                                              budget, trace_root), summary)
                for attempt in range(1 if selected else 2):
                    if complete(candidate):
                        break
                    packet, contract = compact_packet(evidence, include_documents=False)
                    packet['phase'] = 'recipe'
                    if attempt or selected:
                        packet['repair'] = {'errors': candidate.get('reasons', [])[:16],
                                            'instruction': 'Correct the extraction rules using this source evidence; never alter printed values.'}
                    phase = f'repair-{selected["id"]}' if selected else f'learn-{attempt}'
                    # Metadata and summary are independently bound by the mandatory summary call.
                    layout_evidence = {**evidence, 'summaries': []}
                    try:
                        classified = await classify(store, evidence, packet, contract, phase, records)
                        learned = bind_compact(layout_evidence, packet, classified)
                        proposed = make_recipe(evidence, learned)
                        result = await assemble(path, combine(learned, summary), budget, trace_root)
                        candidate = attach_summary(result, summary)
                    except (ValueError, KeyError, TypeError) as exc:
                        candidate = {**candidate, 'accepted': False,
                                     'reasons': [reason(exc, 'invalid_recipe_response')]}
                        continue
                    if complete(candidate):
                        selected = await store.save(proposed)
                        break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            blockers.append(reason(exc, 'recipe_learning_failed'))

    if not complete(candidate):
        # No partially reconstructed transaction list can enter the posting contract.
        raise ImportProblem('The statement format needs review before extraction can complete. '
                            'The source was not sent for full-document AI extraction.')
    if selected and selected['status'] != 'verified':
        blockers.append('recipe_verification_required')
    stages = []
    for record in records:
        public = layout_guidance.public_record(record)
        public.update(phase=record['phase'], cached=record.get('cached', False))
        stages.append(public)
    tokens = {key: sum(stage['tokens'][key] for stage in stages) if all(stage['tokens'][key] is not None for stage in stages)
              else None for key in ('prompt', 'output', 'thinking')}
    candidate['recipe_extraction'] = {'engine': ENGINE_VERSION, 'source_sha256': evidence['source_sha256'],
        'recipe_id': selected['id'] if selected else None,
        'recipe_status': selected['status'] if selected else 'native', 'blockers': sorted(set(blockers)),
        'summary_fields': summary_fields(summary), 'stages': stages, 'tokens': tokens}
    candidate['selected_strategy'] = 'recipe_first'
    return candidate
