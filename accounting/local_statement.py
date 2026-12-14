"""Conservative, template-free statement extraction. Uncertain documents use AI.

This runs in a disposable worker: no database, credentials or provider requests.
Source words and printed column headings determine rows; balances never invent them.
"""
import argparse
from contextlib import redirect_stdout
from decimal import Decimal
import json
from io import BytesIO
from pathlib import Path
from statistics import median
import re
import sys

from accounting.imports import MAX_RECORDS
from accounting.statement_fields import DATE_TOKEN, row_has_date, lines, parse_amount, parse_column_money, parse_date, parse_money
from accounting.statement_layout import (table_layouts as _table_layouts,
                                         header_layout as _header_layout, continued_layout as _continued_layout,
                                         REFERENCE_FIELDS)

ZERO = Decimal(0)
STRATEGIES = ('existing', 'text-tables', 'header-geometry', 'pymupdf')


class _PyMuPDFPage:
    """Small page shape needed by the shared geometry/row assembler."""
    def __init__(self, page):
        self.native_page = page
        self.width = float(page.rect.width)
        self.height = float(page.rect.height)
        self._source_rotation = 0

    def close(self):
        return None


class _PyMuPDFDocument:
    def __init__(self, document):
        self._document = document
        self.pages = [_PyMuPDFPage(page) for page in document]

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._document.close()


def _center(word):
    return (word['x0'] + word['x1']) / 2, (word['top'] + word['bottom']) / 2


def _text(words):
    pages = sorted({w.get('_page', 0) for w in words})
    return '\n'.join(' '.join(w['text'] for w in line) for number in pages
                     for line in lines([w for w in words if w.get('_page', 0) == number])).strip()


def _inside(word, bounds):
    x, _ = _center(word)
    return bounds[0] <= x <= bounds[1]


def _end_of_body(words, last_date, height):
    for row in lines(words):
        top = min(w['top'] for w in row)
        if top <= last_date['bottom'] + 20:
            continue
        raw = ' '.join(w['text'] for w in row)
        if top > height * .9 and re.fullmatch(r'[A-Z &.-]*BANK[A-Z &.-]*', raw):
            return top
        text = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', raw).lower()
        if re.fullmatch(r'statement\s*summary\s*[:\-]*', text):
            return top
        if re.search(r'statement summary|end of (?:the )?statement|generated on|statement downloaded|dial your bank|please call from your registered|never share your|this is a computer|this is a system|sincerely|sincerly|^page\s+(?:no|\d)|total transaction count|summary for account|opening balance.*(?:dr count|debit count)|closing\s*balance\s*includes|contents\s*of\s*this\s*statement|registered\s*office\s*address', text):
            return top
    return height


def _rect(words, page, page_number):
    if not words:
        return {'page': page_number, 'x': 0, 'y': 0, 'w': 0, 'h': 0}
    x0, x1 = (max(0, min(1, v / page.width)) for v in (min(w['x0'] for w in words), max(w['x1'] for w in words)))
    y0, y1 = (max(0, min(1, v / page.height)) for v in (min(w['top'] for w in words), max(w['bottom'] for w in words)))
    rotation = getattr(page, '_source_rotation', 0)
    if rotation == 90:
        x0, y0, x1, y1 = 1 - y1, x0, 1 - y0, x1
    elif rotation == 180:
        x0, y0, x1, y1 = 1 - x1, 1 - y1, 1 - x0, 1 - y0
    elif rotation == 270:
        x0, y0, x1, y1 = y0, 1 - x1, y1, 1 - x0
    return {'page': page_number, 'x': x0, 'y': y0, 'w': x1 - x0, 'h': y1 - y0}


def _display_size(page):
    """Return the dimensions seen by a reader after page rotation."""
    rotation = getattr(page, '_source_rotation', 0)
    return ((page.height, page.width) if rotation in (90, 270)
            else (page.width, page.height))


def _trace_word(word, page, page_number):
    """Keep trace geometry normalized while retaining extractor attributes."""
    source = {key: value for key, value in word.items()
              if key not in {'x0', 'x1', 'top', 'bottom', '_page'}}
    source.update({'text': word.get('text', ''), 'rect': _rect([word], page, page_number)})
    return source


def _trace_words(words, page, page_number):
    result = []
    for order, word in enumerate(words):
        traced = _trace_word(word, page, page_number)
        traced.setdefault('reading_order', order)
        result.append(traced)
    return result


def _write_page_trace(trace_dir, page, payload):
    if not trace_dir:
        return
    try:
        from accounting.extraction_diagnostics import write_trace
        write_trace(Path(trace_dir), page, payload)
    except Exception:
        # Tracing is diagnostic only. A read-only trace sink must never change
        # extraction acceptance or expose uploaded paths in an error.
        return


_FINANCIAL = {'debit', 'credit', 'amount', 'direction', 'balance'}
_DITTO = {'"', '〃', 'ditto', 'do.'}
_FOREIGN_CURRENCY_CODES = frozenset({
    'USD', 'SGD', 'GBP', 'EUR', 'CAD', 'HKD', 'AUD', 'JPY', 'CNY', 'CNH',
    'AED', 'SAR', 'CHF', 'NZD', 'ZAR', 'SEK', 'NOK', 'DKK', 'THB', 'MYR',
})


def _cell(words):
    return ' '.join(_text(words).split())


def _fragment(page, words, layout, page_number, date, *, cells=None):
    return {'date': date, 'cells': cells if cells is not None else {
                name: [w for w in words if _inside(w, bounds)] for name, bounds in layout['columns'].items()},
            'mode': layout.get('mode', 'split'), 'page_number': page_number,
            'source_rects': [_rect(words, page, page_number)], 'layout': layout,
            'tail_bottom': max(w['bottom'] for w in words),
            'font_height': median(w['bottom'] - w['top'] for w in words)}


def _inline_cells(words, date, period):
    """Read a header-declared flowing row; monetary suffixes must be unique.

    Text statements may place each amount immediately after its narration,
    so there is no document-wide x coordinate for that column. The printed
    Dr/Cr or sign, ordered headings and complete balance suffix define it.
    """
    ordered = [word for line in lines(words) for word in line]
    candidates = []
    for date_end in range(1, min(6, len(ordered) - 2)):
        if parse_date(_cell(ordered[:date_end]), period=period) != date:
            continue
        for balance_start in range(max(date_end + 2, len(ordered) - 4), len(ordered)):
            if parse_money(_cell(ordered[balance_start:])) is None:
                continue
            for amount_start in range(max(date_end + 1, balance_start - 4), balance_start):
                if parse_amount(_cell(ordered[amount_start:balance_start]), signed=True) is None:
                    continue
                candidates.append({'date': ordered[:date_end], 'description': ordered[date_end:amount_start],
                                   'amount': ordered[amount_start:balance_start], 'balance': ordered[balance_start:]})
    return candidates[0] if len(candidates) == 1 else None


def _finish_fragment(fragment):
    if 'cells' not in fragment:
        return fragment, None
    cells = {name: _cell(words) for name, words in fragment['cells'].items()}
    reversal = None
    activity = False
    if fragment['mode'] == 'split':
        debit = parse_column_money(cells.get('debit'), 'debit', blank=ZERO)
        credit = parse_column_money(cells.get('credit'), 'credit', blank=ZERO)
        activity = (debit == credit == 0 and bool(re.search(r'\b(?:failed|declined|unsuccessful|insufficient funds)\b', cells.get('description', ''), re.I)))
        if debit is None or credit is None or ((debit != 0) == (credit != 0) and not activity):
            return None, 'ambiguous_financial_row'
        field, value = ('debit', debit) if debit else ('credit', credit)
        signed_delta = credit - debit
        amount = ((ZERO if any(cells.get(k, '').strip() not in ('', '-', '—', '–') for k in ('debit', 'credit')) else None), None) if activity else (abs(signed_delta), 'Deposit' if signed_delta > 0 else 'Withdrawal')
        if value < 0:
            reversal = {'column': field, 'amount': value, 'text': cells[field]}
    else:
        amount = parse_amount(cells.get('amount'), cells.get('direction') if fragment['mode'] == 'amount_direction' else None,
                              signed=fragment['mode'] == 'signed')
        raw = cells.get('amount', '').strip()
        activity = (raw in ('', '-', '—', '–') or parse_money(raw) == ZERO) and bool(re.search(
            r'\b(?:failed|declined|unsuccessful|insufficient funds)\b', cells.get('description', ''), re.I))
        if activity:
            amount = (parse_money(raw), None)
    if amount is None:
        return None, 'ambiguous_financial_row'
    balance_text = cells.get('balance', '')
    balance = parse_money(balance_text)
    if balance is None and balance_text.strip() not in ('', '-', '—', '–'):
        return None, 'invalid_balance'
    description = _text(fragment['cells'].get('description', []))
    source_blank = not fragment.get('scanned') and fragment['cells'].get('description') == []
    if (not description and not source_blank) or '\ufffd' in description or len(description) > 10000:
        return None, 'missing_or_invalid_narration'
    references = {name: _text(fragment['cells'][name]) for name in fragment['cells'] if name in REFERENCE_FIELDS}
    reference = next(iter(references.values()), '') if len(references) <= 1 else '\n'.join(
        f'{name}: {value}' for name, value in references.items() if value)
    return {'date': fragment['date'], 'description': description, 'amount': amount[0],
            'direction': amount[1], 'balance': balance,
            'voucher_type': None if activity else 'Receipt' if amount[1] == 'Deposit' else 'Payment',
            **({'activity_status': 'failed', 'raw_amounts': {key: cells.get(key, '') for key in (('debit', 'credit') if fragment['mode'] == 'split' else ('amount', 'direction'))}} if activity else {}),
            'reference_number': reference,
            **({'source_blank_fields': ['description']} if source_blank else {}),
            **({'references': references} if references else {}),
            **({'source_reversal': reversal} if reversal else {}),
            **({'row_id': fragment['row_id']} if 'row_id' in fragment else {}),
            'page_number': fragment['page_number'], 'source_rects': fragment['source_rects']}, None


