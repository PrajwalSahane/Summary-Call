"""Read explicit statement labels; unknown metadata never comes from transactions."""
import math
import re

from accounting.statement_fields import DATE_TOKEN, lines, parse_date, parse_money

SUMMARY_FIELDS = ('statement_start_date', 'statement_end_date', 'opening_balance', 'closing_balance',
                  'total_debits', 'total_credits', 'transaction_count', 'debit_count', 'credit_count')
LABELS = {
    'account_number': ('account number', 'account no', 'a c number', 'a c no', 'acct no', 'acct number'),
    'bank_name': ('bank name',),
    'account_holder': ('account holder', 'account holder name', 'customer name'),
    'branch': ('account branch', 'branch name'),
    'ifsc': ('ifsc', 'ifsc code'),
    'currency': ('currency',),
    'period': ('statement period', 'statement for the period', 'period from'),
    'statement_start_date': ('statement start date', 'from date', 'start date'),
    'statement_end_date': ('statement end date', 'to date', 'end date'),
    'opening_balance': ('opening balance', 'opening bal', 'beginning balance'),
    'closing_balance': ('closing balance', 'closing bal', 'ending balance'),
    'total_debits': ('total debit amount', 'total debits', 'total debit', 'total withdrawals', 'debit total'),
    'total_credits': ('total credit amount', 'total credits', 'total credit', 'total deposits', 'credit total'),
    'transaction_count': ('total transaction count', 'transaction count', 'number of transactions', 'total transactions'),
    'debit_count': ('total debit count', 'debit count', 'dr count', 'number of debits'),
    'credit_count': ('total credit count', 'credit count', 'cr count', 'number of credits'),
    'boundary': ('account type', 'account status', 'customer id', 'branch code', 'micr', 'address', 'nominee', 'email', 'mobile'),
}
SUMMARY_SHORT = {'debits': 'total_debits', 'credits': 'total_credits'}


def _tokens(text):
    text = re.sub(r'(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])', ' ', text)
    return re.findall(r'[a-z0-9]+', text.lower())


def _expanded(words):
    result = []
    for word in words:
        coords = [word.get(k) for k in ('x0', 'top', 'x1', 'bottom')]
        if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in coords) or coords[0] >= coords[2] or coords[1] >= coords[3]:
            raise ValueError('Invalid metadata source geometry')
        confidence = word.get('confidence', 1)
        if not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError('Invalid metadata confidence')
        text = word['text']
        for match in re.finditer(r'\([^()]+\)|[^:\s()]+', text):
            token = match.group()
            x0 = word['x0'] + (word['x1'] - word['x0']) * match.start() / len(text)
            x1 = word['x0'] + (word['x1'] - word['x0']) * match.end() / len(text)
            compact_pattern = r'(?i)(?:account\s*(?:number|no)|acct\s*(?:number|no)|a/?c\s*(?:number|no))[.:#-]*([0-9Xx*•][0-9Xx*•-]*)'
            compact = re.fullmatch(
                compact_pattern,
                token,
            )
            if not compact:
                compact = re.fullmatch(r'(?i)(?:no|number)[.:#-]*([0-9Xx*•][0-9Xx*•-]*)', token)
            if compact:
                split_at = compact.start(1)
                label_x1 = x0 + (x1 - x0) * split_at / len(token)
                result.append({**word, 'text': token[:split_at], 'confidence': confidence, 'x0': x0, 'x1': label_x1})
                result.append({**word, 'text': token[split_at:], 'confidence': confidence, 'x0': label_x1, 'x1': x1})
            else:
                embedded = re.search(compact_pattern, token)
                if embedded:
                    parts = ((0, embedded.start()), (embedded.start(), embedded.start(1)),
                             (embedded.start(1), embedded.end(1)), (embedded.end(1), len(token)))
                    for start, end in parts:
                        if start == end:
                            continue
                        part_x0 = x0 + (x1 - x0) * start / len(token)
                        part_x1 = x0 + (x1 - x0) * end / len(token)
                        result.append({**word, 'text': token[start:end], 'confidence': confidence, 'x0': part_x0, 'x1': part_x1})
                else:
                    result.append({**word, 'text': token, 'confidence': confidence, 'x0': x0, 'x1': x1})
    return result


