from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pydantic_core import to_jsonable_python

EPS = Decimal(0)
VALIDATOR_VERSION = 2


def _to_decimal(val):
    if val is None or val == "":
        return None
    try:
        value = Decimal(str(val))
        return value if value.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None




def _field(tx: dict, *names):
    for name in names:
        if name in tx:
            return tx.get(name)
    return None


def _is_deposit(tx: dict) -> bool:
    """Money direction is the ground truth (``Type`` = Deposit/Withdrawal).

    Falls back to the legacy voucher-type encoding when direction is absent so
    old rows without an explicit direction still classify correctly.
    """
    d = (_field(tx, "Type", "type", "direction") or "").strip()
    if d == "Deposit":
        return True
    if d == "Withdrawal":
        return False
    v = (_field(tx, "Suggested_VoucherType", "voucher_type") or "").strip()
    return v in ("Receipt", "Contra Deposit", "Deposit")


def _signed_amount(tx: dict) -> Decimal:
    amt = abs(_to_decimal(_field(tx, "Amount", "amount")) or Decimal(0))
    return amt if _is_deposit(tx) else -amt


def reconcile_balances(
    transactions: list[dict],
    summary: dict | None = None,
    *,
    opening_balance=None,
    closing_balance=None,
    tolerance=EPS,
) -> dict:
    """Reconcile printed anchors without filling any missing row balances."""
    summary = summary or {}
    if opening_balance is None:
        opening_balance = summary.get("opening_balance")
    if closing_balance is None:
        closing_balance = summary.get("closing_balance")
    opening = _to_decimal(opening_balance)
    closing = _to_decimal(closing_balance)
    balances = [_to_decimal(_field(tx, "Balance", "balance")) for tx in transactions]
    signed = [_signed_amount(tx) for tx in transactions]
    prefix = [Decimal(0)]
    for amount in signed:
        prefix.append(prefix[-1] + amount)
    anchors = [index for index, balance in enumerate(balances) if balance is not None]

    missing_spans = []
    start = None
    for index in range(len(balances) + 1):
        balance = balances[index] if index < len(balances) else Decimal(0)
        if index < len(balances) and balance is None:
            start = index if start is None else start
        elif start is not None:
            missing_spans.append({"start": start, "end": index - 1, "length": index - start})
            start = None

    inferred = False
    first_anchor = anchors[0] if anchors else None
    if opening is None and first_anchor is not None:
        opening = balances[first_anchor] - prefix[first_anchor + 1]
        inferred = True

    details = []
    mismatches = []
    previous_anchor = None
    for index in anchors:
        start_index = 0 if previous_anchor is None else previous_anchor + 1
        previous_balance = opening if previous_anchor is None else balances[previous_anchor]
        expected_delta = None if previous_balance is None else prefix[index + 1] - prefix[start_index]
        expected = None if previous_balance is None else previous_balance + expected_delta
        actual = balances[index]
        detail = {
            "index": index,
            "actual_balance": actual,
            "expected_balance": expected,
            "actual_delta": None if previous_balance is None else actual - previous_balance,
            "expected_delta": expected_delta,
            "span_start": start_index,
            "span_end": index,
            "span_length": index - (previous_anchor if previous_anchor is not None else -1),
            "previous_anchor_index": previous_anchor,
        }
        details.append(detail)
        # The first inferred anchor defines the opening and is therefore not
        # an independent check. All later anchors remain independently tested.
        if expected is not None and not (inferred and previous_anchor is None) and abs(actual - expected) > tolerance:
            mismatches.append(detail.copy())
        previous_anchor = index

    computed_closing = None if opening is None else opening + prefix[-1]
    closing_mismatch = None
    if closing is not None and computed_closing is not None and abs(closing - computed_closing) > tolerance:
        closing_mismatch = {"expected_balance": computed_closing, "actual_balance": closing}
    return {
        "opening_balance": opening,
        "opening_inferred": inferred,
        "closing_balance": closing,
        "computed_closing_balance": computed_closing,
        "closing_mismatch": closing_mismatch,
        "anchors": details,
        "anchor_indices": anchors,
        "mismatches": mismatches,
        "missing_balance_spans": missing_spans,
        "rows_checked": len(anchors),
    }



def _compare(a, b):
    if a is None or b is None:
        return {"ok": None, "delta": None}
    delta = Decimal(str(a)) - Decimal(str(b))
    return {"ok": delta == 0, "delta": delta}


def _count_check(value, actual):
    if value is None:
        return {"ok": None, "expected": None, "actual": actual}
    parsed = _to_decimal(value)
    valid = not isinstance(value, bool) and parsed is not None and parsed >= 0 and parsed == parsed.to_integral_value()
    return {"ok": bool(valid and parsed == actual), "expected": int(parsed) if valid else value, "actual": actual}


