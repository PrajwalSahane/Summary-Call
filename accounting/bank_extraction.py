from accounting.statement_hints import source_hash as source_digest
"""PDF extraction, overlap handling and saved ledger choices for bank imports."""
import asyncio
import logging
from contextvars import ContextVar
from typing import Awaitable, Callable, Optional, Tuple

import fitz
import db as database
from AI.ChatModelMistral import generate_response as ocr_pages
from AI.ChatModeGemini import generate_response as gemini_extract
from AI.ChatModeGeminiSummary import generate_summary as gemini_summary_extract
from AI.library_pdf_markdown import extract_markdown_and_layout_via_library
from AI.pdf_text_settings import get_pdf_text_extraction_mode, resolve_extraction_mode_for_pdf
from AI.statement_math_validator import validate_and_autocorrect
from accounting import entitlements, extraction_diagnostics
from accounting.local_recovery import extract_local_candidates
from accounting.imports import ImportProblem
from accounting.local_contract import _valid_local_candidate
from accounting.processing_errors import FullAIExtractionDisabled, MESSAGES
from Database.supabasedb import _get_pool as accounting_pool
from settings import get_settings
from AI import openrouter

# One-page overlap preserves transactions that bleed across page boundaries.
_GEMINI_BATCH_SIZE = get_settings().GEMINI_BATCH_SIZE
_GEMINI_STRIDE = max(1, _GEMINI_BATCH_SIZE - 1)


def _extractor(*, summary=False):
    if get_settings().BANK_AI_PROVIDER == 'openrouter':
        return openrouter.generate_summary if summary else openrouter.generate_response
    return gemini_summary_extract if summary else gemini_extract


def _merge_genai_usage(acc: dict[str, int | None], part: dict[str, int | None]) -> None:
    for k in ("prompt", "output", "thinking"):
        acc[k] = None if acc.get(k, 0) is None or part.get(k, 0) is None else acc.get(k, 0) + int(part.get(k, 0))


_VALID_VOUCHER_TYPES = ("Payment", "Receipt", "Contra", "Journal", "Sales", "Purchase")

def _adapt_transaction(txn: dict) -> dict:
    """Map new schema (snake_case) → field names that db.py's create_statement expects.

    Direction (Withdrawal/Deposit) is the money-direction ground truth; voucher_type is the
    Tally classification. Legacy 'Contra Deposit/Withdrawal' values are folded into Contra.
    """
    voucher_type = txn.get("voucher_type")
    direction = str(txn.get("direction") or "").strip().capitalize()

    # Fold legacy split-contra values into direction + Contra.
    if voucher_type == "Contra Deposit":
        voucher_type, direction = "Contra", direction or "Deposit"
    elif voucher_type == "Contra Withdrawal":
        voucher_type, direction = "Contra", direction or "Withdrawal"

    if direction not in ("Withdrawal", "Deposit"):
        fallback = str(txn.get("type") or "").strip().lower()
        if voucher_type == "Receipt" or fallback in ("deposit", "credit"):
            direction = "Deposit"
        else:
            direction = "Withdrawal"

    if voucher_type not in _VALID_VOUCHER_TYPES:
        voucher_type = "Receipt" if direction == "Deposit" else "Payment"

    tx_kind = "Deposit" if direction == "Deposit" else "Withdrawal"
    pg = txn.get("page_number")
    pdf_page = None
    if pg is not None and str(pg).strip() != "":
        try:
            pdf_page = int(pg)
        except (TypeError, ValueError):
            pdf_page = None
    return {
        "Date":                  txn.get("date"),
        "Description":           txn.get("description"),
        "Reference_Number":      txn.get("reference_number"),
        "Type":                  tx_kind,
        "Amount":                txn.get("amount") or 0,
        "Balance":               txn.get("balance"),
        "Suggested_VoucherType": voucher_type,
        "Confidence_Score":      0,
        "Clean_Entity_Name":     None,
        "pdf_page":              pdf_page,
        **({'source_id': txn['source_id']} if txn.get('source_id') else {}),
        **({'source_rects': txn['source_rects']} if txn.get('source_rects') else {}),
        **({'source_blank_fields': txn['source_blank_fields']} if txn.get('source_blank_fields') else {}),
        **({'source_reversal': txn['source_reversal']} if txn.get('source_reversal') else {}),
        **({'references': txn['references']} if txn.get('references') else {}),
        **({'source_order': txn['source_order']} if 'source_order' in txn else {}),
    }