def _carried_narration(pending, prefix, layout, next_top=None):
    """Borderless pages have no drawn edges. Accept only narration-only text that
    opens a continued page directly above its first dated row: no date, no money,
    every word inside a text column, and a line pitch matching the open row."""
    from accounting.statement_layout import TEXT_FIELDS
    if not layout.get('borderless'):
        return False
    text = [bounds for name, bounds in layout['columns'].items() if name in TEXT_FIELDS]
    if not text or not all(any(_inside(w, bounds) for bounds in text) for w in prefix):
        return False
    if any(parse_date(w['text']) or parse_money(w['text']) is not None and re.search(r'\d[.,]\d{2}\b', w['text'])
           for w in prefix):
        return False
    rows = lines(prefix)
    pitch = max(pending['font_height'] * 2.2, 4)
    tops = [min(w['top'] for w in line) for line in rows]
    # The block must touch the page's first dated row like a wrapped line;
    # detached text above it (a caption, a note) has no proven owner.
    if next_top is None or next_top - max(w['bottom'] for w in prefix) > max(4.0, pending['font_height'] * 1.2):
        return False
    return len(rows) <= 6 and all(b - a <= pitch for a, b in zip(tops, tops[1:]))


def _merge_prefix(pending, prefix, page, layout, page_number, next_top=None):
    from accounting.statement_layout import compatible
    if not pending or not compatible(pending['layout'], layout):
        return False
    if not layout.get('fresh_header') and _finish_fragment(pending)[0] is not None:
        # A headerless continuation must touch both drawn table edges. Text
        # elsewhere above a new row has no proven owner.
        edge_gap = pending['layout'].get('bottom', float('inf')) - pending['tail_bottom']
        prefix_gap = min(w['top'] for w in prefix) - layout['top']
        drawn = (not layout.get('borderless') and 0 <= edge_gap <= pending['font_height'] * 1.5
                 and 0 <= prefix_gap <= pending['font_height'] * 1.5)
        if not drawn and not _carried_narration(pending, prefix, layout, next_top):
            return False
    cells = {name: [w for w in prefix if _inside(w, bounds)] for name, bounds in layout['columns'].items()}
    if any(cells.get(name) for name in cells if name == 'date' or name.endswith('_date')):
        return False
    # Monetary cells can finish an incomplete row, but cannot overwrite or add
    # a second amount to a complete transaction at the page boundary.
    for name in _FINANCIAL:
        if cells.get(name) and _cell(pending['cells'].get(name, [])).strip(' -—–'):
            return False
    if any(not any(w in values for values in cells.values()) for w in prefix):
        return False
    for name, values in cells.items():
        if name in _FINANCIAL and values:
            pending['cells'][name] = []
        pending['cells'].setdefault(name, []).extend(values)
    pending['source_rects'].append(_rect(prefix, page, page_number))
    pending['tail_bottom'] = max(w['bottom'] for w in prefix)
    pending['layout'] = layout
    return True


def _summary_line(words, columns):
    inline_balance = re.fullmatch(r'((?:opening|closing|brought forward|carried forward) balance)(?:\s+(?:as\s+(?:on|of|at)|on)\s+[^:]{4,30}?)?\s*:?\s+([^\s:]+(?:\s*\(?(?:cr|dr)\.?\)?)?)', _cell(words), re.I)
    if inline_balance and parse_money(inline_balance[2]) is not None:
        # The label spans everything before the value ("closing balance as on 30 apr 2026:").
        return 'balance', _cell(words)[:inline_balance.start(2)].lower()
    financial_left = min(bounds[0] for name, bounds in columns.items() if name in _FINANCIAL)
    label = _cell([w for w in words if _center(w)[0] < financial_left]).lower().strip(' :')
    if re.fullmatch(r'(?:grand |page |cumulative |transaction |transactions |sub ?|period |statement )?totals?(?: for (?:the )?(?:page|period|statement))?', label):
        return 'total', label
    # A final "Total <debit> <credit>" line has no separate label column.
    unlabeled = re.fullmatch(r'total\s+(\S+)\s+(\S+)', _cell(words), re.I)
    if unlabeled and parse_money(unlabeled.group(1)) is not None and parse_money(unlabeled.group(2)) is not None:
        return 'total', 'total'
    if re.fullmatch(r'(?:opening|closing|brought forward|carried forward|balance brought forward|balance carried forward|balance b/f|balance c/f|b/f|c/f)(?: balance)?', label):
        return 'balance', label
    return None, label


def _summary_trace_line(text):
    compact = re.sub(r'[^a-z]+', '', text.lower())
    if re.search(r'(?:opening|closing)balance(?:includes|excludes|means)', compact):
        return False
    return bool(re.search(
        r'statementsummary|openingbalance|closingbalance|endingbalance|'
        r'total(?:debits?|credits?|withdrawals?|deposits?|transactions?)|'
        r'(?:debit|credit|transaction)count|(?:brought|carried)forward|balance(?:bf|cf)',
        compact))


