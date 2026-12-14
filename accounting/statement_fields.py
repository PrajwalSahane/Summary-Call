"""Strict source-field parsing shared by local statement readers."""
import contextvars
import re
from contextlib import contextmanager
from datetime import date as _date
from datetime import datetime
from decimal import Decimal, InvalidOperation

_MONTHS = {name.lower(): number for number, name in enumerate(
    ("", "January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"), start=0
)}
_MONTHS.update({name[:3].lower(): number for name, number in _MONTHS.items() if name})
_MONTH_TOKEN = '(?:' + '|'.join(sorted((name for name in _MONTHS if name), key=len, reverse=True)) + ')'
_DATE_CORE = (
    r"(?:"
    r"\d{4}[/.-]\d{1,2}[/.-]\d{1,2}"
    r"|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?[ /.\-]+{_MONTH_TOKEN}[ /.\-,]+\d{{2,4}}"
    rf"|{_MONTH_TOKEN}[ /.\-]+\d{{1,2}}(?:st|nd|rd|th)?,?[ /.\-]+\d{{2,4}}"
    r")"
)
_DATE_TIME = r"(?:[ T]+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)?"
# Keep this finditer-compatible for statement_metadata while refusing dates
# embedded in identifiers or swallowing arbitrary timestamp text.
DATE_TOKEN = re.compile(rf"(?<![\w]){_DATE_CORE}{_DATE_TIME}(?![\w])", re.I)

_NUMBER = r"(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,3}(?:,\d{2})+,\d{3})"
MONEY_TOKEN = re.compile(
    rf"(?<![\w.])(?:[+\-−﹣－]?(?:₹|INR|RS\.?)?\s*{_NUMBER}(?:\.\d{{1,2}})?"
    rf"|{_NUMBER}(?:\.\d{{1,2}})?[+\-−﹣－]?)(?:\s*(?:CR|DR)\.?|\s*\((?:CR|DR)\.?\))?(?![\w.])",
    re.I,
)

_CURRENCY_PREFIX = re.compile(r"^(?:₹|INR|RS\.?)\s*", re.I)
_CURRENCY_SUFFIX = re.compile(r"\s*(?:INR|RS\.?)$", re.I)
_DIRECTION = {
    "debit": "Withdrawal", "dr": "Withdrawal", "withdrawal": "Withdrawal",
    "withdrawals": "Withdrawal", "payment": "Withdrawal", "paidout": "Withdrawal",
    "credit": "Deposit", "cr": "Deposit", "deposit": "Deposit",
    "deposits": "Deposit", "receipt": "Deposit", "paidin": "Deposit",
}
_MINUS = "-−﹣－"
_PLUS = "+"
_MISSING_MONEY = ("", "-", "—", "–", "−")


def _year(value):
    if len(value) == 4:
        return int(value)
    if len(value) == 2:
        return 2000 + int(value) if int(value) <= 68 else 1900 + int(value)
    return None


def _date_value(day, month, year):
    try:
        return datetime(_year(year) if year else 1, int(month), int(day)).date()
    except (TypeError, ValueError):
        return None


# Document-level numeric date order. Day-first is the default; month-first is
# only selected when a whole document/column proves it (see detect_day_first).
_DAY_FIRST = contextvars.ContextVar('statement_day_first', default=True)
_NUMERIC_DATE = re.compile(r"(?<![\w/.-])(\d{1,2})([/.-])(\d{1,2})\2(\d{2}|\d{4})(?![\w/.-])")


@contextmanager
def date_order(day_first):
    token = _DAY_FIRST.set(bool(day_first))
    try:
        yield
    finally:
        _DAY_FIRST.reset(token)


def detect_day_first(texts):
    """True unless numeric dates consistently prove MM/DD order.

    Month-first is chosen only when some date has second component > 12 with
    first <= 12 and no date has first component > 12. Conflicting evidence keeps
    the strict day-first default, so impossible dates stay unparsed and blocked.
    """
    first_big = second_big = False
    for text in texts:
        for match in _NUMERIC_DATE.finditer(str(text or '')):
            first, second = int(match.group(1)), int(match.group(3))
            if first > 12:
                first_big = True
            if second > 12 and first <= 12:
                second_big = True
    return not (second_big and not first_big)


def detect_day_first_pdf(file_path):
    try:
        import fitz
        with fitz.open(file_path) as document:
            return detect_day_first(page.get_text() for page in document)
    except Exception:
        return True


