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


async def configured(path, config, timeout, trace_root):
    config = LibraryConfig.model_validate(config).model_dump()
    with tempfile.TemporaryDirectory(prefix='statement-config-') as directory:
        target = Path(directory)/'config.json'
        target.write_text(json.dumps(config))
        return await _run_attempt(path, 'existing', timeout, config_path=target, trace_dir=trace_root)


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


async def extract(path, company, *, pool, trace_root=None, job_id=None):
    timeout = get_settings().BANK_LOCAL_TIMEOUT_SECONDS
    evidence = await _run_attempt(path, 'config-evidence', timeout)
    records, blockers = [], []
    selected, cache_state = None, 'miss'
    summary = {'layouts':{},'summaries':[],'metadata':[]}
    candidate = {'accepted':False,'reasons':['config_evidence_unavailable']}
    if evidence.get('source_sha256') and evidence.get('headers'):
        summary['source_sha256'] = evidence['source_sha256']
        store = RecipeStore(pool, company, run_id=job_id, engine=CONFIG_ENGINE)
        try:
            selected = await store.find(evidence)
            cache_state = 'hit' if selected else 'miss'
            config = bind_config_recipe(evidence, selected['recipe']) if selected else default_config()
            candidate = await configured(path, config, timeout, trace_root)
            if not candidate.get('unsupported') and 'needs_ocr' not in candidate.get('reasons', []):
                try:
                    bounded = summary_context(evidence)
                    packet, contract = compact_packet(bounded, include_layouts=False)
                    packet['phase'] = 'summary'
                    response = await classify(store, bounded, packet, contract, 'summary', records)
                    summary = bind_compact(bounded, packet, response)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    blockers.append(reason(exc, 'summary_request_failed'))
                candidate = attach_summary(candidate, summary)
                if not blockers and (not selected or not _valid_local_candidate(candidate)):
                    async with store.learning(evidence):
                        current = await store.find(evidence)
                        if current and (not selected or current['id'] != selected['id']):
                            selected = current
                            cache_state = 'hit_after_wait'
                            config = bind_config_recipe(evidence, current['recipe'])
                            candidate = attach_summary(await configured(path, config, timeout, trace_root), summary)
                        if not _valid_local_candidate(candidate):
                            for attempt in range(1 if selected else 2):
                                phase = f'config-repair-{selected["id"]}' if selected else f'config-learn-{attempt}'
                                try:
                                    config = await generate_config(store, evidence, candidate.get('reasons', []), phase, records)
                                    candidate = attach_summary(await configured(path, config, timeout, trace_root), summary)
                                except (ValueError, KeyError, TypeError) as exc:
                                    candidate = {'accepted':False,'reasons':[reason(exc,'invalid_config_response')]}
                                if _valid_local_candidate(candidate):
                                    break
                        if _valid_local_candidate(candidate):
                            proposed = make_config_recipe(evidence, config)
                            if not selected or proposed != selected['recipe']:
                                selected = await store.save(proposed)
                                cache_state = 'saved'
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            blockers.append(reason(exc, 'config_workflow_failed'))
    if selected and selected['status'] != 'verified':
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
        'cache_state':cache_state,'blockers':sorted(set(blockers)),'summary_fields':summary_fields(summary),
        'stages':stages,'tokens':tokens}
    candidate['selected_strategy'] = 'config_first'
    return candidate