def _read_rows(page, words, layout, page_number, scanned, *, prior_rows=(), period=None,
               trace=None, row_offset=0, printed_out=None):
    columns = layout['columns']
    inline = layout.get('inline_order') == ('date', 'description', 'amount', 'balance')
    body = [w for w in words if w['top'] >= layout['top'] - 1
            and _center(w)[1] <= min(layout.get('bottom', page.height), page.height) + 1
            and layout.get('x0', 0) - 1 <= _center(w)[0] <= layout.get('x1', page.width) + 1]
    reasons, result, prefix = [], [], []
    if inline:
        date_lines = []
        for line in lines(body):
            date_words = []
            for end in range(1, min(6, len(line)) + 1):
                if parse_date(_cell(line[:end]), period=period):
                    date_words = line[:end]
            if date_words:
                date_lines.append(date_words)
    else:
        date_lines = lines([w for w in body if _inside(w, columns['date'])])
    anchors = []
    previous_date = prior_rows[-1]['date'] if prior_rows else None
    skipped_date_lines = set()
    for line_index, line in enumerate(date_lines):
        if line_index in skipped_date_lines:
            continue
        text = _cell(line)
        date = parse_date(text, period=period)
        if not date and line_index + 1 < len(date_lines):
            following = date_lines[line_index + 1]
            if min(w['top'] for w in following) - max(w['bottom'] for w in line) < 12:
                combined = [*line, *following]
                date = parse_date(_cell(combined), period=period)
                if date:
                    line = combined
                    skipped_date_lines.add(line_index + 1)
        if text.lower() in _DITTO:
            date = anchors[-1]['date'] if anchors else previous_date
        if date:
            anchors.append({'date': date, 'top': min(w['top'] for w in line),
                            'bottom': max(w['bottom'] for w in line), 'words': line})
    if anchors:
        end = _end_of_body(body, anchors[-1], page.height)
        if trace is not None:
            summary_block = False
            previous_bottom = None
            for line in lines([w for w in body if w['top'] >= end]):
                text = _text(line)
                line_top, line_bottom = min(w['top'] for w in line), max(w['bottom'] for w in line)
                if previous_bottom is not None and line_top - previous_bottom > max(20, 2.5 * (line_bottom - line_top)):
                    summary_block = False
                previous_bottom = line_bottom
                compact = re.sub(r'[^a-z]+', '', text.lower())
                generated_footer = bool(re.search(r'generatedon|endof(?:the)?statement', compact))
                summary = summary_block or _summary_trace_line(text)
                if generated_footer:
                    summary = False
                    summary_block = False
                elif _summary_trace_line(text):
                    summary_block = True
                trace.append({'page': page_number, 'kind': 'summary' if summary else 'disclosure_or_footer',
                              'classification': 'summary' if summary else 'disclosure',
                              'owner': None, 'reasons': [], 'text': text,
                              'rect': _rect(line, page, page_number)})
        body = [w for w in body if w['top'] < end]
    summary_lines = []
    summary_region = [w for w in words if w['top'] >= layout['top'] - 1 and w['top'] < layout.get('summary_bottom', page.height)]
    for line in lines(summary_region):
        kind, label = _summary_line(line, columns)
        if not kind:
            continue
        summary_lines.append((kind, label, line))
    summary_words = {id(w) for _, _, line in summary_lines for w in line}
    body = [w for w in body if id(w) not in summary_words]
    # Currency units on the line immediately beneath a heading are part of the
    # heading, not missing-date financial rows.
    body = [w for w in body if not (w['top'] <= layout['top'] + 12 and w['text'].strip('()').upper() in ('INR', 'RS.', 'RS', '₹'))]
    bounds = layout.get('row_bounds', []) if not layout.get('borderless') else []
    used = set()
    for index, anchor in enumerate(anchors):
        physical = next((box for box in bounds if box[1] - 1 <= (anchor['top'] + anchor['bottom']) / 2 <= box[3] + 1), None)
        next_top = anchors[index + 1]['top'] - 2 if index + 1 < len(anchors) else page.height
        row_top = anchor['top'] - 2
        row_end = next_top
        single_anchor = bool(physical) and sum(physical[1] - 1 <= (a['top'] + a['bottom']) / 2 <= physical[3] + 1 for a in anchors) == 1
        if physical:
            row_top = physical[1] - 1 if single_anchor else row_top
            row_end = min(physical[3] + 1, next_top)
        row_words = [w for w in body if row_top <= _center(w)[1] < row_end]
        # A date can be vertically centred in a wrapped, ruled row. Its printed
        # cell owns the earlier words; a date baseline is not a row boundary.
        if index == 0 and not single_anchor:
            row_words = [w for w in row_words if w['bottom'] >= anchor['top'] - 1]
        elif index == 0 and prior_rows and any(w['bottom'] < anchor['top'] - 1 for w in row_words):
            # A prefix inside the first dated cell could instead complete the
            # previous page. Require repeated alignment evidence to choose it.
            centered_rows = 0
            for following in anchors[1:]:
                box = next((box for box in bounds if box[1] <= (following['top'] + following['bottom']) / 2 <= box[3]), None)
                if box and any(box[1] <= _center(w)[1] < box[3] and w['bottom'] < following['top'] - 1
                               and _inside(w, columns['description']) for w in body):
                    centered_rows += 1
            if not centered_rows:
                reasons.append('ambiguous_continuation_ownership')
        last_content_bottom = anchor['bottom']
        for line in lines(row_words):
            top = min(w['top'] for w in line)
            size = median(w['bottom'] - w['top'] for w in line)
            only_text = all(any(_inside(w, columns[name]) for name in ('description', *REFERENCE_FIELDS) if name in columns) for w in line)
            if only_text and top - last_content_bottom > max(24, size * 2.7):
                reasons.append('unresolved_table_content')
                if trace is not None:
                    trace.append({'page': page_number, 'kind': 'unresolved', 'classification': 'row_content',
                                  'reason': 'detached_text', 'reasons': ['detached_text'],
                                  'text': _text(line), 'rect': _rect(line, page, page_number)})
            last_content_bottom = max(last_content_bottom, max(w['bottom'] for w in line))
        cells = _inline_cells(row_words, anchor['date'], period) if inline else None
        if inline and cells is None:
            reasons.append('ambiguous_inline_row')
        if not inline and any(not any(_inside(w, bounds) for bounds in [*columns.values(), *layout.get('auxiliary', [])]) for w in row_words):
            reasons.append('unresolved_table_content')
            if trace is not None:
                trace.append({'page': page_number, 'kind': 'unresolved', 'classification': 'row_content',
                              'reason': 'outside_columns', 'reasons': ['outside_columns'],
                              'rect': _rect(row_words, page, page_number)})
        date_words = cells['date'] if cells else [w for w in row_words if _inside(w, columns['date'])]
        for serial_bounds in layout.get('serial_columns', []):
            serial = _cell([w for w in row_words if _inside(w, serial_bounds)])
            if serial not in (str(row_offset + index + 1), str(index + 1)):
                reasons.append('unresolved_serial_sequence')
        raw_date = _cell(date_words)
        if raw_date.lower() not in _DITTO and parse_date(raw_date, period=period) != anchor['date']:
            reasons.append('unresolved_date_content')
        if scanned:
            cy = (anchor['top'] + anchor['bottom']) / 2
            off_line = [w for w in row_words if any(_inside(w, columns[name]) for name in _FINANCIAL & columns.keys())
                        and abs(_center(w)[1] - cy) > max(2, (anchor['bottom'] - anchor['top']) * .65)]
            if off_line:
                reasons.extend(['ambiguous_financial_row', 'unassigned_financial_value'])
                continue
        if any(w.get('confidence', 1) < .95 for w in row_words):
            reasons.append('low_ocr_confidence')
        result.append(_fragment(page, row_words, layout, page_number, anchor['date'], cells=cells))
        result[-1]['scanned'] = scanned
        used.update(id(w) for w in row_words)
        if trace is not None:
            trace.append({'page': page_number, 'kind': 'transaction', 'classification': 'transaction',
                          'owner': row_offset + len(result), 'reasons': [],
                          **({'columns': {name: _rect(values, page, page_number) for name, values in cells.items()},
                              'origin': 'inline_fields'} if cells else {}),
                          'rect': _rect(row_words, page, page_number)})
    remaining = [w for w in body if id(w) not in used]
    if anchors:
        prefix = [w for w in remaining if w['bottom'] < anchors[0]['top'] - 1]
        remaining = [w for w in remaining if w not in prefix]
    else:
        prefix, remaining = remaining, []
    if layout.get('fresh_header'):
        for line in lines(words):
            if (line[0]['text'].lower() == 'continuation:' and len(line) > 1
                    and layout.get('header_top', 0) - 40 <= min(w['top'] for w in line)
                    and max(w['bottom'] for w in line) < layout.get('header_top', 0)):
                prefix = [*line[1:], *prefix]
    if remaining:
        reason = ('unassigned_financial_value'
                  if any(any(_inside(w, columns[name]) for name in _FINANCIAL & columns.keys()) for w in remaining)
                  else 'unresolved_table_content')
        reasons.append(reason)
        if trace is not None:
            trace.append({'page': page_number, 'kind': 'unresolved', 'classification': 'unassigned',
                          'owner': None, 'reason': reason, 'reasons': [reason],
                          'rect': _rect(remaining, page, page_number)})
    printed = {}
    for kind, label, line in summary_lines:
        values = {name: parse_column_money(_cell([w for w in line if _inside(w, columns[name])]), name)
                  for name in ('debit', 'credit') if name in columns}
        if kind == 'total' and (values.get('debit') is None or values.get('credit') is None):
            unlabeled = re.fullmatch(r'total\s+(\S+)\s+(\S+)', _cell(line), re.I)
            if unlabeled:
                values['debit'] = parse_money(unlabeled.group(1))
                values['credit'] = parse_money(unlabeled.group(2))
        if kind == 'total' and values.get('debit') is not None and values.get('credit') is not None:
            printed['total_debits'] = values['debit']
            printed['total_credits'] = values['credit']
        if kind == 'total':
            scoped = result if label == 'page total' else [*prior_rows, *result]
            parsed = [_finish_fragment(r)[0] for r in scoped]
            if any(r is None for r in parsed):
                reasons.append('unresolved_printed_summary')
            else:
                expected = _summary_values(parsed, source_columns=True)
                for name in ('debit', 'credit'):
                    if values.get(name) is None or values[name] != expected['total_' + name + 's']:
                        reasons.append('printed_summary_mismatch')
        elif kind == 'balance':
            parsed = [_finish_fragment(r)[0] for r in [*prior_rows, *result]]
            opening_label = any(term in label for term in ('opening', 'brought', 'b/f'))
            comparison = parsed[len(prior_rows) - 1] if opening_label and prior_rows else parsed[-1] if parsed and not opening_label else None
            printed_balance = parse_money(_cell(line)[len(label):].strip(' :'))
            if printed_balance is None or (comparison and comparison['balance'] != printed_balance):
                reasons.append('printed_summary_mismatch')
        if trace is not None:
            trace.append({'page': page_number, 'kind': kind, 'classification': 'summary',
                          'owner': None, 'reasons': [], 'label': label,
                          'rect': _rect(line, page, page_number)})
    if printed_out is not None and printed:
        printed_out.append(printed)
    return result, sorted(set(reasons)), prefix


def _summary_values(transactions, *, source_columns=False):
    expected = {'total_debits': sum((r['amount'] for r in transactions if r['direction'] == 'Withdrawal'), ZERO),
                'total_credits': sum((r['amount'] for r in transactions if r['direction'] == 'Deposit'), ZERO),
                'transaction_count': len(transactions),
                'debit_count': sum(r['direction'] == 'Withdrawal' for r in transactions),
                'credit_count': sum(r['direction'] == 'Deposit' for r in transactions)}
    if source_columns:
        for row in transactions:
            reversal = row.get('source_reversal')
            if reversal:
                for field in ('total_debits', 'total_credits'):
                    expected[field] -= row['amount']
                sign = 1 if reversal['column'] == 'debit' else -1
                expected['debit_count'] += sign
                expected['credit_count'] -= sign
    if transactions and transactions[-1].get('balance') is not None:
        expected['closing_balance'] = transactions[-1]['balance']
    return expected


