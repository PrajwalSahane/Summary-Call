"""Learn and reuse literal library settings, with fresh validation and summary evidence."""
import asyncio
import json
from pathlib import Path
import tempfile
import time

from AI import openrouter
from accounting import layout_guidance
from accounting.local_contract import _valid_local_candidate
from accounting.local_recovery import _run_attempt
from accounting.recipe_extraction import attach_summary, classify, reason, summary_fields
from accounting.statement_config import (CONFIG_ENGINE, LibraryConfig, bind_config_recipe,
    config_messages, default_config, make_config_recipe)
from accounting.statement_guidance import bind_compact, compact_packet, parse_classification
from accounting.statement_hints import summary_context
from accounting.statement_recipes import RecipeStore
from settings import get_settings


# Reasons a table/layout config cannot change: spending a paid config-learn call
# on them only wastes money and latency.
NON_LAYOUT_REASONS = frozenset({'conflicting_statement_metadata', 'missing_account_number',
    'conflicting_printed_summary', 'unsupported_multiple_accounts', 'needs_ocr'})


def layout_cannot_help(candidate):
    reasons = set(candidate.get('reasons', []))
    return bool(candidate.get('transactions')) and bool(reasons) and all(
        r in NON_LAYOUT_REASONS or r.startswith('unsupported_') for r in reasons)


def canonical_config(config):
    return json.dumps(LibraryConfig.model_validate(config).model_dump(), sort_keys=True, default=str)


def _retry_feedback(reasons, tried):
    """Exact failure reasons plus every already-tried config, so a retry must differ."""
    return [*reasons[:8], *(f'already_tried_config_failed: {item}' for item in sorted(tried)[:4]),
            'propose_a_config_different_from_every_already_tried_config']


def _draft_count(candidate):
    from accounting.local_contract import safe_draft
    return len((safe_draft(candidate) or {}).get('transactions', []))


async def configured(path, config, timeout, trace_root):
    config = LibraryConfig.model_validate(config).model_dump()
    with tempfile.TemporaryDirectory(prefix='statement-config-') as directory:
        target = Path(directory)/'config.json'
        target.write_text(json.dumps(config))
        return await _run_attempt(path, 'existing', timeout, allow_ocr=True, config_path=target, trace_dir=trace_root)


async def generate_config(store, evidence, errors, phase, records):
    settings = get_settings()
    if settings.BANK_AI_PROVIDER != 'openrouter':
        raise ValueError('config_requires_openrouter')
    body = openrouter.json_request_body(settings.OPENROUTER_MODEL, config_messages(evidence, errors),
                                       openrouter.strict_schema(LibraryConfig), 'LibraryConfig')
    body['max_tokens'] = 1024
    if len(json.dumps(body).encode()) > 2*1024*1024:
        raise ValueError('config_request_budget')
    record = {'provider':'openrouter','model':settings.OPENROUTER_MODEL,'prompt_version':CONFIG_ENGINE,
              'phase':phase,'attempts':[],'status':'preparing'}
    records.append(record)
    started = time.monotonic()
    async def generate():
        response = await openrouter.request_json(body, page_numbers=[e['page'] for e in evidence['config_examples']],
            phase=phase, max_retries=0, retry_connect=False, timeout_seconds=90, attempts=record['attempts'])
        choice = response['choices'][0]
        if choice.get('finish_reason') != 'stop' or choice['message'].get('refusal'):
            raise ValueError('incomplete_config_response')
        return parse_classification(choice['message']['content'], LibraryConfig)
    try:
        result = await store.call(evidence['source_sha256'],
            f'{CONFIG_ENGINE}:openrouter:{settings.OPENROUTER_MODEL}:{phase}', generate, record)
        record['status'] = 'complete'
        return LibraryConfig.model_validate(result).model_dump()
    except BaseException:
        record['status'] = 'failed'
        raise
    finally:
        record['elapsed_seconds'] = time.monotonic()-started
        layout_guidance.log_record(record)


