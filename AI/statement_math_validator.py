from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pydantic_core import to_jsonable_python

EPS = Decimal('0.01')
TOTAL_EPS = Decimal('0.5')


def _to_decimal(val):
    if val is None or val == "":
        return None
    try:
        value = Decimal(str(val))
        return value if value.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None




def _is_deposit(tx: dict) -> bool:
    """Money direction is the ground truth (``Type`` = Deposit/Withdrawal).

    Falls back to the legacy voucher-type encoding when direction is absent so
    old rows without an explicit direction still classify correctly.
    """
    d = (tx.get("Type") or "").strip()
    if d == "Deposit":
        return True
    if d == "Withdrawal":
        return False
    v = (tx.get("Suggested_VoucherType") or "").strip()
    return v in ("Receipt", "Contra Deposit", "Deposit")


def _signed_amount(tx: dict) -> Decimal:
    amt = abs(_to_decimal(tx.get("Amount")) or Decimal(0))
    return amt if _is_deposit(tx) else -amt


def _set_type_from_sign(tx: dict, sign: Decimal) -> None:
    """Flip money direction. Only the default Payment/Receipt voucher follows the
    direction; an explicit Contra/Journal/Sales/Purchase classification is kept."""
    vch = (tx.get("Suggested_VoucherType") or "").strip()
    keep_vch = vch in ("Contra", "Journal", "Sales", "Purchase")
    if sign >= 0:
        tx["Type"] = "Deposit"
        if not keep_vch:
            tx["Suggested_VoucherType"] = "Receipt"
    else:
        tx["Type"] = "Withdrawal"
        if not keep_vch:
            tx["Suggested_VoucherType"] = "Payment"


def _try_correct_payment_receipt_from_balance(
    tx: dict,
    expected_delta: Decimal,
    amount: Decimal,
    *,
    enable_autocorrect: bool,
) -> bool:
    """
    When narration confuses the model (e.g. \"PAYMENT FROM PHONEPE\" on a deposit row),
    voucher_type can disagree with the running balance. If |Δbalance| equals the
    extracted amount, infer Receipt vs Payment from the sign of Δbalance.
    """
    if not enable_autocorrect or amount <= EPS:
        return False
    vch = (tx.get("Suggested_VoucherType") or "").strip()
    if vch not in ("Payment", "Receipt"):
        return False
    if abs(abs(expected_delta) - amount) > EPS:
        return False
    signed_amt = _signed_amount(tx)
    if abs(expected_delta - signed_amt) <= EPS:
        return False
    _set_type_from_sign(tx, expected_delta)
    signed_after = _signed_amount(tx)
    return abs(expected_delta - signed_after) <= EPS


def _ratio_matches_ocr_shift(amount: Decimal, expected_amount: Decimal) -> bool:
    if amount <= EPS or expected_amount <= EPS:
        return False
    ratio = expected_amount / amount
    shifts = [Decimal(value) for value in ('0.01', '0.1', '10', '100')]
    return any(abs(ratio - s) < Decimal('0.02') for s in shifts)


def _compare(a, b, tol=TOTAL_EPS):
    if a is None or b is None:
        return {"ok": None, "delta": None}
    delta = Decimal(str(a)) - Decimal(str(b))
    return {"ok": abs(delta) <= tol, "delta": round(delta, 2)}