def _occurrences(row, in_summary):
    tokens, owners = [], []
    for index, word in enumerate(row):
        parts = _tokens(word['text'])
        tokens.extend(parts)
        owners.extend([index] * len(parts))
    labels = [(field, tuple(label.split())) for field, phrases in LABELS.items() for label in phrases]
    if in_summary and 'turnover' not in tokens:
        labels += [(field, (label,)) for label, field in SUMMARY_SHORT.items()]
    matches = []
    occupied = set()
    for field, phrase in sorted(labels, key=lambda item: len(item[1]), reverse=True):
        for start in range(len(tokens) - len(phrase) + 1):
            indices = set(range(start, start + len(phrase)))
            if tuple(tokens[start:start + len(phrase)]) == phrase and not occupied & indices:
                matches.append((owners[start], owners[start + len(phrase) - 1], field))
                occupied.update(indices)
    return sorted(matches)


def _dates(words):
    return [value for match in DATE_TOKEN.finditer(' '.join(w['text'] for w in words)) if (value := parse_date(match.group()))]


def _number(words, field):
    words = [w for w in words if w['text'].strip(' :')]
    if not words or any(w.get('confidence', 1) < .95 for w in words):
        return None
    text = ' '.join(w['text'].strip(' :') for w in words)
    if field.endswith('count'):
        return int(text.replace(',', '')) if re.fullmatch(r'\d[\d,]{0,8}', text) else None
    negative = text.startswith('(') and text.endswith(')')
    if negative:
        text = text[1:-1]
    value = parse_money(text)
    return -abs(value) if negative and value is not None else value


def _value(words, field):
    if not words or any(w.get('confidence', 1) < .95 for w in words):
        return None
    clean = [w['text'].strip(' :;,') for w in words]
    clean = [text for text in clean if text]
    if not clean:
        return None
    if field == 'account_number':
        account = []
        for text in clean:
            if (not re.fullmatch(r'[A-Za-z\d*•-]+', text)
                    or not (re.search(r'\d', text) or re.fullmatch(r'[Xx*•-]+', text))):
                break
            account.append(text)
        result = ' '.join(account)
        return result if sum(c.isdigit() for c in result) >= 4 and len(result) <= 40 else None
    if field in ('account_holder', 'branch'):
        text = ' '.join(clean)
        return text if len(text) <= 200 else None
    if field == 'ifsc':
        text = ''.join(clean).upper()
        return text if re.fullmatch(r'[A-Z]{4}0[A-Z0-9]{6}', text) else None
    if field == 'currency':
        text = ''.join(clean).upper()
        return 'INR' if text in ('INR', 'RS', 'RS.', '₹') else text
    if field == 'bank_name':
        text = ' '.join(clean)
        return text if re.fullmatch(r'[A-Za-z& .-]+', text) and len(text) <= 100 else None
    if field in ('period', 'statement_start_date', 'statement_end_date'):
        return _dates(words)
    return _number(words, field)


def _ambiguous_integer(words, field, label_words):
    """Return an unqualified whole-number debit/credit total candidate.

    Some statements print ``TotalDebits: 112`` and ``TotalCredits: 41`` as
    counts.  Without an explicit amount label or monetary marker, treating
    those values as money would silently create a false printed total.
    """
    if field not in ('total_debits', 'total_credits') or 'amount' in _tokens(' '.join(w['text'] for w in label_words)):
        return None
    raw = ' '.join(w['text'].strip(' :;,') for w in words).strip()
    if not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)', raw):
        return None
    parsed = _number(words, field)
    if parsed is None:
        return None
    return {'raw': raw, 'parsed': parsed, 'unit': 'unknown'}