def _pick_summary_page_indices(total_pages: int) -> list[int]:
    """Return 0-indexed unique page indices: first 2 + last 2."""
    if total_pages <= 0:
        return []
    picks = [0, 1, max(0, total_pages - 2), total_pages - 1]
    out = []
    seen = set()
    for p in picks:
        if 0 <= p < total_pages and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _tail_transaction_for_bleed(page_data: dict, spec: dict) -> dict | None:
    """Last transaction on the batch's final page — passed into the next batch for bleed fixes."""
    txns = page_data.get("transactions") or []
    if not txns:
        return None
    last_pg = int(spec["last_pg"])
    on_boundary = [t for t in txns if int(t.get("page_number") or 0) == last_pg]
    return on_boundary[-1] if on_boundary else txns[-1]


async def _run_gemini_batches_sequential(
    batch_specs: list[dict],
    semaphore: asyncio.Semaphore,
    *,
    account_holder_hint: str | None = None,
    on_batch_completed: Optional[Callable[[int, int, int], Awaitable[None]]] = None,
) -> Tuple[list[tuple[int, dict, dict]], dict]:
    """
    Run each Gemini batch in page order so ``prev_tail_transaction`` can propagate
    across overlapping batch boundaries (same as prompts PREVIOUS BATCH TAIL).
    """
    raw_results: list[tuple[int, dict, dict]] = []
    genai_usage: dict = {"prompt": 0, "output": 0, "thinking": 0}
    prev_tail: dict | None = None
    tb = max(len(batch_specs), 1)
    for i, spec in enumerate(batch_specs):
        async with semaphore:
            result, usage = await _extractor()(
                pages_bytes=spec["pages_bytes"],
                markdowns=spec["markdowns"],
                page_numbers=spec["page_numbers"],
                prev_tail_transaction=prev_tail,
                account_holder_hint=account_holder_hint,
            )
        raw_results.append((i, result, usage))
        _merge_genai_usage(genai_usage, usage)
        if result:
            t = _tail_transaction_for_bleed(result, spec)
            if t is not None:
                prev_tail = t
        c = i + 1
        pct = min(73, int(round(45 + (28 * c / tb))))
        if on_batch_completed:
            await on_batch_completed(c, tb, pct)
    return raw_results, genai_usage


