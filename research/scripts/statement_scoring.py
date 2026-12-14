"""Pure scoring for labelled statement rows.

The benchmark gold is the authority here.  Nothing in this module calls a
parser or fills a missing label from a candidate result.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
import re
import unicodedata


FIELDS = ("date", "amount", "direction", "balance", "description", "reference_number")
METADATA_FIELDS = (
    "bank_name", "account_number", "statement_start_date", "statement_end_date",
    "opening_balance", "closing_balance", "total_debits", "total_credits",
    "transaction_count", "debit_count", "credit_count",
)
def _norm(value):
    if value is None:
        return None
    return " ".join(unicodedata.normalize("NFC", str(value)).strip().split())


def _decimal(value):
    if value is None or value == "":
        return None
    try:
        value = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return value if value.is_finite() else None


def _rows(value):
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for name in ("transactions", "statement", "rows"):
        if isinstance(value.get(name), list):
            return value[name]
    nested = value.get("data")
    if isinstance(nested, dict):
        return _rows(nested)
    return []


def _containers(value):
    if not isinstance(value, dict):
        return ()
    result = [value]
    for name in ("metadata", "meta", "summary"):
        if isinstance(value.get(name), dict):
            result.append(value[name])
    return result


def _find(row, *names):
    for name in names:
        if name in row:
            return True, row[name]
    lowered = {str(key).lower(): value for key, value in row.items()}
    for name in names:
        if name.lower() in lowered:
            return True, lowered[name.lower()]
    return False, None


def _direction(value):
    text = _norm(value)
    if text is None:
        return None
    compact = text.lower().replace(".", "").replace(" ", "")
    if compact in {"cr", "credit", "deposit", "receipt", "received", "in", "income"}:
        return "Deposit"
    if compact in {"dr", "debit", "withdrawal", "payment", "paid", "out", "expense"}:
        return "Withdrawal"
    return text


def _date(value):
    # Gold schemas use both ISO and printed DD/MM/YYYY.  Conversion between
    # those two explicit forms is schema handling; comparison normalization
    # below deliberately does not alter punctuation or digits.
    text = _norm(value)
    if text is None:
        return None
    date = text[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?", text):
        return f"{date[8:]}/{date[5:7]}/{date[:4]}"
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)?", text, re.I):
        return date
    return text


def _canonical_row(row):
    if not isinstance(row, dict):
        return {}
    result = {}

    date_found, date_value = _find(row, "txn_posted_date", "posted_date", "date", "Date", "value_date")
    if date_found:
        result["date"] = _date(date_value)

    amount_found, amount_value = _find(row, "transaction_amount", "txn_amount")
    direction_found, direction_value = _find(row, "cr_dr", "dr_cr")
    # Agami Type 2 has one authoritative amount and CR/DR field.
    if not amount_found:
        amount_found, amount_value = _find(row, "amount", "Amount")
    debit_found, debit_value = _find(row, "debit", "Debit", "withdrawal")
    credit_found, credit_value = _find(row, "credit", "Credit", "deposit")
    if not amount_found and (debit_found or credit_found):
        debit = _decimal(debit_value) if debit_found else None
        credit = _decimal(credit_value) if credit_found else None
        if credit not in (None, Decimal(0)):
            amount_found, amount_value = True, abs(credit)
            direction_found, direction_value = True, "Deposit"
        elif debit is not None:
            amount_found, amount_value = True, abs(debit)
            direction_found, direction_value = True, "Withdrawal"
        elif credit is not None:
            amount_found, amount_value = True, abs(credit)
            direction_found, direction_value = True, "Deposit"
    if amount_found:
        result["amount"] = _decimal(amount_value)

    if not direction_found:
        direction_found, direction_value = _find(row, "direction", "Direction", "Type", "transaction_type")
    if direction_found:
        result["direction"] = _direction(direction_value)

    balance_found, balance_value = _find(row, "balance", "Balance", "available_balance", "running_balance")
    if balance_found:
        result["balance"] = _decimal(balance_value)
    reference_found, reference_value = _find(row, "reference_number", "reference", "ref", "cheque_no")
    if reference_found:
        # An explicit empty reference is a labelled empty value.  Omitting the
        # key remains the only way for gold to say that references are unknown.
        result["reference_number"] = reference_value
    description_found, description_value = _find(row, "description", "Description", "narration", "Narration", "particulars", "remarks")
    if description_found:
        result["description"] = description_value
    return result


def gold_rows(gold) -> list[dict]:
    """Return only labels present in the supplied gold rows.

    Descriptions and references are scored only when an explicit source key is
    present; absent text fields remain unverifiable.
    """
    return [_canonical_row(row) for row in _rows(gold) if isinstance(row, dict)]


def _candidate_rows(candidate) -> list[dict]:
    return [_canonical_row(row) for row in _rows(candidate) if isinstance(row, dict)]


def _field_equal(field, left, right):
    if field in {"amount", "balance"}:
        return _decimal(left) == _decimal(right)
    return _norm(left) == _norm(right)


def _financial_identity(row):
    return (
        _norm(row.get("date")),
        _norm(row.get("direction")),
        _decimal(row.get("amount")),
    )


def _alignment_identity(row):
    # Date and direction survive amount OCR errors and still align a changed
    # amount with its labelled row.  If both are absent, amount is the only
    # remaining useful stable identity.
    date, direction = _norm(row.get("date")), _norm(row.get("direction"))
    return (date, direction) if date is not None or direction is not None else (_decimal(row.get("amount")),)


def _align(candidate, expected):
    matcher = SequenceMatcher(
        a=[_alignment_identity(row) for row in candidate],
        b=[_alignment_identity(row) for row in expected],
        autojunk=False,
    )
    pairs = []
    missing = []
    extra = []
    same_length = len(candidate) == len(expected)
    for tag, ci, cj, gi, gj in matcher.get_opcodes():
        if tag == "equal":
            pairs.extend(zip(range(ci, cj), range(gi, gj)))
            continue
        # When counts agree, pair replacements positionally so field errors
        # such as a punctuation change in a date remain visible.  With a row
        # count difference, replacements are true extras and missing rows;
        # pairing them would hide duplicate multiplicity.  Amount errors
        # still align in either case because amount is excluded above.
        if same_length and cj - ci == gj - gi:
            pairs.extend((ci + n, gi + n) for n in range(cj - ci))
        else:
            extra.extend(range(ci, cj))
            missing.extend(range(gi, gj))
    return pairs, missing, extra


def _summary_value(gold, *names):
    for container in _containers(gold):
        found, value = _find(container, *names)
        if found:
            return _decimal(value)
    return None


_METADATA_ALIASES = {
    "bank_name": ("bank_name", "Bank_Name", "Account_Branch"),
    "account_number": ("account_number", "Account_Number", "account_no", "Account_No"),
    "statement_start_date": ("statement_start_date", "Statement_from_date", "from_date", "start_date"),
    "statement_end_date": ("statement_end_date", "Statement_to_date", "to_date", "end_date"),
    "opening_balance": ("opening_balance", "Opening_Balance", "opening"),
    "closing_balance": ("closing_balance", "Closing_Balance", "closing"),
    "total_debits": ("total_debits", "Total_Debits", "debit_total"),
    "total_credits": ("total_credits", "Total_Credits", "credit_total"),
    "transaction_count": ("transaction_count", "Transaction_Count"),
    "debit_count": ("debit_count", "Debit_Count"),
    "credit_count": ("credit_count", "Credit_Count"),
}


def _metadata(value):
    result = {}
    for field in METADATA_FIELDS:
        for container in _containers(value):
            found, raw = _find(container, *_METADATA_ALIASES[field])
            if found:
                if field in {"statement_start_date", "statement_end_date"}:
                    result[field] = _date(raw)
                elif field in {"bank_name", "account_number"}:
                    result[field] = raw
                else:
                    result[field] = _decimal(raw)
                break
    return result


def _metadata_equal(field, left, right):
    if field in {"bank_name", "account_number"}:
        return _norm(left) == _norm(right)
    if field in {"statement_start_date", "statement_end_date"}:
        return _date(left) == _date(right)
    return _decimal(left) == _decimal(right)


def _label_defects(expected, gold):
    defects = []
    opening = _summary_value(gold, "opening_balance", "opening", "beginning_balance")
    previous_index = None
    previous_balance = opening
    span_total = Decimal(0)
    span_known = opening is not None
    zero_indices = []
    for index, row in enumerate(expected):
        amount = _decimal(row.get("amount")) if "amount" in row else None
        direction = row.get("direction") if "direction" in row else None
        signed = None
        if amount is not None and direction in ("Deposit", "Withdrawal"):
            signed = amount if direction == "Deposit" else -amount
            span_total += signed
            if amount == 0:
                zero_indices.append(index)
        else:
            span_known = False
        balance = _decimal(row.get("balance")) if "balance" in row else None
        if "balance" not in row or balance is None:
            continue
        if previous_balance is not None and span_known:
            expected_balance = previous_balance + span_total
            if expected_balance != balance:
                reason = "zero_amount_source_anomaly" if zero_indices else "balance_mismatch"
                defects.append({
                    "index": index,
                    "previous_anchor": previous_index,
                    "expected": expected_balance,
                    "actual": balance,
                    "reason": reason,
                    **({"zero_amount_indices": list(zero_indices)} if zero_indices else {}),
                })
        previous_index = index
        previous_balance = balance
        span_total = Decimal(0)
        span_known = True
        zero_indices = []
    closing = _summary_value(gold, "closing_balance", "closing", "ending_balance")
    if closing is not None and previous_balance is not None and expected and span_known:
        expected_closing = previous_balance + span_total
        if expected_closing != closing:
            defects.append({"index": len(expected) - 1, "expected": expected_closing, "actual": closing, "reason": "closing_balance_mismatch"})
    return defects


def _source_defects(gold):
    """Find contradictions in source columns before canonicalization."""
    defects = []
    for index, row in enumerate(_rows(gold)):
        if not isinstance(row, dict):
            continue
        debit_found, debit_value = _find(row, "debit", "Debit", "withdrawal")
        credit_found, credit_value = _find(row, "credit", "Credit", "deposit")
        debit, credit = _decimal(debit_value) if debit_found else None, _decimal(credit_value) if credit_found else None
        if debit not in (None, Decimal(0)) and credit not in (None, Decimal(0)):
            defects.append({"index": index, "reason": "conflicting_debit_credit_labels", "debit": debit, "credit": credit})
    return defects


def _zero_amount_defects(expected, defects):
    existing = {item.get("index") for item in defects if item.get("reason") == "zero_amount_source_anomaly"}
    return defects + [
        {"index": index, "reason": "zero_amount_source_anomaly"}
        for index, row in enumerate(expected)
        if index not in existing and _decimal(row.get("amount")) == 0
    ]


def score(candidate, gold) -> dict:
    expected = gold_rows(gold)
    actual = _candidate_rows(candidate)
    expected_metadata = _metadata(gold)
    actual_metadata = _metadata(candidate)
    result = {
        "scorable": bool(expected and any(row for row in expected)),
        "gold_rows": len(expected),
        "candidate_rows": len(actual),
        "known_incorrect": False,
        "row_order_exact": False,
        "field_matches": {field: 0 for field in FIELDS},
        "field_mismatches": {field: 0 for field in FIELDS},
        "unverified_fields": {field: sum(field not in row for row in expected) for field in FIELDS},
        "missing_rows": 0,
        "extra_rows": 0,
        "missing_details": [],
        "extra_details": [],
        "label_defects": _zero_amount_defects(
            expected, _label_defects(expected, gold) + _source_defects(gold)
        ),
        "metadata_matches": {},
        "metadata_mismatches": {},
        "unverified_metadata": [field for field in METADATA_FIELDS if field not in expected_metadata],
    }
    for field, expected_value in expected_metadata.items():
        if field in actual_metadata and _metadata_equal(field, actual_metadata[field], expected_value):
            result["metadata_matches"][field] = 1
        else:
            result["metadata_mismatches"][field] = 1
    result["known_incorrect"] = bool(result["metadata_mismatches"])
    if not result["scorable"]:
        return result

    pairs, missing, extra = _align(actual, expected)
    result["missing_rows"] = len(missing)
    result["extra_rows"] = len(extra)
    result["missing_details"] = [expected[index] for index in missing]
    result["extra_details"] = [actual[index] for index in extra]
    result["row_order_exact"] = (
        len(actual) == len(expected)
        and all(_financial_identity(actual[index]) == _financial_identity(expected[index]) for index in range(len(expected)))
    )
    for candidate_index, gold_index in pairs:
        candidate_row, gold_row = actual[candidate_index], expected[gold_index]
        for field in FIELDS:
            if field not in gold_row:
                continue
            if field in candidate_row and _field_equal(field, candidate_row[field], gold_row[field]):
                result["field_matches"][field] += 1
            else:
                result["field_mismatches"][field] += 1
    result["known_incorrect"] = bool(
        result["label_defects"]
        or result["missing_rows"]
        or result["extra_rows"]
        or any(result["field_mismatches"].values())
        or not result["row_order_exact"]
    )
    result["known_incorrect"] = result["known_incorrect"] or bool(result["metadata_mismatches"])
    return result


__all__ = ("gold_rows", "score")