def _parse_date_parts(text, *, day_first):
    text = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", text.strip(), flags=re.I)
    text = re.sub(r"\s*,\s*", " ", text).strip()
    text = re.sub(r"\s*([/.-])\s*", r"\1", text)
    numeric = re.fullmatch(r"(\d{1,4})([/.-])(\d{1,2})\2(\d{1,4})", text)
    if numeric:
        first, _, second, third = numeric.groups()
        if len(first) == 4:
            return int(third), int(second), first
        if len(third) not in (2, 4):
            return None
        return (int(first), int(second), third) if day_first else (int(second), int(first), third)

    named = re.fullmatch(r"(\d{1,2})[ /.\-]+([A-Za-z]{3,9})[ /.\-]+(\d{2,4})", text)
    if named:
        day, month, year = named.groups()
        return int(day), _MONTHS.get(month.lower()), year
    named = re.fullmatch(r"([A-Za-z]{3,9})[ /.\-]+(\d{1,2})[ /.\-]+(\d{2,4})", text)
    if named:
        month, day, year = named.groups()
        return int(day), _MONTHS.get(month.lower()), year

    yearless = re.fullmatch(r"(\d{1,2})([/.-])(\d{1,2})", text)
    if yearless:
        first, _, second = yearless.groups()
        return (int(first), int(second), None) if day_first else (int(second), int(first), None)
    yearless = re.fullmatch(r"(\d{1,2})[ /.\-]+([A-Za-z]{3,9})", text)
    if yearless:
        day, month = yearless.groups()
        return int(day), _MONTHS.get(month.lower()), None
    yearless = re.fullmatch(r"([A-Za-z]{3,9})[ /.\-]+(\d{1,2})", text)
    if yearless:
        month, day = yearless.groups()
        return int(day), _MONTHS.get(month.lower()), None
    return None


def _split_date_time(text):
    match = re.search(
        r"(?:[ T]+)(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*([AP]M))?$",
        text,
        re.I,
    )
    if not match:
        return text, None
    hour, minute, second, ampm = match.groups()
    return text[:match.start()], (int(hour), int(minute), int(second or 0), (ampm or "").upper())


def _valid_clock(clock):
    hour, minute, second, ampm = clock
    if ampm:
        return 1 <= hour <= 12 and 0 <= minute <= 59 and 0 <= second <= 59
    return 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59


def _explicit_date(value, *, day_first):
    text = re.sub(r"\s+", " ", str(value or "").strip())
    date_text, clock = _split_date_time(text)
    parts = _parse_date_parts(date_text, day_first=day_first)
    if not parts or parts[2] is None or parts[1] is None:
        return None
    day, month, year = parts
    result = _date_value(day, month, year)
    if result is None:
        return None
    if clock:
        hour, minute, second, ampm = clock
        if not _valid_clock(clock):
            return None
        if ampm:
            hour = hour % 12 + (12 if ampm == "PM" else 0)
        try:
            datetime(result.year, result.month, result.day, hour, minute, second)
        except ValueError:
            return None
    return result


def _period_dates(period, *, day_first):
    if not isinstance(period, (tuple, list)) or len(period) != 2:
        return None
    start = _explicit_date(period[0], day_first=day_first)
    end = _explicit_date(period[1], day_first=day_first)
    if start is None or end is None or start > end:
        return None
    return start, end


def parse_date(value, *, period=None, day_first=None):
    """Return a canonical DD/MM/YYYY date, or None for uncertain source text."""
    if day_first is None:
        day_first = _DAY_FIRST.get()
    if isinstance(value, datetime):
        result = value.date()
    elif isinstance(value, _date):
        result = value
    else:
        result = _explicit_date(value, day_first=bool(day_first))
        if result is None:
            text = re.sub(r"\s+", " ", str(value or "").strip())
            date_text, clock = _split_date_time(text)
            if clock and not _valid_clock(clock):
                return None
            parts = _parse_date_parts(date_text, day_first=bool(day_first))
            if not parts or parts[2] is not None or parts[1] is None:
                return None
            bounds = _period_dates(period, day_first=bool(day_first))
            if bounds is None:
                return None
            start, end = bounds
            candidates = []
            for year in range(start.year, end.year + 1):
                candidate = _date_value(parts[0], parts[1], str(year))
                if candidate is not None and start <= candidate <= end:
                    candidates.append(candidate)
            result = candidates[0] if len(candidates) == 1 else None
    if result is None:
        return None
    bounds = _period_dates(period, day_first=bool(day_first)) if period is not None else None
    if period is not None and bounds is None:
        return None
    if bounds and not bounds[0] <= result <= bounds[1]:
        return None
    return result.strftime("%d/%m/%Y")


def _strip_currency(text):
    text = _CURRENCY_PREFIX.sub("", text, count=1)
    text = _CURRENCY_SUFFIX.sub("", text, count=1)
    return text.strip()


