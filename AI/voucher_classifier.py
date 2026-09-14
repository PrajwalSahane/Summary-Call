"""Deterministic Contra voucher detection from bank narration text."""

from __future__ import annotations

import re
from typing import Iterable

CONTRA_VOUCHER_TYPE = "Contra"

# Cash deposit / credit-by-cash patterns (case-insensitive substring match).
CASH_DEPOSIT_KEYWORDS: tuple[str, ...] = (
    "CASH DEP",
    "CASH DEPOSIT",
    "CASH DEPOSITED",
    "BY CASH",
    "CASH IN",
    "CASH CR",
    "CASH CREDIT",
    "CASH PAID IN",
    "CDM DEP",
)

# Cash withdrawal / ATM patterns.
CASH_WITHDRAWAL_KEYWORDS: tuple[str, ...] = (
    "CASH WDL",
    "CASH WITHDRAWAL",
    "CASH WITHDRAW",
    "CASH PAID",
    "CASH OUT",
    "ATM WDL",
    "ATM WITHDRAWAL",
    "ATM CASH",
    "ATW",
    "ATW/SELF",
)

# Own-account / inter-account transfer patterns.
SELF_TRANSFER_KEYWORDS: tuple[str, ...] = (
    "TO SELF",
    "FROM SELF",
    "SELF TRF",
    "SELF TRANSFER",
    "SELF A/C",
    "SELF AC",
    "TRF TO SELF",
    "TRANSFER TO SELF",
    "OWN ACCOUNT",
    "OWN A/C",
    "OWN AC",
    "INTER ACCOUNT",
    "INT ACC",
    "A/C TO A/C",
    "AC TO AC",
    "ACCOUNT TO ACCOUNT",
    "SWEEP IN",
    "SWEEP OUT",
    "SWEEP TRF",
)

# Short tokens matched with word boundaries to reduce false positives.
_SHORT_WORD_PATTERNS: tuple[str, ...] = (
    r"\bATM\b",
    r"\bCDM\b",
    r"\bNWD\b",
    r"\bCWDR\b",
    r"\bSELF\b",
    r"\bSWEEP\b",
)

_RECLASSIFIABLE_TYPES: frozenset[str] = frozenset({"Payment", "Receipt"})


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").upper().strip())


def _contains_phrase(normalized: str, phrases: Iterable[str]) -> bool:
    return any(phrase in normalized for phrase in phrases)


def _contains_short_word(normalized: str) -> bool:
    return any(re.search(pattern, normalized) for pattern in _SHORT_WORD_PATTERNS)


def _contains_account_holder(normalized: str, account_holder: str | None) -> bool:
    holder = _normalize_text(account_holder or "")
    if len(holder) < 4:
        return False
    return holder in normalized


def is_contra(description: str, account_holder: str | None = None) -> bool:
    """Return True when narration indicates a bank↔cash or own-account Contra entry."""
    normalized = _normalize_text(description)
    if not normalized:
        return False
    if _contains_phrase(normalized, CASH_DEPOSIT_KEYWORDS):
        return True
    if _contains_phrase(normalized, CASH_WITHDRAWAL_KEYWORDS):
        return True
    if _contains_phrase(normalized, SELF_TRANSFER_KEYWORDS):
        return True
    if _contains_short_word(normalized):
        return True
    return _contains_account_holder(normalized, account_holder)


def classify_contra(description: str, account_holder: str | None = None) -> str | None:
    """Return 'Contra' when narration matches, else None."""
    return CONTRA_VOUCHER_TYPE if is_contra(description, account_holder) else None

