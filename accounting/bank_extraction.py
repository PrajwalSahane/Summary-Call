from accounting.statement_hints import source_hash as source_digest
"""Config-first PDF extraction, with one capped whole-document fallback."""
import asyncio
import logging
from contextvars import ContextVar

import db as database
from AI.statement_math_validator import validate_and_autocorrect
from accounting import entitlements, extraction_diagnostics
from accounting.imports import ImportProblem
from accounting.local_contract import _valid_local_candidate
from accounting.processing_errors import FullAIExtractionDisabled, MESSAGES
from Database.supabasedb import _get_pool as accounting_pool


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



async def _finish_config_candidate(candidate, file_path, bank_name, company_id, job_id):
    """Return a reviewable local result, or None when config learning did not produce one."""
    if not isinstance(candidate, dict):
        candidate = {'accepted': False, 'reasons': ['invalid_local_result']}
    recipe_info = candidate.get('recipe_extraction')
    if bundle := _diagnostic_bundle.get():
        await _diagnostic_call(extraction_diagnostics.record_recovery, bundle, candidate)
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
    if not (candidate.get('accepted') or review_required or draft_required):
        return None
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
        return None
    report['review'] = review
    report['extraction'] = {'method': 'local', 'pages': candidate.get('pages', []),
                            'page_count': candidate['page_count'], 'ocr_page_count': candidate.get('ocr_page_count', 0),
                            'missing_metadata': candidate.get('missing_metadata', []),
                            'summary_evidence': candidate.get('summary_evidence', {}),
                            'source_activities': candidate.get('source_activities', []),
                            'diagnostics': candidate.get('diagnostics', {})}
    if review_required:
        report['extraction'].update(review_required=True, reasons=candidate['reasons'])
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
            '_extraction_route': 'config_first',
            'ocr_page_count': candidate.get('ocr_page_count', 0),
            'genai_usage': (recipe_info or {}).get('tokens') or {'prompt': 0, 'output': 0, 'thinking': 0},
            'odl_layout': None}


async def _extract_pdf(file_path, bank_name, company_id, log_name, job_id=None):
    """Fingerprint, saved config, pdfplumber defaults, then at most two proposed configs.

    A single capped OpenRouter document call runs only when that path does not
    produce a reviewable result and a key is configured. Unvalidated rows are
    never returned as ready to post.
    """
    if job_id is not None:
        await entitlements.job_progress(await accounting_pool(), job_id, 12, 'Reading statement…')
    from accounting.config_extraction import extract
    from accounting.document_ai import try_extract
    bundle = _diagnostic_bundle.get()
    candidate = await extract(file_path, company_id, pool=await accounting_pool(),
                              trace_root=bundle / 'attempts' / 'recipe' if bundle else None, job_id=job_id)
    recipe_info = candidate.get('recipe_extraction') if isinstance(candidate, dict) else None
    finished = await _finish_config_candidate(candidate, file_path, bank_name, company_id, job_id)
    if finished is not None:
        return finished
    fallback = await try_extract(file_path, bank_name, company_id, job_id=job_id)
    if fallback is None:
        raise FullAIExtractionDisabled(MESSAGES['full_ai_extraction_disabled'])
    if recipe_info is not None:
        _merge_genai_usage(fallback['genai_usage'], recipe_info.get('tokens') or {'prompt': 0, 'output': 0, 'thinking': 0})
        fallback['validation_report'].setdefault('extraction', {})['config_attempt'] = recipe_info
    return fallback