def parse_money(value, *, blank=None):
    """Parse a finite, at-most-two-decimal source amount without guessing."""
    text = str(value if value is not None else "").strip()
    if text in _MISSING_MONEY:
        return blank
    text = text.replace("−", "-").replace("﹣", "-").replace("－", "-")

    # "100.00 Dr", "100.00Cr.", and parenthesized "12,345.00(Dr)" direction suffixes.
    suffix = re.search(r"\s*(?:\((CR|DR)\.?\)|(CR|DR)\.?)\s*$", text, re.I)
    marker = None
    if suffix:
        marker = -1 if (suffix.group(1) or suffix.group(2)).upper() == "DR" else 1
        text = text[:suffix.start()].rstrip()
    text = _strip_currency(text)

    parenthesized = text.startswith("(") or text.endswith(")")
    if parenthesized:
        if not (text.startswith("(") and text.endswith(")")):
            return None
        text = text[1:-1].strip()
        paren_sign = -1
    else:
        paren_sign = None
    text = _strip_currency(text)

    if not text:
        return None

    prefix_sign = None
    if text[:1] in _PLUS + _MINUS:
        prefix_sign = -1 if text[0] in _MINUS else 1
        text = _strip_currency(text[1:].strip())
        if not text:
            return None
    trailing_sign = None
    if text[-1:] in _PLUS + _MINUS:
        trailing_sign = -1 if text[-1] in _MINUS else 1
        text = text[:-1].strip()
    signs = [sign for sign in (marker, paren_sign, prefix_sign, trailing_sign) if sign is not None]
    if signs and any(sign != signs[0] for sign in signs):
        return None
    if not re.fullmatch(rf"{_NUMBER}(?:\.\d{{1,2}})?", text):
        return None
    try:
        amount = Decimal(text.replace(",", "")).quantize(Decimal(".01"))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or abs(amount) >= Decimal("10000000000000000"):
        return None
    sign = signs[0] if signs else 1
    return -abs(amount) if sign < 0 else abs(amount)


def _direction(value):
    key = re.sub(r"[^a-z]+", "", str(value or "").lower())
    return _DIRECTION.get(key)


def parse_column_money(value, column, *, blank=None):
    """A numeric sign is relative to its debit/credit column, including reversals."""
    if column not in ('debit', 'credit'):
        return None
    text = str(value if value is not None else '').strip()
    marker = re.search(r'\s*(CR|DR)\.?\s*$', text, re.I)
    if marker:
        if marker[1].upper() != ('DR' if column == 'debit' else 'CR'):
            return None
        text = text[:marker.start()].strip()
    amount = parse_money(text, blank=blank)
    # A signed reversal plus an absolute Dr/Cr marker has two competing
    # direction conventions. A plain column-relative minus is unambiguous.
    if marker and (amount is None or amount < 0):
        return None
    return amount


def parse_amount(value, direction=None, *, signed=False):
    """Return ``(positive amount, Withdrawal|Deposit)`` when direction is proven."""
    explicit_direction = _direction(direction) if direction is not None else None
    if direction is not None and explicit_direction is None:
        return None
    amount = parse_money(value)
    if amount is None or amount == 0:
        return None
    text = str(value or "").strip().replace("−", "-").replace("﹣", "-").replace("－", "-")
    marker = re.search(r"\s*(?:\((?:CR|DR)\.?\)|(?:CR|DR)\.?)\s*$", text, re.I)
    sign_proven = bool(marker or re.match(r"^[+(\-−﹣－]", text) or re.search(r"[+\-−﹣－]\s*$", text) or text.startswith("("))
    sign_direction = "Withdrawal" if amount < 0 else "Deposit"
    if explicit_direction:
        if sign_proven and explicit_direction != sign_direction:
            return None
        return abs(amount), explicit_direction
    if not sign_proven or not signed:
        return None
    return abs(amount), sign_direction


def lines(words):
    """Cluster source words by baseline without interleaving multiline rows."""
    grouped = []
    for word in sorted(words, key=lambda w: (w['top'], w['x0'])):
        cy = (word['top'] + word['bottom']) / 2
        if grouped:
            seed = grouped[-1][0]
            sy = (seed['top'] + seed['bottom']) / 2
            tolerance = max(2, min(word['bottom'] - word['top'], seed['bottom'] - seed['top']) * .45)
            if abs(cy - sy) <= tolerance:
                grouped[-1].append(word)
                continue
        grouped.append([word])
    return [sorted(row, key=lambda w: w['x0']) for row in grouped]


def row_has_date(row, *, max_gap=12):
    """True when a line holds a date, including one split across adjacent words
    ("Apr", "1,", "2026" / "1", "Apr", "2026" / "1st", "Apr", "2026")."""
    if any(parse_date(w['text']) for w in row):
        return True
    ordered = sorted(row, key=lambda w: w['x0'])
    for size in (2, 3):
        for i in range(len(ordered) - size + 1):
            window = ordered[i:i + size]
            if all(b['x0'] - a['x1'] <= max_gap for a, b in zip(window, window[1:])) and parse_date(' '.join(w['text'] for w in window)):
                return True
    return False
