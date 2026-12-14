"""Normalize bank-statement date strings to DD/MM/YYYY."""

from __future__ import annotations

import re
from datetime import datetime

_DMY_SEP = re.compile(r"^(\d{1,2})([/.-])(\d{1,2})\2(\d{2}|\d{4})$")
_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_DDMMYYYY = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")


def normalize_to_dd_mm_yyyy(value: str | None) -> str | None:
    """
    Parse common bank formats and return DD/MM/YYYY (zero-padded).
    Supports: DD/MM/YYYY, DD.MM.YYYY, DD-MM-YYYY, YYYY-MM-DD; 2- or 4-digit year in DMY.
    Unparseable non-empty strings are returned stripped, unchanged.
    None or blank -> None.
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None

    m = _ISO.fullmatch(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            dt = datetime(y, mo, d)
            return f"{dt.day:02d}/{dt.month:02d}/{dt.year}"
        except ValueError:
            return s

    m = _DMY_SEP.fullmatch(s)
    if m:
        d, mo, ystr = int(m.group(1)), int(m.group(3)), m.group(4)
        y = int(ystr)
        if len(ystr) == 2:
            y += 2000 if y < 70 else 1900
        try:
            dt = datetime(y, mo, d)
            return f"{dt.day:02d}/{dt.month:02d}/{dt.year}"
        except ValueError:
            return s

    return s


def year_month_key_from_tx_date(value: str | None) -> str:
    """YYYY-MM for monthly grouping; empty if not parseable to DD/MM/YYYY."""
    n = normalize_to_dd_mm_yyyy(value)
    if not n:
        return ""
    m = _DDMMYYYY.fullmatch(n)
    if not m:
        return ""
    return f"{m.group(3)}-{m.group(2)}"