TEXT_IDENTITY_FIELDS = ('account_holder', 'bank_name', 'branch')
# Header labels that commonly share a line with the previous value, e.g.
# "Account Holder: PRAJWAL TRADERS   Branch: PUNE CAMP".
_ADJACENT_LABEL = re.compile(
    r'\s*[|,;]?\s*\b(?:branch(?:\s+(?:name|code|address))?|ifsc(?:\s+code)?|micr(?:\s+code)?|'
    r'account\s*(?:no|number|type)|a/?c\s*(?:no|number)?|acct\s*(?:no|number)|customer\s*(?:id|no)|cust\s*id|cif(?:\s*no)?|'
    r'statement\s*(?:period|date|from)|period|currency|address|phone|mobile|email|nominee|ckyc|pan|gstin)\b\.?\s*[:\-]?.*$',
    re.I)


def clean_text_metadata(field, value):
    """Trim same-line header labels swallowed into a text identity value."""
    if field not in TEXT_IDENTITY_FIELDS or not isinstance(value, str):
        return value
    text = re.sub(r'\s+', ' ', value).strip()
    for _ in range(3):
        trimmed = _ADJACENT_LABEL.sub('', text).strip(' :-|,;')
        if not trimmed or trimmed == text:
            break
        text = trimmed
    return text or value


def _same_text_identity(field, left, right):
    def norm(v):
        return re.sub(r'\blimited\b', 'ltd', ' '.join(_tokens(clean_text_metadata(field, v))))
    a, b = norm(left), norm(right)
    if a == b:
        return True
    if not a or not b:
        return False
    short, long_ = sorted((a.split(), b.split()), key=len)
    # Containment on whole tokens, e.g. "PUNE CAMP" vs "PUNE CAMP BRANCH".
    return len(short) >= 2 and any(long_[i:i + len(short)] == short for i in range(len(long_) - len(short) + 1))


def record_metadata(result, field, value):
    """Native and guided labels share the same conflict rules."""
    if value in (None, '', []):
        return
    target = result['summary'] if field in SUMMARY_FIELDS else result
    existing = target.get(field)
    def comparable(v):
        return re.sub(r'\s+', '', v) if field == 'account_number' else (re.sub(r'\blimited\b', 'ltd', ' '.join(_tokens(v))) if isinstance(v, str) else v)
    if existing in (None, ''):
        target[field] = clean_text_metadata(field, value)
    elif field in TEXT_IDENTITY_FIELDS and isinstance(existing, str) and isinstance(value, str):
        if not _same_text_identity(field, existing, value):
            conflicts = {item['field'] for item in result.get('conflicts', [])}
            result['conflicts'] = [{'field': key} for key in sorted(conflicts | {field})]
    elif comparable(existing) != comparable(value):
        conflicts = {item['field'] for item in result.get('conflicts', [])}
        result['conflicts'] = [{'field': key} for key in sorted(conflicts | {field})]