def validate_and_autocorrect(
    transactions: list[dict],
    summary: dict | None = None,
    *,
    enable_autocorrect: bool = True,
) -> dict:
    """
    Validate running-balance math and auto-correct obvious OCR amount shifts.
    Returns corrected transactions and a statement-level validation report.
    """
    summary = summary or {}
    # Shallow row copies: we only mutate top-level keys on each tx dict.
    txs = [{**t} for t in transactions]

    corrections = []
    unresolved = []
    rows_checked = 0

    prev_balance = _to_decimal(summary.get("opening_balance"))
    if prev_balance is None:
        # Bootstrap from first row if opening balance not present:
        # opening ≈ current_balance - signed_amount
        for tx in txs:
            bal = _to_decimal(tx.get("Balance"))
            if bal is None:
                continue
            prev_balance = bal - _signed_amount(tx)
            break

    opening_balance_computed = prev_balance

    for idx, tx in enumerate(txs):
        curr_balance = _to_decimal(tx.get("Balance"))
        amount = abs(_to_decimal(tx.get("Amount")) or Decimal(0))
        if prev_balance is None or curr_balance is None:
            if curr_balance is not None:
                prev_balance = curr_balance
            continue

        rows_checked += 1
        expected_delta = curr_balance - prev_balance
        signed_amt = _signed_amount(tx)
        delta_err = expected_delta - signed_amt

        type_corrected = False
        if abs(delta_err) > EPS:
            type_corrected = _try_correct_payment_receipt_from_balance(
                tx,
                expected_delta,
                amount,
                enable_autocorrect=enable_autocorrect,
            )
            if type_corrected:
                signed_amt = _signed_amount(tx)
                delta_err = expected_delta - signed_amt

        row_ref_base = {
            "index": idx,
            "date": tx.get("Date"),
            "description": tx.get("Description"),
            "prev_balance": round(prev_balance, 2),
            "current_balance": round(curr_balance, 2),
            "amount_before": round(amount, 2),
        }

        if type_corrected and abs(delta_err) <= EPS:
            tx["Math_Corrected"] = 1
            tx["Math_Mismatch_Flag"] = 0
            tx["Correction_Reason"] = (
                "Running balance disagreed with voucher_type (e.g. narration said \"payment\" on a credit row); "
                "corrected using balance delta."
            )
            tx["Correction_Rule"] = "BALANCE_DELTA_VCH_TYPE_FIX"
            corrections.append(
                {
                    **row_ref_base,
                    "amount_after": round(amount, 2),
                    "reason": tx["Correction_Reason"],
                    "rule_id": tx["Correction_Rule"],
                }
            )
        elif abs(delta_err) > EPS:
            expected_amount = abs(expected_delta)
            row_ref = row_ref_base

            can_autocorrect = (
                enable_autocorrect
                and expected_amount > EPS
                and _ratio_matches_ocr_shift(amount, expected_amount)
            )
            if can_autocorrect:
                tx["Original_Amount"] = amount
                tx["Amount"] = round(expected_amount, 2)
                _set_type_from_sign(tx, expected_delta)
                tx["Math_Corrected"] = 1
                tx["Math_Mismatch_Flag"] = 0
                tx["Correction_Reason"] = "Running balance mismatch; OCR decimal/place-value shift auto-corrected."
                tx["Correction_Rule"] = "BALANCE_DELTA_OCR_SHIFT"
                corrections.append(
                    {
                        **row_ref,
                        "amount_after": round(expected_amount, 2),
                        "reason": tx["Correction_Reason"],
                        "rule_id": tx["Correction_Rule"],
                    }
                )
            else:
                tx["Math_Corrected"] = 0
                tx["Math_Mismatch_Flag"] = 1
                tx["Correction_Reason"] = "Row math mismatch; unable to auto-correct safely."
                tx["Correction_Rule"] = "UNRESOLVED"
                unresolved.append(
                    {
                        **row_ref,
                        "expected_signed_delta": round(expected_delta, 2),
                        "actual_signed_delta": round(signed_amt, 2),
                        "delta_error": round(delta_err, 2),
                    }
                )
        else:
            tx["Math_Corrected"] = int(tx.get("Math_Corrected") or 0)
            tx["Math_Mismatch_Flag"] = int(tx.get("Math_Mismatch_Flag") or 0)

        prev_balance = curr_balance

    # Debit/credit totals follow money direction, not the voucher classification —
    # a Contra/Journal can be either leg, so direction is the only reliable signal.
    computed_debits = round(
        sum(abs(_to_decimal(t.get("Amount")) or Decimal(0)) for t in txs if not _is_deposit(t)),
        2,
    )
    computed_credits = round(
        sum(abs(_to_decimal(t.get("Amount")) or Decimal(0)) for t in txs if _is_deposit(t)),
        2,
    )
    closing_from_last_balance = None
    for tx in reversed(txs):
        b = _to_decimal(tx.get("Balance"))
        if b is not None:
            closing_from_last_balance = round(b, 2)
            break

    # Math closing should reflect opening + credits - debits.
    # This catches intentional/accidental tx_type flips that don't alter the
    # raw running-balance column but do alter debit/credit classification.
    computed_closing = None
    if opening_balance_computed is not None:
        computed_closing = round(opening_balance_computed + computed_credits - computed_debits, 2)
    elif closing_from_last_balance is not None:
        # Fallback only when opening cannot be inferred.
        computed_closing = closing_from_last_balance

    extracted = {
        "opening_balance": _to_decimal(summary.get("opening_balance")),
        "closing_balance": _to_decimal(summary.get("closing_balance")),
        "total_debits": _to_decimal(summary.get("total_debits")),
        "total_credits": _to_decimal(summary.get("total_credits")),
        "transaction_count": summary.get("transaction_count"),
    }
    computed = {
        "opening_balance": round(opening_balance_computed, 2) if opening_balance_computed is not None else None,
        "closing_balance": computed_closing,
        "total_debits": computed_debits,
        "total_credits": computed_credits,
        "closing_balance_from_last_row": closing_from_last_balance,
    }

    check_debits = _compare(extracted["total_debits"], computed["total_debits"])
    check_credits = _compare(extracted["total_credits"], computed["total_credits"])
    check_closing = _compare(extracted["closing_balance"], computed["closing_balance"])
    header_checks = (check_debits, check_credits, check_closing)
    any_header_compare_failed = any(c["ok"] is False for c in header_checks)
    comparable_present = any(c["ok"] is not None for c in header_checks)
    all_comparable_pass = comparable_present and all(
        c["ok"] is True for c in header_checks if c["ok"] is not None
    )
    has_unresolved = len(unresolved) > 0

    # FAILED: row-level break, or any header field that *was* present disagreed with the grid.
    # PASSED OK: every comparable header check passes *and* closing_balance was extracted and
    # matched — without a verified statement closing total we only have internal row consistency.
    # PARTIAL: rows may reconcile (or not enough balance columns) but full statement totals not verified.
    if has_unresolved or any_header_compare_failed:
        status = "FAILED"
    elif all_comparable_pass and check_closing["ok"] is True:
        status = "PASSED OK"
    else:
        status = "PARTIAL"

    report = {
        "status": status,
        "rows_checked": rows_checked,
        "auto_corrected_count": len(corrections),
        "unresolved_mismatch_count": len(unresolved),
        "checks": {
            "total_debits": check_debits,
            "total_credits": check_credits,
            "closing_balance": check_closing,
            "strict_rule": "passed_ok_requires_closing_balance_match_and_all_comparable_header_checks",
        },
        "extracted_summary": extracted,
        "computed_summary": computed,
        "corrections": corrections,
        "unresolved_rows": unresolved,
    }
    return {"transactions": txs, "report": to_jsonable_python(report)}