def validate_and_autocorrect(transactions, summary=None, *, enable_autocorrect=False, printed_summary=None, source_activities=()):
    """Validate exact source values. The legacy entry point never autocorrects money.

    Retain the old keyword for internal callers and historical integrations;
    even an explicit True cannot authorize changing extracted evidence.
    """
    summary = summary or {}
    txs = [dict(row) for row in transactions]
    timeline = txs
    if source_activities:
        timeline = [*txs, *source_activities]
        if (any(type(row.get('source_order')) is not int for row in timeline)
                or {row['source_order'] for row in timeline} != set(range(1, len(timeline) + 1))):
            raise ValueError('Incomplete activity source order')
        timeline.sort(key=lambda row: row['source_order'])
    reconciliation = reconcile_balances(timeline, summary)
    source_indices = {id(row): index for index, row in enumerate(timeline)}
    transaction_indices = {source_indices[id(row)]: index for index, row in enumerate(txs)}
    by_index = {}
    unresolved = []
    for detail in reconciliation['mismatches']:
        affected = [transaction_indices[index] for index in range(detail['span_start'], detail['span_end'] + 1)
                    if index in transaction_indices]
        if not affected:
            continue
        for index in affected:
            by_index[index] = detail
        index = affected[-1]
        tx = txs[index]
        unresolved.append({
            'index': index, 'span_start': affected[0], 'span_end': index,
            'span_length': detail['span_length'],
            'date': _field(tx, 'Date', 'date'), 'description': _field(tx, 'Description', 'description'),
            'prev_balance': detail['actual_balance'] - detail['actual_delta'],
            'current_balance': detail['actual_balance'], 'expected_balance': detail['expected_balance'],
            'expected_signed_delta': detail['actual_delta'], 'actual_signed_delta': detail['expected_delta'],
            'delta_error': detail['actual_balance'] - detail['expected_balance'],
        })
    for index, tx in enumerate(txs):
        tx['Math_Mismatch_Flag'] = int(index in by_index)
        if index in by_index:
            tx['Correction_Reason'] = ('Printed amounts and balances do not reconcile. Check the source statement.'
                if by_index[index]['span_length'] == 1 else
                'This balance span does not reconcile; missing intermediate balances prevent identifying a single row.')
            tx['Correction_Rule'] = 'UNRESOLVED'

    debits = sum((_signed_amount(row) * -1 for row in txs if not _is_deposit(row)), Decimal(0))
    credits = sum((_signed_amount(row) for row in txs if _is_deposit(row)), Decimal(0))
    counts = {"transaction_count": len(timeline)}
    for key, count in (("debit_count", sum(not _is_deposit(row) for row in txs)),
                       ("credit_count", sum(_is_deposit(row) for row in txs))):
        if key in summary:
            counts[key] = count
    extracted = {key: _to_decimal(summary.get(key)) for key in
                 ("opening_balance", "closing_balance", "total_debits", "total_credits")}
    extracted.update({key: summary.get(key) for key in counts})
    computed = {"opening_balance": reconciliation["opening_balance"],
                "closing_balance": reconciliation["computed_closing_balance"],
                "total_debits": debits, "total_credits": credits, **counts,
                "closing_balance_from_last_row": next((_to_decimal(_field(row, "Balance", "balance"))
                    for row in reversed(txs) if _to_decimal(_field(row, "Balance", "balance")) is not None), None)}
    checks = {key: _compare(extracted[key], computed[key])
              for key in ("total_debits", "total_credits", "closing_balance")}
    checks.update({key: _count_check(extracted[key], value) for key, value in counts.items()})
    if source_activities:
        checks['source_activities'] = {'ok': not any(timeline[row['index']].get('activity_status')
                                                    for row in reconciliation['mismatches']),
                                       'count': len(source_activities)}
    failed = bool(unresolved) or any(check["ok"] is False for check in checks.values())
    printed_anchor = any(checks[name]["ok"] is True for name in ("opening_balance", "closing_balance", "total_debits", "total_credits") if name in checks)
    chain_only = (not failed and txs and not printed_anchor
                  and all(_to_decimal(_field(row, "Balance", "balance")) is not None for row in txs)
                  and not unresolved)
    if failed:
        status = "FAILED"
    elif chain_only:
        # Exact running balances, but the statement prints no opening, closing or totals.
        status = "BALANCES MATCH"
    elif checks["closing_balance"]["ok"] is True:
        status = "RECONCILED" if printed_summary is not None else "PASSED OK"
    else:
        status = "PARTIAL"
    checks["strict_rule"] = "exact_money_and_all_supplied_counts; closing_required_for_reconciled"
    report = {"validator_version": VALIDATOR_VERSION, "status": status,
              "rows_checked": reconciliation["rows_checked"], "auto_corrected_count": 0,
              "unresolved_mismatch_count": len(unresolved), "checks": checks,
              "extracted_summary": extracted, "computed_summary": computed,
              "corrections": [], "unresolved_rows": unresolved}
    if printed_summary is not None:
        report["normalized_summary"] = extracted
        report["extracted_summary"] = {key: printed_summary.get(key) if key in counts
            else _to_decimal(printed_summary.get(key)) for key in extracted}
        report["checks"]["summary_basis"] = "normalized_signed_reversals"
    return {"transactions": txs, "report": to_jsonable_python(report)}