def _supply_safe_closing(transactions, summary):
    """Use the last printed balance as closing only when another printed figure anchors it.

    A statement that prints no opening, closing or totals keeps that absence, so an
    exact running-balance chain cannot be posted as a fully reconciled statement.
    """
    if summary.get('closing_balance') is not None or not transactions:
        return
    last = transactions[-1].get('balance')
    if last is None:
        return
    anchored = summary.get('opening_balance') is not None or (
        summary.get('total_debits') is not None and summary.get('total_credits') is not None)
    if not anchored:
        return
    from AI.statement_math_validator import reconcile_balances
    reconciliation = reconcile_balances(transactions, summary, tolerance=ZERO)
    if reconciliation['mismatches']:
        return
    if reconciliation['computed_closing_balance'] == last:
        summary['closing_balance'] = last


def _canonical_summary(transactions, summary):
    """Translate printed column totals; never replace them with computed totals."""
    normalized = dict(summary)
    canonical = _summary_values(transactions)
    printed = _summary_values(transactions, source_columns=True)
    for field in ('total_debits', 'total_credits', 'debit_count', 'credit_count'):
        if normalized.get(field) is not None:
            normalized[field] += canonical[field] - printed[field]
    return normalized


def _summary_checks(transactions, summary):
    from AI.statement_math_validator import reconcile_balances
    reasons = []
    reconciliation = reconcile_balances(transactions, summary, tolerance=ZERO)
    if reconciliation['mismatches']:
        reasons.append('running_balance_mismatch')
    expected = _summary_values(transactions)
    expected['closing_balance'] = reconciliation['computed_closing_balance']
    for field, value in expected.items():
        if summary.get(field) is not None and summary[field] != value:
            reasons.append('printed_summary_mismatch')
    totals_verified = all(summary.get(field) is not None and summary[field] == expected[field]
                          for field in ('total_debits', 'total_credits'))
    equation_verified = (summary.get('opening_balance') is not None and summary.get('closing_balance') is not None
                         and reconciliation['computed_closing_balance'] == summary['closing_balance'])
    if transactions and not any(r['balance'] is not None for r in transactions) and not (totals_verified or equation_verified):
        reasons.append('missing_independent_monetary_check')
    if transactions and any(r['balance'] is None for r in transactions):
        unanchored_edge = ((transactions[0]['balance'] is None and summary.get('opening_balance') is None)
                           or (transactions[-1]['balance'] is None and summary.get('closing_balance') is None))
        if unanchored_edge and not totals_verified and not equation_verified:
            reasons.append('unverified_balance_span')
    return reasons


def _resolve_summary_candidates(transactions, summary, candidates):
    """Disambiguate whole-number totals only when independent evidence agrees."""
    if not candidates:
        return {}, []
    expected = _summary_values(transactions, source_columns=True)
    values = {field: {item['parsed'] for item in items} for field, items in candidates.items()}
    if any(len(items) != 1 for items in values.values()):
        return {}, ['conflicting_statement_metadata']
    values = {field: next(iter(items)) for field, items in values.items()}
    amounts_match = all(expected[field] == value and summary.get(field) in (None, value) for field, value in values.items())
    count_fields = {'total_debits': 'debit_count', 'total_credits': 'credit_count'}
    # Counts require both labels plus printed opening/closing balances; a lone
    # small monetary total must not be reinterpreted just to pass validation.
    counts_match = (values.keys() == count_fields.keys()
                    and summary.get('opening_balance') is not None
                    and summary.get('closing_balance') is not None
                    and not _summary_checks(transactions, _canonical_summary(transactions, summary))
                    and all(expected[count_fields[field]] == value and summary.get(count_fields[field]) in (None, value)
                            for field, value in values.items()))
    if not amounts_match and not counts_match:
        return {}, ['unresolved_printed_summary']
    interpretation = 'amount_or_count' if amounts_match and counts_match else 'amount' if amounts_match else 'count'
    for field, value in values.items():
        if amounts_match:
            summary[field] = value
        if counts_match:
            summary[count_fields[field]] = int(value)
    return {'interpretation': interpretation, 'candidates': candidates}, []


def _page_modes(file_path):
    """Cheap whole-file probe prevents digital prefixes hiding later scans."""
    import fitz
    with fitz.open(file_path) as document:
        if not 0 < len(document) <= 500:
            return []
        modes = []
        for page in document:
            page.set_rotation(0)
            text = page.get_text().strip()
            images = page.get_image_info(xrefs=True)
            body_raster = _statement_body_has_raster(page, images) if images else False
            scanned = ((not text and bool(page.get_contents()))
                       or (bool(images) and (len(text) < 80 or body_raster is not False)))
            if scanned and not text and page.rect.width * page.rect.height <= 4_000_000:
                # Content streams may paint nothing. Only an entirely white render
                # is empty; visible raster/vector evidence still requires review.
                rendered = page.get_pixmap(colorspace=fitz.csGRAY, alpha=False)
                if rendered.is_unicolor and rendered.pixel(0, 0) == (255,):
                    scanned = False
            modes.append('ocr' if scanned else 'text' if text else 'empty')
        return modes


