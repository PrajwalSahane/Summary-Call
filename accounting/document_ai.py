"""One capped whole-document OpenRouter fallback after config learning fails.

The call is off unless an API key and model are configured. It never posts
rows: the exact statement validator still decides whether a result can be saved
for review.
"""
import asyncio
from decimal import Decimal

import fitz

from AI import openrouter
from AI.statement_math_validator import validate_and_autocorrect
from accounting.imports import ImportProblem
from settings import get_settings


def enabled(settings=None):
    settings = settings or get_settings()
    return bool(settings.BANK_DOCUMENT_AI_ENABLED and settings.OPENROUTER_API_KEY.strip() and settings.OPENROUTER_MODEL.strip())


def page_count(path):
    with fitz.open(path) as document:
        return len(document)


def _split_pages(path):
    document = fitz.open(path)
    pages = []
    try:
        for index in range(len(document)):
            single = fitz.open()
            try:
                single.insert_pdf(document, from_page=index, to_page=index)
                pages.append(single.tobytes())
            finally:
                single.close()
        markdowns = [document[index].get_text('text') or '' for index in range(len(document))]
    finally:
        document.close()
    return pages, markdowns


def _summary_indexes(total):
    picks = [0, 1, max(0, total - 2), total - 1]
    chosen = []
    for index in picks:
        if 0 <= index < total and index not in chosen:
            chosen.append(index)
    return chosen


def _charge(usage, cost_usd, spent, cap):
    """Add a reported or estimated charge. Unknown usage is over the cap."""
    if cost_usd is not None:
        spent += Decimal(str(cost_usd))
    elif any(value is None for value in usage.values()):
        raise ImportProblem('Whole-document AI did not report its cost. Nothing was saved.')
    else:
        spent += (Decimal(usage['prompt']) + Decimal(usage['thinking'] or 0)) / Decimal(1_000_000)
        spent += Decimal(usage['output']) * Decimal(2) / Decimal(1_000_000)
    if spent > cap:
        raise ImportProblem('Whole-document AI exceeded its cost limit. Nothing was saved.')
    return spent


async def _complete(pages, markdowns, numbers, *, summary, cap, spent):
    settings = get_settings()
    body = await asyncio.to_thread(
        openrouter.request_payload, pages, markdowns, numbers, summary=summary)
    body['max_tokens'] = settings.BANK_DOCUMENT_AI_MAX_OUTPUT_TOKENS
    data = await openrouter.request_json(
        body, summary=summary, page_numbers=numbers, phase='document_summary' if summary else 'document',
        max_retries=0)
    result, usage = openrouter.parse_response(data, summary=summary)
    details = openrouter.usage_details(data.get('usage'))
    spent = _charge(usage, details['cost_usd'], spent, cap)
    return result, usage, spent


async def try_extract(path, bank_name, company_id, job_id=None):
    """Return a validated extraction, or None when the fallback must not run."""
    settings = get_settings()
    if not enabled(settings):
        return None
    count = await asyncio.to_thread(page_count, path)
    if count < 1:
        return None
    pages, markdowns = await asyncio.to_thread(_split_pages, path)
    if len(pages) != count:
        raise ImportProblem('Extracted pages do not match the source PDF')
    chunk = max(1, min(8, settings.BANK_DOCUMENT_AI_MAX_PAGES))
    cap = Decimal(str(settings.BANK_DOCUMENT_AI_MAX_COST_USD))
    spent = Decimal(0)
    usage = {'prompt': 0, 'output': 0, 'thinking': 0}
    rows = []
    account = {}
    for start in range(0, count, chunk):
        end = min(start + chunk, count)
        statement, part, spent = await _complete(
            pages[start:end], markdowns[start:end], list(range(start + 1, end + 1)),
            summary=False, cap=cap, spent=spent)
        for key in usage:
            if usage[key] is None or part.get(key) is None:
                usage[key] = None
            else:
                usage[key] += part[key]
        if not account:
            account = {key: statement.get(key) for key in ('account_number', 'bank_name', 'account_holder')}
        rows.extend(statement.get('transactions') or [])
    summary_usage = {'prompt': 0, 'output': 0, 'thinking': 0}
    summary = {}
    indexes = _summary_indexes(count)
    try:
        summary, summary_usage, spent = await _complete(
            [pages[index] for index in indexes], [markdowns[index] for index in indexes],
            [index + 1 for index in indexes], summary=True, cap=cap, spent=spent)
    except ImportProblem:
        raise
    except (openrouter.OpenRouterError, ValueError, TimeoutError):
        summary = {}
    statement = {**account, 'transactions': rows}
    if not rows:
        raise ImportProblem('No bank transactions were found in this PDF')
    for row in rows:
        page = row.get('page_number')
        if not isinstance(page, int) or not 1 <= page <= count:
            raise ImportProblem('A transaction has no valid source page; no rows were committed')
    from accounting.bank_extraction import _adapt_transaction, apply_saved_ledger_mappings
    adapted = [_adapt_transaction(row) for row in sorted(rows, key=lambda row: row.get('page_number') or 0)]
    validation = validate_and_autocorrect(adapted, summary)
    adapted = validation['transactions']
    report = validation['report']
    report.setdefault('extraction', {}).update(method='document_ai', page_count=count, pages_capped=count)
    await apply_saved_ledger_mappings(adapted, company_id)

    def text(value):
        return (str(value).strip() if value is not None else '') or ''

    extracted = {
        'Account_Number': statement.get('account_number') or '',
        'Account_Branch': statement.get('bank_name') or bank_name,
        'Account_Holder': statement.get('account_holder') or '',
        'Statement_from_date': text(summary.get('statement_start_date')),
        'Statement_to_date': text(summary.get('statement_end_date')),
        'statement': adapted,
        'validation': report,
    }
    combined = {}
    for key in ('prompt', 'output', 'thinking'):
        left, right = usage.get(key), summary_usage.get(key)
        combined[key] = None if left is None or right is None else left + right
    return {
        'extracted': extracted,
        'transactions': adapted,
        'validation_report': report,
        'ocr_page_count': 0,
        'genai_usage': combined,
        'odl_layout': None,
        '_extraction_route': 'document_ai',
    }