def extract_metadata(pages):
    result = {'account_number': '', 'bank_name': '', 'summary': {k: None for k in SUMMARY_FIELDS}}
    candidates = {}
    unresolved_summary = False

    for page in pages:
        grouped = lines(_expanded(page.get('words', [])))
        in_summary = False
        for ri, row in enumerate(grouped):
            text = ' '.join(w['text'] for w in row)
            lower = ' '.join(_tokens(text))
            if re.search(r'statement\s*summary|summary for account', lower):
                in_summary = True
            # Bank mastheads contain only a bank title, not customer or branch text.
            title = ' '.join(_tokens(text))
            in_header = any(min(w['top'] for w in row) < bottom and max(w['bottom'] for w in row) > top
                            for top, bottom in page.get('header_regions', []))
            if not in_header and min(w['top'] for w in row) < min(180, page['height'] * .22) and re.search(r'\bbank\b', title, re.I):
                if not re.search(r'account|holder|branch|statement|address|customer|welcome|team|sincerely|sincerly|bank name|trading|services|\bmr\b|\bmrs\b|\bms\b', title, re.I) and len(title.split()) <= 8 and not re.search(r'\d|:', text):
                    record_metadata(result, 'bank_name', _value(row, 'bank_name'))
            dates = _dates(row)
            if len(dates) == 2 and re.search(r'\bperiod\b|\bfrom\b.*\bto\b', lower) and not re.search(r'\b(?:payment|transfer|upi|neft)\b', lower):
                if all(w.get('confidence', 1) >= .95 for w in row):
                    record_metadata(result, 'statement_start_date', dates[0])
                    record_metadata(result, 'statement_end_date', dates[1])
            hits = _occurrences(row, in_summary)
            transaction_header = bool(re.search(r'\bdate\b', lower) and re.search(r'narration|particulars|remarks|description', lower))
            summary_fields = {'opening_balance', 'closing_balance', 'total_debits', 'total_credits', 'debit_count', 'credit_count'}
            summary_hits = [(start, end, field) for start, end, field in hits
                            if field in summary_fields and not transaction_header
                            and not any(parse_date(w['text']) for w in row[:start])]
            summary_below = grouped[ri + 1] if in_summary and len(summary_hits) >= 2 and ri + 1 < len(grouped) else []
            # A damaged amount or separate currency marker must not hide a printed summary.
            summary_values = (any(re.search(r'\d', word['text']) for word in summary_below)
                              and not _dates(summary_below))
            summary_gap = (min(w['top'] for w in summary_below) - max(w['bottom'] for w in row)
                           if summary_below else float('inf'))
            summary_heading_value_free = not any(parse_money(word['text']) is not None for word in row)
            summary_probe = bool(summary_values and summary_below and summary_gap <= 25 and summary_heading_value_free)
            summary_ids = {id(word) for word in summary_below} if summary_probe else set()
            summary_claimed = set()
            summary_seen = set()
            summary_failed = False
            for hi, (start, end, field) in enumerate(hits):
                if field == 'boundary' or transaction_header or any(parse_date(w['text']) for w in row[:start]):
                    continue
                stop = hits[hi + 1][0] if hi + 1 < len(hits) else len(row)
                value_words = row[end + 1:stop]
                value = _value(value_words, field)
                if value is None and ri + 1 < len(grouped) and not any(w['text'].strip(' :') for w in value_words):
                    below = grouped[ri + 1]
                    if min(w['top'] for w in below) - max(w['bottom'] for w in row) <= 25 and not _dates(below):
                        left = row[start]['x0'] - 12
                        right = row[hits[hi + 1][0]]['x0'] - 1 if hi + 1 < len(hits) else (page['width'] if field in ('bank_name', 'account_number') else row[end]['x1'] + 20)
                        aligned = [w for w in below if left <= (w['x0'] + w['x1']) / 2 <= right]
                        value = _value(aligned, field)
                        value_words = aligned
                    elif field == 'period' and len(_dates(below)) == 2:
                        value = _value(below, field)
                        value_words = below
                ambiguous = _ambiguous_integer(
                    value_words,
                    field,
                    row[start:end + 1],
                )
                if ambiguous:
                    candidates.setdefault(field, [])
                    if ambiguous not in candidates[field]:
                        candidates[field].append(ambiguous)
                    value = None
                if summary_probe and field in summary_fields:
                    summary_seen.add(field)
                    value_ids = {id(word) for word in value_words}
                    if (value is None and not ambiguous) or summary_claimed & value_ids:
                        summary_failed = True
                    summary_claimed.update(value_ids)
                if field == 'period':
                    if value and len(value) == 2:
                        record_metadata(result, 'statement_start_date', value[0])
                        record_metadata(result, 'statement_end_date', value[1])
                elif field in ('statement_start_date', 'statement_end_date'):
                    if value and len(value) == 1:
                        record_metadata(result, field, value[0])
                else:
                    record_metadata(result, field, value)
            if summary_probe and (summary_failed or summary_seen != {field for _, _, field in summary_hits}
                                  or summary_claimed != summary_ids):
                unresolved_summary = True
    if candidates:
        result['summary_candidates'] = candidates
    if unresolved_summary:
        result['unresolved_summary'] = True
    return result
