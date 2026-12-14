"""Pure validation of the local worker boundary, shared by imports and benchmarks."""
from decimal import Decimal, InvalidOperation
import re

from accounting.imports import MAX_RECORDS
from accounting.statement_fields import parse_date

_LOCAL_PAGE_METHODS = frozenset(("text", "ocr", "empty"))
_LOCAL_SUMMARY_MONEY = frozenset(("opening_balance", "closing_balance", "total_debits", "total_credits"))
_LOCAL_SUMMARY_COUNTS = frozenset(("transaction_count", "debit_count", "credit_count"))
_LOCAL_MAX_MONEY = Decimal("10000000000000000")
_LOCAL_COORD_EPS = Decimal("0.000001")


def _valid_local_candidate(candidate: object, *, for_review=False, _row_shape=False) -> bool:
    """Review may retain printed arithmetic conflicts, never incomplete extraction."""
    expected_accepted = not for_review
    if not isinstance(candidate, dict) or candidate.get("accepted") is not expected_accepted:
        return False
    if candidate.get('unsupported'):
        return False
    if for_review and (candidate.get('strategy') not in ('existing', 'pymupdf') or candidate.get('ocr_page_count') != 0):
        return False
    page_count = candidate.get("page_count")
    if type(page_count) is not int or not 0 < page_count <= 500:
        return False
    if type(candidate.get("ocr_page_count")) is not int or not 0 <= candidate["ocr_page_count"] <= page_count:
        return False
    reasons = candidate.get("reasons")
    if not isinstance(reasons, list) or any(not isinstance(reason, str) for reason in reasons):
        return False
    if for_review:
        if not reasons or not set(reasons) <= {'running_balance_mismatch', 'printed_summary_mismatch'}:
            return False
    elif reasons:
        return False
    pages = candidate.get("pages")
    if not isinstance(pages, list) or len(pages) != page_count:
        return False
    page_numbers = set()
    rows_by_page = {number: 0 for number in range(1, page_count + 1)}
    for report in pages:
        if not isinstance(report, dict) or type(report.get("page")) is not int:
            return False
        number = report["page"]
        if not 1 <= number <= page_count or number in page_numbers:
            return False
        page_numbers.add(number)
        if report.get("method") not in _LOCAL_PAGE_METHODS or type(report.get("rows")) is not int or report["rows"] < 0:
            return False
        if for_review and report['method'] == 'ocr':
            return False
        issues = report.get("issues")
        if not isinstance(issues, list) or any(not isinstance(issue, str) for issue in issues) or issues:
            return False
    if page_numbers != set(range(1, page_count + 1)):
        return False

    meta = candidate.get("meta")
    if not isinstance(meta, dict) or not isinstance(meta.get("account_number"), str) or not meta["account_number"].strip():
        return False
    if "bank_name" in meta and meta["bank_name"] is not None and not isinstance(meta["bank_name"], str):
        return False
    summary = candidate.get("summary")
    if not isinstance(summary, dict):
        return False
    for field in _LOCAL_SUMMARY_MONEY:
        value = summary.get(field)
        if value is not None and not _valid_local_money(value, allow_zero=True):
            return False
    for field in _LOCAL_SUMMARY_COUNTS:
        value = summary.get(field)
        if value is not None and (type(value) is not int or value < 0):
            return False
    for field in ("statement_start_date", "statement_end_date"):
        value = summary.get(field)
        if value is not None and (not isinstance(value, str) or parse_date(value) is None):
            return False

    transactions = candidate.get("transactions")
    if not isinstance(transactions, list) or not transactions or len(transactions) > MAX_RECORDS:
        return False
    activities = candidate.get('source_activities', [])
    if not isinstance(activities, list) or len(activities) + len(transactions) > MAX_RECORDS:
        return False
    if activities:
        transactions = [*transactions, *activities]
        if any(not isinstance(row, dict) or type(row.get('source_order')) is not int for row in transactions):
            return False
        if {row['source_order'] for row in transactions} != set(range(1, len(transactions) + 1)):
            return False
        transactions.sort(key=lambda row: row['source_order'])
    for row in transactions:
        if not isinstance(row, dict):
            return False
        if not isinstance(row.get("date"), str) or parse_date(row["date"]) is None:
            return False
        description = row.get("description")
        blank_fields = row.get("source_blank_fields", [])
        if (not isinstance(description, str) or len(description) > 10000 or '\ufffd' in description
                or blank_fields not in ([], ['description'])
                or (blank_fields == ['description'] and description != '')
                or (not description.strip() and blank_fields != ['description'])):
            return False
        if row.get('activity_status'):
            from accounting.statement_fields import parse_column_money
            raw = row.get('raw_amounts')
            if (row not in activities or row['activity_status'] != 'failed' or row.get('direction') is not None
                    or row.get('amount') not in (None, Decimal(0)) or row.get('voucher_type') is not None
                    or not re.search(r'\b(?:failed|declined|unsuccessful|insufficient funds)\b', row['description'], re.I)
                    or not isinstance(raw, dict) or set(raw) not in ({'debit', 'credit'}, {'amount', 'direction'})
                    or any(not isinstance(raw[k], str) for k in raw)
                    or (set(raw) == {'debit', 'credit'} and any(parse_column_money(raw[k], k, blank=Decimal(0)) != 0 for k in raw))
                    or (set(raw) == {'amount', 'direction'} and (raw['direction'].upper() not in ('', 'DR', 'CR')
                        or parse_column_money(raw['amount'], 'debit', blank=Decimal(0)) != 0))):
                return False
        elif row in activities or row.get("direction") not in ("Withdrawal", "Deposit") or not _valid_local_money(row.get("amount")):
            return False
        if 'source_reversal' in row:
            from accounting.statement_fields import parse_column_money
            evidence = row['source_reversal']
            if not isinstance(evidence, dict) or evidence.get('column') not in ('debit', 'credit') or not isinstance(evidence.get('text'), str):
                return False
            source_amount = parse_column_money(evidence['text'], evidence['column'])
            direction = 'Deposit' if evidence['column'] == 'debit' else 'Withdrawal'
            if source_amount is None or source_amount >= 0 or source_amount != _local_decimal(evidence.get('amount')) or -source_amount != row['amount'] or row['direction'] != direction:
                return False
        if "balance" not in row or (row["balance"] is not None and not _valid_local_money(row["balance"], allow_zero=True)):
            return False
        if type(row.get("page_number")) is not int or not 1 <= row["page_number"] <= page_count:
            return False
        rows_by_page[row["page_number"]] += 1
        reference = row.get("reference_number")
        if reference is not None and not isinstance(reference, str):
            return False
        rects = row.get("source_rects")
        if not isinstance(rects, list) or not rects:
            return False
        rect_pages = set()
        for rect in rects:
            if not isinstance(rect, dict) or type(rect.get("page")) is not int:
                return False
            rect_page = rect["page"]
            if rect_page not in page_numbers:
                return False
            rect_pages.add(rect_page)
            coordinates = {key: _local_decimal(rect.get(key)) for key in ("x", "y", "w", "h")}
            if any(coordinate is None for coordinate in coordinates.values()):
                return False
            if not all(_valid_local_coordinate(coordinates[key], positive=key in ("w", "h")) for key in coordinates):
                return False
            if (coordinates["x"] + coordinates["w"] > 1 + _LOCAL_COORD_EPS or
                    coordinates["y"] + coordinates["h"] > 1 + _LOCAL_COORD_EPS):
                return False
        if blank_fields and any(report['method'] != 'text' for report in pages if report['page'] in rect_pages):
            return False
        if row["page_number"] not in rect_pages:
            return False
    if _row_shape:
        return True
    has_reversals = any(row.get('source_reversal') for row in transactions)
    if has_reversals:
        from accounting.local_statement import _canonical_summary
        evidence = candidate.get('summary_evidence')
        printed = evidence.get('printed_summary') if isinstance(evidence, dict) else None
        if not isinstance(printed, dict):
            return False
        printed = dict(printed)
        for field in _LOCAL_SUMMARY_MONEY:
            if printed.get(field) is not None:
                printed[field] = _local_decimal(printed[field])
                if not _valid_local_money(printed[field], allow_zero=True):
                    return False
        if any(printed.get(field) is not None and (type(printed[field]) is not int or printed[field] < 0) for field in _LOCAL_SUMMARY_COUNTS):
            return False
        if _canonical_summary(transactions, printed) != summary:
            return False
    from accounting.local_statement import _summary_checks
    checks = set(_summary_checks(transactions, summary))
    if (for_review and checks != set(reasons)) or (not for_review and checks):
        return False
    return all(report_rows == rows_by_page[number] for number, report_rows in
               ((report["page"], report["rows"]) for report in pages))