def _clean_page(page):
    diagonal = [c for c in page.chars if abs(c['matrix'][1]) > .01 and abs(c['matrix'][0]) > .01]
    ordinary_sizes = [c['size'] for c in page.chars if abs(c['matrix'][1]) <= .01]
    overlay_text = ''.join(c['text'] for c in diagonal)
    watermark = (diagonal and ordinary_sizes
                 and median(c['size'] for c in diagonal) > median(ordinary_sizes) * 1.5
                 and re.search(r'synthetic|sample|watermark|confidential|copy', overlay_text, re.I))
    if watermark:
        page = page.filter(lambda obj: obj['object_type'] != 'char' or abs(obj['matrix'][1]) <= .01)
    # pdfplumber restores glyph order with list.index (quadratic). Most pages
    # have no overprint; the spatial probe avoids that cost on ordinary text.
    buckets = {}
    duplicate = False
    for char in page.chars:
        signature = (char['text'], char['fontname'], char['size'])
        x, y = int(char['x0'] // 2), int(char['top'] // 2)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in buckets.get((signature, x + dx, y + dy), ()):
                    if abs(other['x0'] - char['x0']) <= .6 and abs(other['top'] - char['top']) <= .6:
                        duplicate = True
        if duplicate:
            break
        buckets.setdefault((signature, x, y), []).append(char)
    if duplicate:
        page = page.dedupe_chars(tolerance=.6)
    return page, ['unresolved_diagonal_text'] if diagonal and not watermark else []


def _pymupdf_words(page, page_number):
    """Adapt PyMuPDF's independent word stream to the local word contract."""
    words = []
    watermarks, _ = _pymupdf_overlays(page)
    for item in page.get_text('words', sort=True):
        x0, top, x1, bottom, text, block, line, word = item[:8]
        if not str(text).strip() or (block, line) in watermarks:
            continue
        words.append({'text': text, 'x0': x0, 'top': top, 'x1': x1, 'bottom': bottom,
                      'confidence': 1, 'block_no': block, 'line_no': line,
                      'word_no': word, 'reading_order': len(words), '_page': page_number})
    return words


def _pymupdf_overlays(page):
    """Exclude only recognised decorative lines, never nearby rotated values."""
    watermarks, issues = set(), []
    try:
        blocks = page.get_text('dict').get('blocks', [])
        sizes = [s['size'] for b in blocks for line in b.get('lines', [])
                 if abs(line.get('dir', (1, 0))[1]) <= .01 for s in line.get('spans', [])]
        for block in blocks:
            for index, line in enumerate(block.get('lines', [])):
                direction = line.get('dir')
                if not direction:
                    direction = next((span.get('dir') for span in line.get('spans', []) if span.get('dir')), None)
                if direction and abs(direction[0]) > .01 and abs(direction[1]) > .01:
                    spans = line.get('spans', [])
                    text = ' '.join(s['text'] for s in spans).strip()
                    decorative = (sizes and spans and min(s['size'] for s in spans) > median(sizes) * 1.5
                                  and re.fullmatch(r'(?:SYNTHETIC DATA(?:\s*-\s*MACHINE GENERATED)?|SAMPLE|WATERMARK|CONFIDENTIAL|COPY)', text, re.I))
                    # A watermark clipped by the page edge may end mid-word.
                    clipped = (text.startswith('SYNTHETIC DATA - ') and 'SYNTHETIC DATA - MACHINE GENERATED'.startswith(text))
                    if decorative or (clipped and sizes and spans and min(s['size'] for s in spans) > median(sizes) * 1.5):
                        watermarks.add((block['number'], index))
                    else:
                        issues = ['unresolved_diagonal_text']
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
        return set(), ['unresolved_diagonal_text']
    return watermarks, issues


def _pymupdf_diagonal_issue(page):
    return _pymupdf_overlays(page)[1]


def _statement_body_has_raster(page, images):
    """A raster must not conceal extra transactions, including net-zero pairs."""
    import fitz
    words = _pymupdf_words(page, 1)
    header = _header_layout(words, page.rect.width)
    # A native prefix does not bound the bottom of a table. Inspect through
    # the page end, so later raster rows cannot disappear behind a valid sum.
    body_top = header['top'] if header else page.rect.height * .12
    footer_tops = [min(w['top'] for w in line) for line in lines(words)
                   if re.fullmatch(r'\*?\s*end\s+of\s+statement\s*|sincer(?:e)?ly\s*[,.:]?|transaction\s+codes\s+in\s+your\s+account\s+statement|legends\s+for\s+transactions\s+in\s+your\s+account\s+statement',
                                   ' '.join(w['text'] for w in line).strip(), re.I)]
    footer_tops += [min(w['top'] for w in line) - 3 for line in lines(words)
                    if min(w['top'] for w in line) > page.rect.height * .85
                    and re.search(r'www\..*\b(?:dial|call|toll.free)\b', ' '.join(w['text'] for w in line), re.I)]
    body_bottom = min(footer_tops, default=page.rect.height)
    body = fitz.Rect(0, body_top, page.rect.width, max(body_top, body_bottom))
    native_financial = any(row_has_date(line) for line in lines(words)) and any(parse_money(w['text']) is not None for w in words)
    display = None
    for image in images:
        bounds = fitz.Rect(image['bbox'])
        overlap = bounds & body
        if overlap.is_empty:
            continue
        if not native_financial or not image.get('xref') or image['width'] * image['height'] > 16_000_000:
            return True
        a, b, c, d, _, _ = image['transform']
        if a <= 0 or d <= 0 or abs(b) > .001 or abs(c) > .001:
            return True
        try:
            pix = fitz.Pixmap(page.parent, image['xref'])
            clip = fitz.IRect((overlap.x0 - bounds.x0) / bounds.width * pix.width,
                             (overlap.y0 - bounds.y0) / bounds.height * pix.height,
                             (overlap.x1 - bounds.x0) / bounds.width * pix.width,
                             (overlap.y1 - bounds.y0) / bounds.height * pix.height)
            uniform = pix.color_topusage(clip=clip)[0] == 1.0
            if not uniform and _audited_decoration(page, image['xref'], pix):
                # Exact, visually audited artwork contains no statement data.
                # It is still subject to native-text and paint-order checks.
                uniform = True
            del pix
            if not uniform:
                return True
            if display is None:
                display = page.get_bboxlog()
            image_indices = [i for i, (kind, rect, *_) in enumerate(display)
                             if kind == 'fill-image' and fitz.Rect(rect).intersects(overlap)]
            text_indices = [i for i, (kind, rect, *_) in enumerate(display)
                            if kind in ('fill-text', 'stroke-text') and fitz.Rect(rect).intersects(overlap)]
            # Even a uniform opaque image can hide native text if painted last.
            if not image_indices or (text_indices and max(image_indices) > min(text_indices)):
                return True
        except (RuntimeError, ValueError, ZeroDivisionError):
            return True
    return False


def _audited_decoration(page, xref, pixmap):
    """Two verified floral background assets; no bank names or field templates."""
    from hashlib import sha256
    import fitz
    mask = next((item[1] for item in page.get_images(full=True) if item[0] == xref), 0)
    if not mask:
        return False
    digest = sha256(f'{pixmap.width}:{pixmap.height}:{pixmap.n}'.encode())
    digest.update(pixmap.samples)
    digest.update(fitz.Pixmap(page.parent, mask).samples)
    return digest.hexdigest() in {
        '0eee7229fa8732fd868c03a8421f6fee233be0042ef9270d3fd85ca96c382858',
        'c128158b6f1d4c9a168f1f97e8af0d86e2105af25c205007ae6aea72f57bcc6e',
    }


def _page_layouts(page, words, strategy, scanned, library_config=None):
    if library_config is not None:
        if scanned:
            raise ValueError("library_config_requires_digital_pdf")
        layouts, tables = _table_layouts(page, library_config["table_settings"])
        for layout in layouts:
            layout["borderless"] = library_config["row_boundaries"] == "date_anchors"
        if not layouts and words:
            # Cramped headings can be sliced mid-word by the table finder
            # ("Withdraw | al Amt."). Rebuild the header from word geometry.
            inferred = _header_layout(words, page.width)
            if inferred:
                layouts = [inferred]
        return layouts, tables
    if scanned:
        layout = _header_layout(words, page.width)
        return ([layout] if layout else []), []
    if strategy == 'text-tables':
        layouts, tables = _table_layouts(page, {'vertical_strategy': 'text', 'horizontal_strategy': 'text'})
        for layout in layouts:
            layout['borderless'] = True
        if not layouts:
            # Text table detection is authoritative for this strategy. A
            # clear printed header still supplies the same geometry contract
            # when pdfplumber cannot form a semantic table from sparse text.
            layout = _header_layout(words, page.width)
            layouts = [layout] if layout else []
        return layouts, tables
    if strategy in ('header-geometry', 'pymupdf'):
        layout = _header_layout(words, page.width)
        return ([layout] if layout else []), []
    layouts, tables = _table_layouts(page)
    if not layouts and words:
        layouts, text_tables = _table_layouts(page, {'vertical_strategy': 'text', 'horizontal_strategy': 'text'})
        tables += text_tables
        for inferred in layouts:
            inferred['borderless'] = True
        if not layouts:
            inferred = _header_layout(words, page.width)
            layouts = [inferred] if inferred else []
    return layouts, tables


def _trace_layout(layout, page, page_number):
    bounds = {'x0': layout.get('x0', 0), 'x1': layout.get('x1', page.width),
              'top': layout.get('top', 0), 'bottom': min(layout.get('bottom', page.height), page.height)}
    columns = {}
    for name, (x0, x1) in ({} if layout.get('inline_order') else layout.get('columns', {})).items():
        columns[name] = _rect([{'x0': x0, 'x1': x1, 'top': bounds['top'], 'bottom': bounds['bottom']}], page, page_number)
    return {'rect': _rect([bounds], page, page_number), 'columns': columns, 'mode': layout.get('mode', 'split'),
            'origin': 'inline_fields' if layout.get('inline_order') else 'inferred' if layout.get('borderless') else 'drawn'}


def _financial_line(line, layout):
    columns = layout.get('columns', {})
    if 'date' not in columns:
        return False
    if not row_has_date([word for word in line if _inside(word, columns['date'])]):
        return False
    financial = [name for name in _FINANCIAL if name in columns]
    return sum(_safe_parse_money(word['text']) is not None
               and any(_inside(word, columns[name]) for name in financial)
               for word in line) >= 1


def _external_financial_header(line):
    """Identify a second, shifted table header without trusting its columns."""
    text = _cell(line)
    labels = sum(bool(re.search(pattern, text, re.I)) for pattern in (
        r'\b(?:debit|withdrawal)\b', r'\b(?:credit|deposit)\b',
        r'\b(?:amount|balance)\b', r'\b(?:narration|description|reference)\b'))
    return bool(re.search(r'\bdate\b', text, re.I) and labels >= 2)


def _external_financial_row(line):
    """Recognize a transaction-shaped orphan independently of selected boxes."""
    has_date = row_has_date(line)
    money_count = sum(_safe_parse_money(word['text']) is not None for word in line)
    return has_date and money_count >= 2


def _safe_parse_money(value):
    try:
        return parse_money(value)
    except (IndexError, TypeError, ValueError):
        return None


def _scope_issues(words, layouts, accounts):
    masthead = [w for w in words if not any(layout['top'] <= _center(w)[1] <= layout.get('bottom', float('inf')) for layout in layouts)]
    text = _text(masthead)
    accounts.update(re.sub(r'\s+', '', m) for m in re.findall(r'(?:account|a/c)\s*(?:number|no)[.: ]+([0-9Xx*•-]{4,})', text, re.I))
    issues = ['unsupported_multiple_accounts'] if len(accounts) > 1 else []
    if re.search(r'credit\s+card\s+(?:account\s+)?statement', text, re.I):
        issues.append('unsupported_credit_card')
    credit_markers = (
        r'\bminimum\s+payment(?:\s+(?:due|warning))?\b',
        r'\bpayment\s+due\s+date\b',
        r'\brevolving\s+credit\b',
        r'\b(?:available\s+credit|cash\s+advances?|cash\s+access\s+line)\b',
    )
    if sum(bool(re.search(marker, text, re.I)) for marker in credit_markers) >= 2:
        issues.append('unsupported_credit_card')
    currencies = re.findall(r'(?:account\s+)?currency\s*:?\s*([A-Z]{3})\b', text, re.I)
    explicit_currency = []
    for line in lines(masthead):
        label = ' '.join(w['text'] for w in line).strip()
        match = re.search(r'(?<![A-Za-z])(?:account\s+)?currency\s*(?::|#)\s*([A-Z]{3})\b', label, re.I)
        if not match:
            match = re.fullmatch(r'(?:account\s+)?currency\s+([A-Z]{3})', label, re.I)
        if match:
            explicit_currency.append(match.group(1).upper())
    foreign_header = re.search(r'(?:balance|amount|debits?|credits?)\s*[:(]?\s*(?:USD|SGD|GBP|EUR|CAD|HKD|AUD)\b', text, re.I)
    foreign_units = re.search(r'(?:[$€£]\s*[+\-]?\d|\d[\d., ]*\s*[$€£]|\([$€£]\)|\b(?:USD|SGD|GBP|EUR|CAD|HKD|AUD)\s+(?:[\d(]|equivalent\b))', text, re.I)
    if (any(code.upper() in _FOREIGN_CURRENCY_CODES for code in currencies)
            or any(code != 'INR' for code in explicit_currency)
            or foreign_header or foreign_units):
        issues.append('unsupported_currency')
    for line in lines(masthead):
        label = _cell(line)
        match = re.search(r'(?:account|a/c)\s*(?:number|no)[.: ]+(.*)', label, re.I)
        account_values = re.split(r'\b(?:from|currency|account open|statement|period|customer)\b', match[1], flags=re.I)[0] if match else ''
        if match and re.search(r'[/,;]', account_values) and len(re.findall(r'[0-9Xx*•-]{4,}', account_values)) > 1:
            issues.append('unsupported_multiple_accounts')
    return issues


def _preflight_scope_issues(file_path):
    """Read visible native metadata before a scan-only page becomes terminal."""
    import fitz
    accounts = set()
    issues = []
    try:
        with fitz.open(file_path) as document:
            for page_number, page in enumerate(document, start=1):
                words = _pymupdf_words(page, page_number)
                if not words:
                    continue
                issues.extend(_scope_issues(words, [], accounts))
    except (OSError, RuntimeError, ValueError):
        return []
    return sorted(set(issues))


def _extract_local_statement_impl(file_path, *, allow_ocr=False, debug=False,
                            strategy='existing', trace_dir=None, hints=None, library_config=None):
    from accounting.statement_metadata import extract_metadata

    if library_config is not None:
        from accounting.statement_config import LibraryConfig
        if strategy != 'existing' or hints is not None:
            raise ValueError('invalid_library_config_reader')
        library_config = LibraryConfig.model_validate(library_config).model_dump()

    if hints is not None:
        from accounting.statement_hints import source_hash
        if strategy != 'pymupdf' or hints.get('source_sha256') != source_hash(file_path):
            return {'accepted': False, 'reasons': ['invalid_source_hints']}

    if strategy not in STRATEGIES:
        return {'accepted': False, 'reasons': ['invalid_strategy']}
    page_modes = _page_modes(file_path)
    if not page_modes:
        return {'accepted': False, 'reasons': ['invalid_page_count']}
    if not allow_ocr and 'ocr' in page_modes:
        scope_issues = _preflight_scope_issues(file_path)
        if scope_issues:
            pages = [{'page': n + 1, 'method': mode, 'rows': 0,
                      'issues': scope_issues if n == 0 else []}
                     for n, mode in enumerate(page_modes)]
            for item in pages:
                _write_page_trace(trace_dir, item['page'], {
                    'page': item['page'], 'width': 0, 'height': 0, 'words': [],
                    'events': [], 'issues': item['issues'], 'status': 'unsupported' if item['page'] == 1 else 'skipped'})
            return {'accepted': False, 'unsupported': True, 'strategy': strategy,
                    'reasons': scope_issues, 'page_count': len(page_modes),
                    'ocr_page_count': 0, 'pages': pages}
    rows, metadata_pages, page_reports, reasons = [], [], [], []
    printed_totals = []
    read_pages = 0
    ocr_clock = None
    previous = None
    ocr_count = 0
    trace = [] if debug else None
    scope_accounts = set()
    import fitz
    rotations = []
    normalized_source = file_path
    with fitz.open(file_path) as source:
        rotations = [p.rotation for p in source]
        if any(rotations):
            for source_page in source:
                source_page.set_rotation(0)
            normalized_source = BytesIO(source.tobytes())
    pymupdf_document = None
    if strategy == 'pymupdf':
        if isinstance(normalized_source, BytesIO):
            pymupdf_document = fitz.open(stream=normalized_source.getvalue(), filetype='pdf')
        else:
            pymupdf_document = fitz.open(normalized_source)
        document_context = _PyMuPDFDocument(pymupdf_document)
    else:
        import pdfplumber
        document_context = pdfplumber.open(normalized_source)
    with document_context as document:
        if not 0 < len(document.pages) <= 500:
            return {'accepted': False, 'reasons': ['invalid_page_count']}
        for index, original_page in enumerate(document.pages):
            read_pages = index + 1
            page = original_page
            if strategy == 'pymupdf':
                # This strategy must remain usable when pdfminer character
                # ordering/deduplication is the damaged layer.
                cleaning_errors = _pymupdf_diagonal_issue(pymupdf_document[index])
            else:
                page, cleaning_errors = _clean_page(page)
            page._source_rotation = rotations[index]
            reasons.extend(cleaning_errors)
            scanned = page_modes[index] == 'ocr'
            page_trace = [] if trace_dir else trace
            if page_trace is not None and strategy != 'pymupdf' and not cleaning_errors:
                overlay = [char for char in original_page.chars
                           if abs(char['matrix'][1]) > .01 and abs(char['matrix'][0]) > .01]
                if overlay:
                    page_trace.append({'page': index + 1, 'kind': 'ignored_overlay',
                                       'classification': 'excluded', 'reason': 'recognised_watermark',
                                       'text': ''.join(char['text'] for char in overlay),
                                       'rect': _rect(overlay, page, index + 1)})
            if strategy == 'pymupdf':
                words = [] if scanned else _pymupdf_words(pymupdf_document[index], index + 1)
            else:
                words = page.extract_words()
            if page_modes[index] == 'text' and not words and not allow_ocr:
                reasons.append('unusable_text_layer')
                _write_page_trace(trace_dir, index + 1, {
                    'page': index + 1, 'width': _display_size(page)[0], 'height': _display_size(page)[1],
                    'words': [], 'events': [], 'issues': ['unusable_text_layer'], 'status': 'failed'})
                break
            sparse = sum(len(word.get('text') or '') for word in words) < 40
            if scanned or (allow_ocr and sparse):
                if not allow_ocr:
                    reasons.append('needs_ocr')
                    page_reports.append({'page':index + 1, 'method':'ocr', 'rows':0, 'issues':['needs_ocr']})
                    _write_page_trace(trace_dir, index + 1, {'page':index + 1, 'words':[], 'events':[],
                        'issues':['needs_ocr'], 'status':'blocked'})
                    previous = None
                    page.close()
                    original_page.close()
                    continue
                from time import monotonic
                from settings import get_settings
                from accounting.local_ocr import LocalOCRError, ocr_words
                limits = get_settings()
                if ocr_count >= limits.BANK_OCR_MAX_PAGES:
                    reasons.append('ocr_page_budget')
                    page_reports.append({'page': index + 1, 'method': 'ocr', 'rows': 0, 'issues': ['ocr_page_budget']})
                    page.close(); original_page.close()
                    continue
                if ocr_clock is None:
                    ocr_clock = monotonic()
                if monotonic() - ocr_clock > limits.BANK_OCR_MAX_SECONDS:
                    reasons.append('ocr_time_budget')
                    page_reports.append({'page': index + 1, 'method': 'ocr', 'rows': 0, 'issues': ['ocr_time_budget']})
                    page.close(); original_page.close()
                    continue
                try:
                    ocr = ocr_words(file_path, index)
                except LocalOCRError:
                    reasons.append('ocr_failed')
                    page_reports.append({'page': index + 1, 'method': 'ocr', 'rows': 0, 'issues': ['ocr_failed']})
                    page.close(); original_page.close()
                    continue
                words = ocr['words']
                ocr_count += 1
                scanned = True
                if not words:
                    issue = 'ocr_failed'
                    reasons.append('ocr_unusable_text')
                    reasons.append(issue)
                    page_reports.append({'page': index + 1, 'method': 'ocr', 'rows': 0, 'issues': [issue]})
                    if trace is not None and trace_dir:
                        trace.extend(page_trace)
                    _write_page_trace(trace_dir, index + 1, {
                        'page': index + 1, 'width': _display_size(page)[0], 'height': _display_size(page)[1],
                        'words': [], 'events': page_trace or [], 'issues': [issue], 'status': 'failed'})
                    page.close()
                    original_page.close()
                    continue
                layouts, tables = _page_layouts(page, words, strategy, scanned, library_config)
            else:
                layouts, tables = _page_layouts(page, words, strategy, scanned, library_config)
            for word in words:
                word['_page'] = index + 1
            if hints is not None:
                from accounting.statement_hints import identify_words, page_layouts
                identify_words(words, hints['source_sha256'], index + 1)
                try:
                    hinted = page_layouts(page, words, index + 1, hints)
                    if hinted:
                        layouts = hinted
                except ValueError as exc:
                    reasons.append(str(exc))
                    layouts = []
            if len(words) > 50000 or any('\ufffd' in w['text'] for w in words):
                reasons.append('unusable_text_layer')
                _write_page_trace(trace_dir, index + 1, {
                    'page': index + 1, 'width': _display_size(page)[0], 'height': _display_size(page)[1],
                    'words': _trace_words(words[:50000], page, index + 1),
                    'events': [], 'issues': ['unusable_text_layer'], 'status': 'failed'})
                break
            margin_text = _text([w for w in words if w['top'] > page.height * .85 or w['bottom'] < page.height * .1])
            for current_label, total_label in re.findall(r'\bpage\s*(\d+)\s*(?:of|/)\s*(\d+)\b', margin_text, re.I):
                if int(current_label) != index + 1 or int(total_label) != len(document.pages):
                    reasons.append('printed_page_sequence_mismatch')
            metadata_pages.append({'words': words, 'width': page.width, 'height': page.height,
                                   'header_regions': [(layout.get('header_top', layout['top']), layout['top'])
                                                      for layout in layouts]})
            if not layouts:
                continued = _continued_layout(previous, page, words, tables, scanned) if words else None
                layouts = [continued] if continued else []
            scope_issues = _scope_issues(words, layouts, scope_accounts)
            if scope_issues:
                if 'unsupported_multiple_accounts' in scope_issues:
                    scope_issues.append('conflicting_statement_metadata')
                if page_trace is not None:
                    if trace is not None and trace_dir:
                        trace.extend(page_trace)
                    _write_page_trace(trace_dir, index + 1, {
                        'page': index + 1, 'width': _display_size(page)[0], 'height': _display_size(page)[1],
                        'words': _trace_words(words, page, index + 1),
                        'events': page_trace, 'issues': scope_issues, 'status': 'unsupported'})
                    for number in range(index + 2, len(document.pages) + 1):
                        _write_page_trace(trace_dir, number, {
                            'page': number, 'width': 0, 'height': 0, 'words': [], 'events': [],
                            'issues': ['skipped_after_early_failure'], 'status': 'skipped'})
                page.close()
                original_page.close()
                return {'accepted': False, 'unsupported': True, 'reasons': scope_issues,
                        'page_count': len(document.pages), 'ocr_page_count': ocr_count,
                        'pages': [*page_reports, {'page': index + 1, 'method': 'text', 'rows': 0, 'issues': scope_issues}]}
            if hints is not None:
                from accounting.statement_hints import document_word_ids
                excluded = document_word_ids(hints, index + 1)
                row_words = [w for w in words if w['id'] not in excluded]
            else:
                row_words = words
            if layouts:
                errors = []
                page_row_count = 0
                selected_row_bottom = 0
                ordered_layouts = sorted(layouts, key=lambda item: item['top'])
                source_bottoms = []
                for layout_index, layout in enumerate(ordered_layouts):
                    source_bottoms.append(layout.get('bottom', page.height))
                    layout['summary_bottom'] = ordered_layouts[layout_index + 1].get('header_top', ordered_layouts[layout_index + 1]['top'] - 20) if layout_index + 1 < len(ordered_layouts) else page.height
                    layout['bottom'] = min(layout.get('bottom', page.height), layout['summary_bottom'])
                    if page_trace is not None:
                        event = _trace_layout(layout, page, index + 1)
                        page_trace.append({'page': index + 1, 'kind': 'table', **event})
                    page_meta = extract_metadata(metadata_pages[:1])
                    if hints is not None:
                        from accounting.statement_hints import merge_metadata
                        merge_metadata(page_meta, hints)
                    summary_dates = page_meta.get('summary', {})
                    period = (summary_dates.get('statement_start_date'), summary_dates.get('statement_end_date'))
                    period = period if all(period) else None
                    page_rows, issues, prefix = _read_rows(page, row_words, layout, index + 1, scanned,
                                                           prior_rows=rows, period=period, trace=page_trace,
                                                           row_offset=len(rows), printed_out=printed_totals)
                    selected_row_bottom = max(selected_row_bottom,
                                              max((fragment.get('tail_bottom', 0) for fragment in page_rows), default=0))
                    if prefix:
                        next_top = min((w['top'] for values in (page_rows[0]['cells'].values() if page_rows else ())
                                        for w in values), default=None)
                        merged = _merge_prefix(rows[-1] if rows else None, prefix, page, layout, index + 1, next_top)
                        if not merged:
                            issues.append('unowned_continuation_text')
                        if page_trace is not None:
                            page_trace.append({'page': index + 1, 'kind': 'continuation' if merged else 'unresolved',
                                               'classification': 'continuation' if merged else 'unresolved',
                                               'owner': rows[-1].get('row_id') if merged and rows else None,
                                               'from_page': rows[-1]['page_number'] if merged and rows else None,
                                               'reasons': [] if merged else ['unowned_continuation_text'],
                                               'text': _text(prefix), 'rect': _rect(prefix, page, index + 1)})
                    for row_id, fragment in enumerate(page_rows, start=len(rows) + 1):
                        fragment['row_id'] = row_id
                    rows.extend(page_rows)
                    # Only the final transaction can own the next page's
                    # continuation. Release word-cell lists for completed rows.
                    for row_index in range(len(rows) - len(page_rows) - 1, len(rows) - 1):
                        if row_index < 0:
                            continue
                        completed, issue = _finish_fragment(rows[row_index])
                        if issue:
                            issues.append(issue)
                        elif completed:
                            rows[row_index] = completed
                    page_row_count += len(page_rows)
                    errors.extend(issues)
                    previous = layout
                # Every date/financial line must belong to a selected table.
                # Finite ruled-table bounds are the strongest orphan boundary;
                # inferred/header layouts use the parsed row count and column
                # ownership so statement-period metadata is not mistaken for a
                # transaction.
                finite_bottom = max((bottom for bottom in source_bottoms
                                     if bottom < page.height - 1), default=None)
                candidates = []
                for line in lines(row_words):
                    if not any(_financial_line(line, layout) for layout in ordered_layouts):
                        continue
                    center_y = _center(line[0])[1]
                    inside_table = any(layout['top'] - 1 <= center_y <= layout.get('bottom', page.height) + 1
                                       for layout in ordered_layouts)
                    if finite_bottom is not None and (inside_table or center_y <= finite_bottom + 5):
                        continue
                    candidates.append(line)
                if finite_bottom is None:
                    financial_lines = [line for line in lines(row_words)
                                       if any(_financial_line(line, layout) for layout in ordered_layouts)]
                    outside_financial = financial_lines[page_row_count:]
                else:
                    outside_financial = candidates
                if outside_financial:
                    errors.append('unassigned_financial_value')
                    if page_trace is not None:
                        page_trace.extend({'page': index + 1, 'kind': 'unresolved',
                                           'classification': 'outside_table',
                                           'owner': None, 'reason': 'unassigned_financial_value',
                                           'reasons': ['unassigned_financial_value'],
                                           'rect': _rect(line, page, index + 1)}
                                          for line in outside_financial)
                # A second table can be shifted beyond the selected columns.
                # Require its own date/financial header before treating a
                # date-plus-two-money line below the selected body as an
                # orphan; this avoids rejecting ordinary period metadata.
                external_header = any(
                    _center(line[0])[1] > selected_row_bottom + 5 and _external_financial_header(line)
                    for line in lines(row_words) if line
                )
                if external_header:
                    known = {tuple(id(word) for word in line) for line in outside_financial}
                    shifted_orphans = [line for line in lines(row_words)
                                       if line and _center(line[0])[1] > selected_row_bottom + 5
                                       and _external_financial_row(line)
                                       and tuple(id(word) for word in line) not in known]
                    if shifted_orphans:
                        errors.append('unassigned_financial_value')
                        if page_trace is not None:
                            page_trace.extend({'page': index + 1, 'kind': 'unresolved',
                                               'classification': 'outside_table',
                                               'owner': None, 'reason': 'unassigned_financial_value',
                                               'reasons': ['unassigned_financial_value'],
                                               'rect': _rect(line, page, index + 1)}
                                              for line in shifted_orphans)
                if page_trace is not None:
                    outside = [w for w in words if not any(layout['top'] <= _center(w)[1] <= layout['bottom'] for layout in ordered_layouts)]
                    for line in lines(outside):
                        text = _text(line)
                        is_summary = _summary_trace_line(text)
                        is_heading = any(layout.get('header_top', layout['top'] - 20) <= _center(line[0])[1] < layout['top'] for layout in ordered_layouts)
                        page_trace.append({'page': index + 1, 'kind': 'summary' if is_summary else 'table_heading' if is_heading else 'metadata_or_disclosure',
                                           'classification': 'summary' if is_summary else 'heading' if is_heading else 'disclosure',
                                           'owner': None,
                                           **({'reasons': []} if is_summary else {}),
                                           'text': text, 'rect': _rect(line, page, index + 1)})
                reasons.extend(errors)
                page_reports.append({'page': index + 1, 'method': 'ocr' if scanned else 'text',
                                     'rows': page_row_count, 'issues': sorted(set(errors))})
            else:
                # A non-table page is accepted only if it is an explicit summary,
                # disclosure or empty page without transaction-like date/money lines.
                text = re.sub(r'\s+', '', _text(words).lower())
                financial_lines = [line for line in lines(words) if row_has_date(line) and sum(parse_money(w['text']) is not None for w in line) >= 2]
                safe = not words or (not financial_lines and bool(re.search(r'statementsummary|disclaimer|importantinformation|abbreviations|endofstatement|transactionsummary|legendsfortransactions|transactioncodesinyouraccountstatement', text)))
                prose = False
                if not safe and words and not financial_lines:
                    # Cover/promo/nominee prose: no date tokens and no decimal or
                    # currency amounts anywhere, so it cannot hide transactions.
                    page_text = _text(words)
                    prose = (not DATE_TOKEN.search(page_text)
                             and not re.search(r'\d[\d,]*\.\d{2}\b|₹|\bINR\b|\bRs\.?\s*\d', page_text, re.I)
                             and sum(bool(re.fullmatch(r'[A-Za-z][A-Za-z\'&-]*[.,:;!?]?', w['text'])) for w in words) >= max(20, int(0.8 * len(words))))
                    safe = prose
                if not safe and words and not financial_lines:
                    # Cover/summary page: every amount sits on a labelled summary line
                    # (opening/closing balance, totals) and no line pairs a date with money.
                    money_lines = [line for line in lines(words) if any(re.search(r'\d[\d,]*\.\d{2}\b', w['text']) for w in line)]
                    summary_label = re.compile(r'opening|closing|balance|total|debits?|credits?|withdrawals?|deposits?|count', re.I)
                    if money_lines and all(summary_label.search(_text(line)) and not row_has_date(line) for line in money_lines):
                        safe = True
                if not safe:
                    reasons.append('unrecognized_page')
                page_reports.append({'page': index + 1, 'method': 'ocr' if scanned else 'text', 'rows': 0, 'issues': [] if safe else ['unrecognized_page'],
                                     **({'non_statement_page': True} if prose else {})})
                if page_trace is not None and not safe:
                    page_trace.append({'page': index + 1, 'kind': 'unresolved', 'classification': 'page',
                                       'reasons': ['unrecognized_page'], 'rect': _rect(words, page, index + 1)})
            if trace is not None and trace_dir:
                trace.extend(page_trace)
            _write_page_trace(trace_dir, index + 1, {
                'page': index + 1, 'width': _display_size(page)[0], 'height': _display_size(page)[1],
                'words': _trace_words(words, page, index + 1),
                'events': page_trace or [],
                'issues': page_reports[-1].get('issues', []) if page_reports else [],
                'status': 'ok'})
            page.close()
            original_page.close()
            if len(rows) > MAX_RECORDS:
                reasons.append('record_limit')
                break
        page_count = len(document.pages)
    if trace_dir and read_pages < page_count:
        for number in range(read_pages + 1, page_count + 1):
            _write_page_trace(trace_dir, number, {
                'page': number, 'width': 0, 'height': 0, 'words': [], 'events': [],
                'issues': ['skipped_after_early_failure'], 'status': 'skipped'})
    fragments = rows
    rows = []
    unresolved_regions = []
    for fragment in fragments:
        row, issue = _finish_fragment(fragment)
        if issue:
            reasons.append(issue)
            unresolved_regions.append({'reason':issue, 'source_rects':fragment.get('source_rects', [])})
        else:
            rows.append(row)
    meta = extract_metadata(metadata_pages)
    if hints is not None:
        from accounting.statement_hints import merge_summaries, merge_metadata
        try:
            merge_metadata(meta, hints)
            merge_summaries(meta, rows, hints)
        except ValueError as exc:
            reasons.append(str(exc))
    summary = meta.pop('summary', {})
    for printed in printed_totals:
        for field, value in printed.items():
            if summary.get(field) is None:
                summary[field] = value
    summary_evidence, summary_errors = _resolve_summary_candidates(rows, summary, meta.pop('summary_candidates', {}))
    reasons.extend(summary_errors)
    if not summary_errors:
        _supply_safe_closing(rows, summary)
    if meta.pop('unresolved_summary', False):
        reasons.append('unresolved_printed_summary')
    if any(row.get('source_reversal') for row in rows):
        summary_evidence['printed_summary'] = dict(summary)
        summary_evidence['normalization'] = 'signed_column_reversals'
        summary = _canonical_summary(rows, summary)
    # Bank mastheads are often images even in otherwise digital statements.
    # OCR only the first page to fill explicit missing identity fields.
    if allow_ocr and metadata_pages and page_reports and page_reports[0]['method'] == 'text' and (not meta.get('bank_name') or not meta.get('account_number')):
        from accounting.local_ocr import ocr_words
        identity = extract_metadata([ocr_words(file_path, 0)])
        if not identity.get('conflicts'):
            for field in ('bank_name', 'account_number'):
                if not meta.get(field):
                    meta[field] = identity.get(field, '')
        ocr_count += 1
        page_reports[0]['metadata_ocr'] = True
    conflicts = meta.pop('conflicts', [])
    if conflicts:
        reasons.append('conflicting_statement_metadata')
        if any(c['field'] == 'account_number' for c in conflicts):
            reasons.append('unsupported_multiple_accounts')
    checks = _summary_checks(rows, summary)
    order = 'physical'
    if checks and rows and not _summary_checks(list(reversed(rows)), summary):
        rows.reverse()
        checks = []
        order = 'reversed_physical'
    if checks and rows:
        normalized = _per_page_order(rows, summary)
        if normalized is not None:
            rows[:] = normalized
            checks = []
            order = 'per_page_normalized'
    reasons.extend(checks)
    if not rows:
        reasons.append('no_transactions')
    if len(page_reports) != page_count:
        reasons.append('incomplete_page_coverage')
    if not meta.get('account_number'):
        reasons.append('missing_account_number')
    for source_order, row in enumerate(rows, 1):
        row['source_order'] = source_order
    activities = [row for row in rows if row.get('activity_status')]
    rows = [row for row in rows if not row.get('activity_status')]
    if not rows:
        reasons.append('no_transactions')
    missing_metadata = [field for field in ('bank_name',) if not meta.get(field)]
    return {'accepted': not reasons, 'unsupported': any(r.startswith('unsupported_') for r in reasons),
            'strategy': strategy, 'unresolved_regions':unresolved_regions,
            'reasons': sorted(set(reasons)), 'transactions': rows,
            **({'source_activities': activities} if activities else {}),
            **({'trace': trace} if debug else {}),
            'meta': meta, 'summary': summary, 'diagnostics': {'transaction_order': order}, 'summary_evidence': summary_evidence, 'missing_metadata': missing_metadata,
            'page_count': page_count, 'ocr_page_count': ocr_count, 'pages': page_reports}


def extract_local_statement(file_path, *args, **kwargs):
    """Read a statement with one document-wide numeric date order (DD/MM unless MM/DD is proven)."""
    from accounting.statement_fields import date_order, detect_day_first_pdf
    with date_order(detect_day_first_pdf(file_path)):
        return _extract_local_statement_impl(file_path, *args, **kwargs)


def _page_chain(group):
    """True/False when a page's own running balances prove/refute this order; None if unknown."""
    if len(group) < 2 or any(row.get('balance') is None or row.get('source_reversal') for row in group):
        return None
    for previous, row in zip(group, group[1:]):
        delta = row['amount'] if row['direction'] == 'Deposit' else -row['amount']
        if previous['balance'] + delta != row['balance']:
            return False
    return True


def _per_page_order(rows, summary):
    """Normalise statements whose pages disagree on newest-first/oldest-first order.

    Each page is oriented by its own running-balance chain; the whole result must
    still pass the zero-tolerance summary/balance checks or it is discarded.
    """
    pages = []
    for row in rows:
        if not pages or pages[-1][0] != row.get('page_number'):
            pages.append((row.get('page_number'), []))
        pages[-1][1].append(row)
    if len(pages) < 2:
        return None
    oriented, changed = [], False
    for _, group in pages:
        forward, backward = _page_chain(group), _page_chain(group[::-1])
        if backward and not forward:
            oriented.append(group[::-1])
            changed = True
        else:
            oriented.append(group)
    if not changed:
        return None
    for sequence in (oriented, oriented[::-1]):
        candidate = [row for group in sequence for row in group]
        if not _summary_checks(candidate, summary):
            return candidate
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('path')
    parser.add_argument('--debug', action='store_true')
    parser.add_argument('--strategy', choices=STRATEGIES, default='existing')
    parser.add_argument('--trace-dir')
    parser.add_argument('--hints-file')
    parser.add_argument('--config-file')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--no-ocr', action='store_true')
    group.add_argument('--ocr', action='store_true', help='opt in to local OCR (requires local-ocr extra)')
    args = parser.parse_args()
    try:
        with redirect_stdout(sys.stderr):
            result = extract_local_statement(args.path, allow_ocr=args.ocr, debug=args.debug,
                                             strategy=args.strategy, trace_dir=args.trace_dir,
                                             hints=json.loads(Path(args.hints_file).read_text()) if args.hints_file else None,
                                             library_config=json.loads(Path(args.config_file).read_text()) if args.config_file else None)
    except Exception as exc:
        # Uploaded text and paths do not belong in operational error messages.
        result = {'accepted': False, 'reasons': [type(exc).__name__]}
    print(json.dumps(result, default=str))


if __name__ == '__main__':
    main()