async def _run_gemini_batches_parallel(
    batch_specs: list[dict],
    semaphore: asyncio.Semaphore,
    *,
    account_holder_hint: str | None = None,
    on_batch_completed: Optional[Callable[[int, int, int], Awaitable[None]]] = None,
) -> Tuple[list[tuple[int, dict, dict]], dict]:
    """
    Run Gemini page batches concurrently (up to semaphore limit).
    ``prev_tail_transaction`` is not used — overlapping pages + merge rules handle duplicates;
    enable ``GEMINI_ORDERED_BATCHES`` for strict cross-batch tail.
    """
    async def run_one(spec: dict, idx: int) -> tuple[int, dict, dict]:
        async with semaphore:
            result, usage = await _extractor()(
                pages_bytes=spec["pages_bytes"],
                markdowns=spec["markdowns"],
                page_numbers=spec["page_numbers"],
                prev_tail_transaction=None,
                account_holder_hint=account_holder_hint,
            )
        return idx, result, usage

    tasks = {asyncio.create_task(run_one(sp, i)) for i, sp in enumerate(batch_specs)}
    pending = tasks.copy()
    raw_results: list[tuple[int, dict, dict]] = []
    genai_usage: dict = {"prompt": 0, "output": 0, "thinking": 0}
    tb = max(len(batch_specs), 1)
    c = 0
    try:
        while pending:
            done, pending = await asyncio.wait(
                pending,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in done:
                idx, result, usage = await t
                raw_results.append((idx, result, usage))
                _merge_genai_usage(genai_usage, usage)
                c += 1
                if on_batch_completed:
                    pct = min(73, int(round(45 + (28 * c / tb))))
                    await on_batch_completed(c, tb, pct)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return raw_results, genai_usage


async def apply_saved_ledger_mappings(raw_txns: list, company_id: int) -> None:
    saved_el = await database.list_entity_ledger_mappings(company_id)
    saved_map = {m["entity_name"].lower(): m["ledger_name"] for m in saved_el}
    for txn in raw_txns:
        entity = (txn.get("Clean_Entity_Name") or "").strip()
        if not entity:
            continue
        entity_key = entity.lower()
        if entity_key in saved_map:
            txn["_matched_ledger"] = saved_map[entity_key]


def _split_pdf_into_page_bytes(file_path: str) -> list[bytes]:
    doc = fitz.open(file_path)
    page_bytes_list: list[bytes] = []
    try:
        for i in range(len(doc)):
            single = fitz.open()
            try:
                single.insert_pdf(doc, from_page=i, to_page=i)
                page_bytes_list.append(single.tobytes())
            finally:
                single.close()
    finally:
        doc.close()
    return page_bytes_list


_diagnostic_bundle = ContextVar('statement_diagnostic_bundle', default=None)


async def _diagnostic_call(function, *args):
    try:
        if (getattr(function, '__module__', None) == extraction_diagnostics.__name__
                and function.__name__ in ('capture_source', 'finish_attempt')):
            return await extraction_diagnostics.run_render(function.__name__, *args)
        return await asyncio.to_thread(function, *args)
    except Exception:
        logging.getLogger(__name__).warning('extraction_diagnostics_failed operation=%s', getattr(function, '__name__', 'unknown'))
        return None


async def _try_local_statement(file_path: str) -> dict:
    config = get_settings()
    bundle = _diagnostic_bundle.get()

    async def record_attempt(name, candidate, status, elapsed):
        if bundle is not None:
            await _diagnostic_call(extraction_diagnostics.finish_attempt, bundle, name, candidate, status, elapsed)

    candidate = await extract_local_candidates(file_path, timeout=config.BANK_LOCAL_TIMEOUT_SECONDS,
        allow_ocr=config.BANK_LOCAL_OCR_ENABLED,
        trace_root=bundle / 'attempts' if bundle is not None else None,
        on_attempt=record_attempt if bundle is not None else None,
        slm_url=config.BANK_LOCAL_SLM_URL if config.BANK_LOCAL_SLM_ENABLED else None)
    if config.BANK_LAYOUT_GUIDANCE_ENABLED:
        from accounting.layout_guidance import assist_candidate
        candidate = await assist_candidate(file_path, candidate,
            trace_root=bundle / 'attempts' if bundle is not None else None,
            on_attempt=record_attempt if bundle is not None else None)
    return candidate


async def extract_from_saved_pdf(file_path, bank_name, company_id, log_name, job_id=None):
    bundle = await _diagnostic_call(extraction_diagnostics.create_bundle, file_path, job_id, company_id)
    token = _diagnostic_bundle.set(bundle)
    route, status, reason = 'undetermined', 'failed', 'processing_failed'
    try:
        if bundle is not None:
            await _diagnostic_call(extraction_diagnostics.capture_source, bundle, file_path)
        result = await _extract_pdf(file_path, bank_name, company_id, log_name, job_id=job_id)
        route = result.get('_extraction_route', 'local' if result.get('validation_report', {}).get('extraction', {}).get('method') == 'local' else 'ai')
        result.pop('_extraction_route', None)
        from AI.openrouter import logger
        usage = result.get('genai_usage', {})
        logger.info('statement_extraction_usage route=%s prompt_tokens=%s output_tokens=%s thinking_tokens=%s',
                    route, *(usage.get(key) if usage.get(key) is not None else 'unknown'
                             for key in ('prompt', 'output', 'thinking')))
        status, reason = 'complete', None
        return result
    except ImportProblem:
        route, status, reason = 'reject', 'rejected', 'unsupported_or_invalid_statement'
        raise
    except asyncio.CancelledError:
        status, reason = 'cancelled', 'processing_cancelled'
        raise
    finally:
        _diagnostic_bundle.reset(token)
        if bundle is not None:
            await _diagnostic_call(extraction_diagnostics.finish_bundle, bundle, route, status, reason)


async def _extract_pdf(file_path, bank_name, company_id, log_name, job_id=None):
    guidance = None
    recipe_info = None
    strategy = get_settings().BANK_EXTRACTION_STRATEGY
    if strategy in ('library_first', 'recipe_first', 'config_first'):
        if job_id is not None:
            await entitlements.job_progress(await accounting_pool(), job_id, 12, 'Reading statement…')
        if strategy in ('recipe_first', 'config_first'):
            if strategy == 'config_first':
                from accounting.config_extraction import extract
            else:
                from accounting.recipe_extraction import extract
            bundle = _diagnostic_bundle.get()
            candidate = await extract(file_path, company_id, pool=await accounting_pool(),
                                      trace_root=bundle / 'attempts' / 'recipe' if bundle else None, job_id=job_id)
            recipe_info = candidate['recipe_extraction']
        else:
            candidate = await _try_local_statement(file_path)
        if bundle := _diagnostic_bundle.get():
            await _diagnostic_call(extraction_diagnostics.record_recovery, bundle, candidate)
        if not isinstance(candidate, dict):
            candidate = {'accepted': False, 'reasons': ['invalid_local_result']}
        guidance = candidate.get('guidance')
        if candidate.get('unsupported') is True and any(reason in candidate.get('reasons', []) for reason in ('unsupported_multiple_accounts', 'unsupported_currency', 'unsupported_credit_card')):
            raise ImportProblem('Upload one INR savings, current or overdraft account per statement. Separate accounts or currencies, and use a bank statement rather than a credit-card statement.')
        if candidate.get('accepted') and not _valid_local_candidate(candidate):
            candidate = {'accepted': False, 'reasons': ['invalid_local_result']}
        review_required = candidate.get('review_required') is True and _valid_local_candidate(candidate, for_review=True)
        from accounting.local_contract import safe_draft
        from accounting.extraction_review import build
        if not candidate.get('accepted') and not review_required:
            draft = safe_draft(candidate)
            if draft:
                candidate = draft
        draft_required = candidate.get('draft') is True
        if candidate.get('accepted') or review_required or draft_required:
            source_hash = source_digest(file_path)
            review = build(candidate, source_hash)
            txns = [_adapt_transaction(row) for row in candidate['transactions']]
            summary = candidate.get('summary', {})
            printed_summary = candidate.get('summary_evidence', {}).get('printed_summary')
            validation = validate_and_autocorrect(txns, summary, enable_autocorrect=False,
                                                  printed_summary=printed_summary, source_activities=candidate.get('source_activities', []))
            txns = validation['transactions']
            report = validation['report']
            if not draft_required and ((report['status'] == 'FAILED' and not review_required) or (review_required and report['status'] != 'FAILED')):
                candidate = {'accepted': False, 'reasons': ['local_validation_failed']}
                review_required = False
        if candidate.get('accepted') or review_required or draft_required:
            report['review'] = review
            report['extraction'] = {'method': 'local', 'pages': candidate.get('pages', []),
                                    'page_count': candidate['page_count'], 'ocr_page_count': candidate.get('ocr_page_count', 0),
                                    'missing_metadata': candidate.get('missing_metadata', []),
                                    'summary_evidence': candidate.get('summary_evidence', {}),
                                    'source_activities': candidate.get('source_activities', []),
                                    'diagnostics': candidate.get('diagnostics', {})}
            if review_required:
                report['extraction'].update(review_required=True, reasons=candidate['reasons'])
                print('[Upload] Guided extraction requires review; skipping full-document AI: ' + ','.join(candidate['reasons']))
            if guidance is not None:
                report['extraction']['guidance'] = guidance
            if recipe_info is not None:
                report['extraction']['recipe'] = recipe_info
                from accounting.bank_review import apply_extraction_checks
                apply_extraction_checks(report, report['extraction'])
            from accounting.extraction_review import refresh
            refresh(report)
            await apply_saved_ledger_mappings(txns, company_id)
            if job_id is not None:
                await entitlements.job_progress(await accounting_pool(), job_id, 97, 'Finishing up…')
            meta = candidate.get('meta', {})
            extracted = {'Account_Number': meta.get('account_number', ''),
                         'Account_Branch': meta.get('bank_name') or bank_name,
                         'Account_Holder': meta.get('account_holder', ''),
                         'Branch': meta.get('branch', ''), 'IFSC': meta.get('ifsc', ''), 'Currency': meta.get('currency', ''),
                         'Statement_from_date': summary.get('statement_start_date') or '',
                         'Statement_to_date': summary.get('statement_end_date') or '',
                         'statement': txns, 'validation': report}
            return {'extracted': extracted, 'transactions': txns, 'validation_report': report,
                    **({'_extraction_route': candidate['selected_strategy']} if candidate.get('selected_strategy') in ('local_slm', 'layout_guidance', 'recipe_first', 'config_first') else {}),
                    'ocr_page_count': candidate.get('ocr_page_count', 0),
                    'genai_usage': recipe_info['tokens'] if recipe_info is not None else guidance['tokens'] if guidance is not None else {'prompt': 0, 'output': 0, 'thinking': 0}, 'odl_layout': None}
        print('[Upload] Local extraction needs review: ' + ','.join(candidate.get('reasons', []))
              + '; blockers: ' + ','.join((recipe_info or {}).get('blockers', [])))
    if strategy == 'recipe_first':
        raise ImportProblem('The local statement evidence needs review. Full-document AI is disabled for this route.')
    _require_full_ai_enabled()
    # Whole-document fallback keeps the existing overlap/page ownership contract.
    result = await _extract_from_ai(file_path, bank_name, company_id, log_name, job_id=job_id)
    if recipe_info is not None:
        _merge_genai_usage(result['genai_usage'], recipe_info['tokens'])
        result['validation_report'].setdefault('extraction', {})['config_attempt'] = recipe_info
    if guidance is not None:
        _merge_genai_usage(result['genai_usage'], guidance['tokens'])
        result['validation_report'].setdefault('extraction', {})['guidance'] = guidance
    return result


def _require_full_ai_enabled():
    if not get_settings().BANK_FULL_AI_ENABLED:
        raise FullAIExtractionDisabled(MESSAGES['full_ai_extraction_disabled'])


async def _extract_from_ai(
    file_path: str,
    bank_name: str,
    company_id: int,
    log_name: str,
    job_id: str | None = None,
) -> dict:
    """
    Per-page markdown (Mistral or library, or auto-detected per PDF) → Gemini batches + summary → validation.
    """

    _require_full_ai_enabled()

    async def _job(pct: int, stage: str) -> None:
        if job_id is not None:
            await entitlements.job_progress(await accounting_pool(), job_id, pct, stage)

    if get_settings().BANK_AI_PROVIDER == 'openrouter':
        openrouter.validate_configuration()

    config_mode = get_pdf_text_extraction_mode()
    extraction_mode = resolve_extraction_mode_for_pdf(file_path)
    if config_mode == "auto":
        print(f"[Upload] PDF_TEXT_EXTRACTION=auto → {extraction_mode} job={job_id}")
    await _job(12, "Reading document…")
    loop = asyncio.get_running_loop()

    def _ocr_page_progress(done: int, total: int) -> None:
        if job_id is None or total <= 0:
            return
        # Map completed pages → 12..39; 40 reserved for "Scan complete" below
        pct = min(39, 12 + int(28 * done / total))
        asyncio.run_coroutine_threadsafe(
            _job(pct, f"Reading page {done} of {total}…"),
            loop,
        )

    odl_layout: dict | None = None
    if extraction_mode == "library":
        print(f"[Upload] Text extraction (library/OpenDataLoader markdown+json) job={job_id} …")
        await _job(14, "Extracting text (library)…")

        def _lib_md_layout():
            return extract_markdown_and_layout_via_library(file_path)

        markdowns, odl_layout = await asyncio.to_thread(_lib_md_layout)
        total_pages = len(markdowns)
        ocr_page_count = total_pages
        print(f"[Upload] Library extraction done — {total_pages} page(s)" + (
            ", layout JSON saved" if odl_layout else ", no layout JSON from ODL"
        ))
        await _job(40, "Text extraction complete…")
    else:
        print(f"[Upload] Mistral OCR job={job_id} …")
        markdowns = await asyncio.to_thread(
            lambda: ocr_pages(file_path, on_page_done=_ocr_page_progress),
        )
        total_pages = len(markdowns)
        ocr_page_count = total_pages
        print(f"[Upload] OCR done — {total_pages} page(s)")
        await _job(40, "Scan complete…")

    if bundle := _diagnostic_bundle.get():
        await _diagnostic_call(extraction_diagnostics.capture_ai, bundle, markdowns, odl_layout,
                               'opendataloader' if extraction_mode == 'library' else 'mistral_ocr')

    genai_usage: dict = {"prompt": 0, "output": 0, "thinking": 0}

    company_name = await database.get_company_display_name(company_id)
    account_holder_hint = (company_name or "").strip() or None

    page_bytes_list = await asyncio.to_thread(_split_pdf_into_page_bytes, file_path)

    if not total_pages or len(page_bytes_list) != total_pages:
        raise ImportProblem('Extracted pages do not match the source PDF')

    batch_specs: list[dict] = []
    for start in range(0, total_pages, _GEMINI_STRIDE):
        end = min(start + _GEMINI_BATCH_SIZE, total_pages)
        is_last = (end == total_pages)
        first_pg = start + 1
        last_pg = end
        batch_specs.append({
            "pages_bytes": page_bytes_list[start:end],
            "markdowns": markdowns[start:end],
            "page_numbers": list(range(first_pg, last_pg + 1)),
            "first_pg": first_pg,
            "last_pg": last_pg,
            "is_last": is_last,
        })
        if is_last:
            break

    total_batches = len(batch_specs)
    conc = get_settings().GEMINI_BATCH_CONCURRENCY
    ordered = get_settings().GEMINI_ORDERED_BATCHES
    mode = "ordered + tail" if ordered else (f"parallel (max {conc})" if conc > 1 else "serial")
    print(f"[Upload] LLM — {total_batches} batch(es), {mode}; summary overlaps when slots free")
    await _job(45, "Analyzing batches…")

    semaphore = asyncio.Semaphore(conc)

    summary_idx = _pick_summary_page_indices(total_pages)
    summary_pages = [page_bytes_list[i] for i in summary_idx]
    summary_markdowns = [markdowns[i] for i in summary_idx]
    summary_page_numbers = [i + 1 for i in summary_idx]

    async def run_summary() -> tuple[dict, dict]:
        async with semaphore:
            return await _extractor(summary=True)(
                pages_bytes=summary_pages,
                markdowns=summary_markdowns,
                page_numbers=summary_page_numbers,
            )

    summary_task = asyncio.create_task(run_summary())

    async def _on_batch_progress(c: int, tb: int, pct: int) -> None:
        # c/tb tracks completed Gemini batches, not PDF pages.
        await _job(pct, f"Analyzing batches ({c}/{tb})…")

    try:
        if ordered:
            raw_results, batch_usage = await _run_gemini_batches_sequential(
                batch_specs,
                semaphore,
                account_holder_hint=account_holder_hint,
                on_batch_completed=_on_batch_progress,
            )
        else:
            raw_results, batch_usage = await _run_gemini_batches_parallel(
                batch_specs,
                semaphore,
                account_holder_hint=account_holder_hint,
                on_batch_completed=_on_batch_progress,
            )
        genai_usage = batch_usage
        for bi, (idx, result, _) in enumerate(sorted(raw_results, key=lambda x: x[0])):
            spec = batch_specs[idx]
            txn_count = len((result or {}).get("transactions", []))
            print(
                f"  [Upload] Batch {bi + 1}/{total_batches} "
                f"(p{spec['first_pg']}\u2013{spec['last_pg']}) \u2713 {txn_count} txns"
            )

        if not summary_task.done():
            await _job(75, "Summarizing statement…")
        summary_pair = await summary_task
    finally:
        summary_task.cancel()
        await asyncio.gather(summary_task, return_exceptions=True)
    raw_results.sort(key=lambda x: x[0])
    summary_result, summary_usage = summary_pair
    _merge_genai_usage(genai_usage, summary_usage)
    await _job(78, "Extracting details…")

    merged_txns: list[dict] = []
    merged_meta: dict | None = None
    for idx, page_data, _ in raw_results:
        if not page_data:
            continue
        spec = batch_specs[idx]
        first_pg, last_pg, is_last = spec["first_pg"], spec["last_pg"], spec["is_last"]
        all_txns = page_data.get("transactions", [])
        for txn in all_txns:
            page = txn.get('page_number')
            if page is None and first_pg == last_pg:
                page = txn['page_number'] = first_pg
            if not isinstance(page, int) or not first_pg <= page <= last_pg:
                raise ImportProblem('A transaction has no valid source page; no rows were committed')
        keep = [txn for txn in all_txns if is_last or txn['page_number'] < last_pg]
        merged_txns.extend(keep)
        if merged_meta is None:
            merged_meta = {k: v for k, v in page_data.items() if k != "transactions"}

    if not merged_txns:
        raise ImportProblem('No bank transactions were found in this PDF')
    merged_txns.sort(key=lambda t: t.get("page_number", 0))
    meta = merged_meta or {}
    adapted_txns = [_adapt_transaction(t) for t in merged_txns]

    await _job(86, "Combining results…")

    await _job(90, "Verifying totals…")
    validation = validate_and_autocorrect(adapted_txns, summary_result)
    adapted_txns = validation["transactions"]
    validation_report = validation["report"]

    def _s(v) -> str:
        return (str(v).strip() if v is not None else "") or ""

    extracted = {
        "Account_Number": meta.get("account_number", ""),
        "Account_Branch": meta.get("bank_name", bank_name) or bank_name,
        "Statement_from_date": _s(summary_result.get("statement_start_date")),
        "Statement_to_date": _s(summary_result.get("statement_end_date")),
        "statement": adapted_txns,
        "validation": validation_report,
    }

    await _job(94, "Organizing…")
    await apply_saved_ledger_mappings(adapted_txns, company_id)
    await _job(97, "Finishing up…")

    return {
        "extracted": extracted,
        "transactions": adapted_txns,
        "validation_report": validation_report,
        "ocr_page_count": ocr_page_count,
        "genai_usage": genai_usage,
        "odl_layout": odl_layout,
    }