async def extract(path, company, *, pool, trace_root=None, job_id=None):
    timeout = get_settings().BANK_LOCAL_TIMEOUT_SECONDS
    evidence = await _run_attempt(path, 'config-evidence', timeout)
    records, blockers = [], []
    selected, cache_state = None, 'miss'
    summary = {'layouts':{},'summaries':[],'metadata':[]}
    summary_failed = True
    candidate = {'accepted':False,'reasons':['config_evidence_unavailable']}
    if evidence.get('source_sha256') and evidence.get('headers'):
        summary['source_sha256'] = evidence['source_sha256']
        store = RecipeStore(pool, company, run_id=job_id, engine=CONFIG_ENGINE)
        try:
            selected = await store.find(evidence)
            cache_state = 'hit' if selected else 'miss'
            config = bind_config_recipe(evidence, selected['recipe']) if selected else default_config()
            candidate = await configured(path, config, timeout, trace_root)
            if not candidate.get('unsupported'):
                try:
                    bounded = summary_context(evidence)
                    packet, contract = compact_packet(bounded, include_layouts=False)
                    packet['phase'] = 'summary'
                    response = await classify(store, bounded, packet, contract, 'summary', records)
                    summary = bind_compact(bounded, packet, response)
                    summary_failed = False
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    blockers.append(reason(exc, 'summary_request_failed'))
                candidate = attach_summary(candidate, summary)
                if not selected or not _valid_local_candidate(candidate):
                    async with store.learning(evidence):
                        current = await store.find(evidence)
                        if current and (not selected or current['id'] != selected['id']):
                            selected = current
                            cache_state = 'hit_after_wait'
                            config = bind_config_recipe(evidence, current['recipe'])
                            candidate = attach_summary(await configured(path, config, timeout, trace_root), summary)
                        from accounting.local_contract import safe_draft
                        best = candidate
                        tried = {canonical_config(config)}
                        if (not selected and not _valid_local_candidate(candidate) and 'needs_ocr' not in candidate.get('reasons', [])
                                and not layout_cannot_help(candidate)):
                            # Free local retry for borderless layouts before any paid config call.
                            try:
                                text_config = default_config('text')
                                tried.add(canonical_config(text_config))
                                alternative = attach_summary(await configured(path, text_config, timeout, trace_root), summary)
                            except (ValueError, KeyError, TypeError):
                                alternative = None
                            if alternative is not None and not alternative.get('unsupported') and (
                                    _valid_local_candidate(alternative) or _draft_count(alternative) > _draft_count(candidate)):
                                candidate, config, best = alternative, text_config, alternative
                        if not _valid_local_candidate(candidate) and 'needs_ocr' not in candidate.get('reasons', []) and not layout_cannot_help(candidate) and not (selected and set(candidate.get('reasons', [])) <= {'running_balance_mismatch', 'printed_summary_mismatch', 'missing_independent_monetary_check', 'unverified_balance_span'}):
                            for attempt in range(1 if selected else 2):
                                phase = f'config-repair-{selected["id"]}' if selected else f'config-learn-{attempt}'
                                try:
                                    feedback = _retry_feedback(candidate.get('reasons', []), tried) if attempt or len(tried) > 1 else candidate.get('reasons', [])
                                    proposal = await generate_config(store, evidence, feedback, phase, records)
                                    key_ = canonical_config(proposal)
                                    if key_ in tried:
                                        # Identical to a config that already failed: never re-run it or retry blindly.
                                        records[-1]['duplicate_config'] = True
                                        candidate = best
                                        break
                                    tried.add(key_)
                                    config = proposal
                                    candidate = attach_summary(await configured(path, config, timeout, trace_root), summary)
                                except (ValueError, KeyError, TypeError) as exc:
                                    blockers.append(reason(exc,'invalid_config_response'))
                                    candidate = best
                                if _valid_local_candidate(candidate):
                                    break
                                if len((safe_draft(candidate) or {}).get('transactions', [])) >= len((safe_draft(best) or {}).get('transactions', [])):
                                    best = candidate
                            if not _valid_local_candidate(candidate):
                                candidate = best
                        if not blockers and _valid_local_candidate(candidate):
                            proposed = make_config_recipe(evidence, config)
                            if not selected or proposed != selected['recipe']:
                                selected = await store.save(proposed)
                                cache_state = 'saved'
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            blockers.append(reason(exc, 'config_workflow_failed'))
    if not evidence.get('source_sha256') or not evidence.get('headers'):
        candidate = await configured(path, default_config(), timeout, trace_root)
        if not candidate.get('unsupported') and not _valid_local_candidate(candidate) and 'needs_ocr' not in candidate.get('reasons', []):
            try:
                alternative = await configured(path, default_config('text'), timeout, trace_root)
            except (ValueError, KeyError, TypeError):
                alternative = None
            if alternative is not None and not alternative.get('unsupported') and (
                    _valid_local_candidate(alternative) or _draft_count(alternative) > _draft_count(candidate)):
                candidate = alternative
        if not candidate.get('unsupported'):
            blockers.append('config_evidence_unavailable')
    if selected and selected['status'] not in ('verified', 'promoted'):
        blockers.append('recipe_verification_required')
    stages = []
    for record in records:
        stage = layout_guidance.public_record(record)
        stage.update(phase=record['phase'], cached=record.get('cached',False))
        stages.append(stage)
    tokens = {key:sum(s['tokens'][key] for s in stages) if all(s['tokens'][key] is not None for s in stages) else None
              for key in ('prompt','output','thinking')}
    candidate['recipe_extraction'] = {'engine':CONFIG_ENGINE,'source_sha256':evidence.get('source_sha256'),
        'recipe_id':selected['id'] if selected else None,'recipe_status':selected['status'] if selected else None,
        'cache_state':cache_state,'blockers':sorted(set(blockers)),'summary_fields':summary_fields(summary, failed=summary_failed),
        'stages':stages,'tokens':tokens}
    candidate['selected_strategy'] = 'config_first'
    return candidate


async def summary_only(path, company, pool, *, cache_tag, records=None):
    """Explicit retry: no transaction extraction, learning or recipe promotion."""
    evidence = await _run_attempt(path, 'config-evidence', get_settings().BANK_LOCAL_TIMEOUT_SECONDS)
    bounded = summary_context(evidence)
    packet, contract = compact_packet(bounded, include_layouts=False)
    packet['phase'] = 'summary'
    records = [] if records is None else records
    from accounting.durable_jobs import current_job
    context=current_job.get()
    store = RecipeStore(pool, company, engine=CONFIG_ENGINE, run_id=context[1]['id'] if context else None)
    response = await classify(store, bounded, packet, contract, 'summary', records, cache_tag=cache_tag)
    return bind_compact(bounded, packet, response), records