def _valid_local_coordinate(value, *, positive=False) -> bool:
    if value is None:
        return False
    upper = Decimal(1)
    return value.is_finite() and (value > 0 if positive else value >= 0) and value <= upper


def _local_decimal(value):
    if isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _valid_local_money(value, *, allow_zero=False) -> bool:
    if not isinstance(value, Decimal) or not value.is_finite() or value.copy_abs() >= _LOCAL_MAX_MONEY:
        return False
    if value.as_tuple().exponent < -2 or (not allow_zero and value <= 0):
        return False
    return True


def safe_draft(candidate):
    """Keep only independently usable native rows; never imply complete coverage."""
    from copy import deepcopy
    if (not isinstance(candidate, dict) or candidate.get('unsupported')
            or not isinstance(candidate.get('meta'),dict)
            or not isinstance(candidate.get('pages'),list)
            or not isinstance(candidate.get('reasons'),list)
            or not candidate['meta'].get('account_number')
            or candidate.get('ocr_page_count') != 0
            or type(candidate.get('page_count')) is not int
            or not 1 <= candidate['page_count'] <= 500
            or not isinstance(candidate.get('transactions'), list)
            or len(candidate['transactions']) > MAX_RECORDS):
        return None
    if {'record_limit', 'invalid_source_hints', 'conflicting_statement_metadata', 'invalid_local_result'}.intersection(candidate.get('reasons', [])):
        return None
    result = deepcopy(candidate)
    safe, rejected = [], []
    text_pages = {p['page'] for p in candidate.get('pages', []) if isinstance(p,dict) and p.get('method') == 'text' and type(p.get('page')) is int}
    for row in candidate['transactions']:
        if not isinstance(row, dict):
            continue
        probe = {**candidate, 'accepted':True, 'reasons':[], 'summary':{}, 'source_activities':[],
                 'transactions':[row], 'summary_evidence':{}, 'pages':[
                     {'page':p, 'method':'text', 'issues':[], 'rows':int(row.get('page_number') == p)}
                     for p in range(1,candidate['page_count']+1)]}
        valid = _valid_local_candidate(probe, _row_shape=True)
        if valid and all(r.get('page') in text_pages for r in row.get('source_rects', [])):
            safe.append(row)
        else:
            rejected.append({'reason':'unsafe_transaction_fields', 'source_rects':row.get('source_rects', [])})
    if not safe:
        return None
    result['transactions'] = safe
    result.setdefault('unresolved_regions', []).extend(rejected)
    result['draft'] = True
    result['accepted'] = False
    return result
