"""PDF table geometry shared by all local statement layouts; no bank templates."""
import re
from statistics import median

from accounting.imports import ALIASES, key
from accounting.statement_fields import lines, parse_date, parse_money, row_has_date

REFERENCE_FIELDS = frozenset({'reference', 'transaction_id', 'cheque_number'})


def heading(value):
    text = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', str(value or ''))
    text = re.sub(r'\b(?:INR|Rs\.?|rupees)\b|[₹()]', ' ', text, flags=re.I)
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) > 80 or re.search(r'\d', text):
        return None
    normalized = key(text)
    if normalized in ('transactionid', 'txnid', 'transactionnumber'):
        return 'transaction_id'
    if normalized in ('chequeno', 'chequenumber', 'chqno', 'chqnumber'):
        return 'cheque_number'
    if normalized in ('valuedate', 'valuedt', 'valuedat'):
        return 'value_date'
    if re.fullmatch(r'(?:transaction|txn)?(?:post|posted|posting|book|booking|entry)date(?:time)?', normalized):
        return 'posting_date'
    if re.fullmatch(r'(?:transaction|txn|tran|settlement)?date(?:time)?|dateoftransaction|datetransaction|dt', normalized):
        return 'date'
    if normalized in ('drcr', 'crdr', 'debitcredit', 'creditdebit'):
        return 'direction'
    if normalized in ('amountdrcr', 'amountcrdr', 'transactionamountdrcr', 'transactionamountcrdr'):
        return 'amount'
    if normalized in ('withdrawalamtdr', 'withdrawalamountdr', 'debitamountdr'):
        return 'debit'
    if normalized in ('depositamtcr', 'depositamountcr', 'creditamountcr'):
        return 'credit'
    for field in ('direction', 'balance', 'debit', 'credit', 'reference', 'description', 'amount'):
        if normalized in ALIASES[field]:
            return field
    if normalized in ('transaction', 'transactionvalue', 'transactionamt', 'txnamount', 'signedamount'):
        return 'amount'
    if normalized in ('availablebalance', 'balanceamount', 'runningbal', 'closingbal'):
        return 'balance'
    if normalized in ('withdrawal', 'withdrawals', 'debits', 'dr', 'debitamt', 'withdrawalamt'):
        return 'debit'
    if normalized in ('deposit', 'deposits', 'credits', 'cr', 'creditamt', 'depositamt'):
        return 'credit'
    tokens = set(re.findall(r'[a-z]+', text.lower()))
    if tokens & {'narration', 'particulars', 'description', 'remarks', 'details', 'memo'} and tokens <= {
            'narration', 'particulars', 'description', 'remarks', 'details', 'memo', 'transaction', 'txn', 'text'}:
        return 'description'
    if tokens & {'cheque', 'chq', 'reference', 'ref', 'instrument', 'utr'} and tokens <= {
            'cheque', 'chq', 'reference', 'ref', 'instrument', 'utr', 'no', 'number', 'id',
            'transaction', 'txn', 'trace', 'bank', 'customer'}:
        return 'reference'
    return None


def _resolve_columns(fields):
    fields = dict(fields)
    if {'debit', 'credit'} & fields.keys() and {'amount', 'direction'} & fields.keys():
        return None  # Competing monetary conventions must not silently discard a column.
    if 'posting_date' in fields:
        if 'date' in fields:
            fields['transaction_date'] = fields['date']
        fields['date'] = fields.pop('posting_date')
    if 'date' not in fields and 'value_date' in fields:
        fields['date'] = fields.pop('value_date')
    if not {'date', 'description'} <= fields.keys():
        return None
    if {'debit', 'credit'} <= fields.keys():
        mode = 'split'
    elif 'amount' in fields:
        mode = 'amount_direction' if 'direction' in fields else 'signed'
    else:
        return None
    return fields, mode


def auxiliary_heading(value):
    return key(value) in ('no', 'srno', 'sno', 'slno', 'serialno', 'serialnumber', 'channel', 'branch', 'branchcode', 'sol', 'solid',
                          'initbr', 'initbranch', 'initiatingbranch', 'brcode', 'txnbranch', 'homebranch')


def table_layouts(page, settings=None):
    found = []
    tables = page.find_tables(settings or {})
    for table in tables:
        table_rows = table.extract()
        for index, row in enumerate(table_rows):
            fields = {}
            duplicate = False
            for ci, cell in enumerate(row):
                name = heading(cell)
                if name:
                    if name in fields:
                        duplicate = True
                        break
                    fields[name] = ci
            resolved = None if duplicate else _resolve_columns(fields)
            if not resolved:
                continue
            fields, mode = resolved
            rects = table.rows[index].cells
            if any(rects[ci] is None for ci in fields.values()):
                continue
            columns = {name: (rects[ci][0], rects[ci][2]) for name, ci in fields.items()}
            covered = set(fields.values())
            if settings and settings.get('vertical_strategy') == 'text':
                # Word alignment can split a wide narration into several fake
                # columns. An empty header does not define a new semantic field.
                for name in ('description', *REFERENCE_FIELDS):
                    if name not in fields:
                        continue
                    ci = fields[name] + 1
                    while ci < len(row) and not str(row[ci] or '').strip() and rects[ci]:
                        columns[name] = (columns[name][0], rects[ci][2])
                        covered.add(ci)
                        ci += 1
            has_rows = any(str(cell or '').strip() for body_row in table_rows[index + 1:] for cell in body_row)
            row_bounds = [tuple(r.bbox) for r in table.rows[index + 1:]] if has_rows else []
            found.append({'columns': columns, 'mode': mode,
                          'top': max(rects[ci][3] for ci in fields.values()),
                          'header_top': min(rects[ci][1] for ci in fields.values()),
                          'x0': table.bbox[0], 'x1': table.bbox[2],
                          'bottom': table.bbox[3] if has_rows else page.height,
                          'width': page.width, 'row_bounds': row_bounds, 'fresh_header': True,
                          'serial_columns': [(c[0], c[2]) for ci, c in enumerate(rects) if c and key(row[ci]) == 'no'],
                          'auxiliary': [(c[0], c[2]) for ci, c in enumerate(rects) if c and ci not in covered
                                        and auxiliary_heading(row[ci])],
                          'borderless': bool(settings and settings.get('vertical_strategy') == 'text')})
    return found, tables


def header_layout(words, width):
    """Infer borderless columns from semantic headings and body alignment."""
    grouped = lines(words)
    candidates = []
    for line_index in range(len(grouped)):
        header = _header_words(grouped, line_index)
        if not any(heading(word['text']) for word in header):
            continue
        fields, selected, ambiguous = _field_spans(header)
        if ambiguous:
            continue
        resolved = _resolve_columns(fields)
        if not resolved:
            continue
        fields, mode = resolved
        used = {index for start, end in selected.values() for index in range(start, end)}
        positions = [(word['x0'] + word['x1']) / 2 for index, word in enumerate(header)
                     if index not in used]
        columns = _header_columns(fields, positions, width)
        if not columns:
            continue
        top = max(header[end - 1]['bottom'] for _, end in selected.values())
        observed = _body_centers(grouped, top, columns)
        adjusted = dict(fields)
        for name, center in observed.items():
            adjusted[name] = center
        if adjusted != fields:
            refined = _header_columns(adjusted, positions, width)
            if refined:
                columns = refined
        columns = _gutter_boundaries(grouped, top, columns)
        support = sum(1 for line in grouped if min(word['top'] for word in line) > top
                      and row_has_date(line)
                      and any(parse_money(word['text']) is not None
                              and any(_left <= (word['x0'] + word['x1']) / 2 <= _right
                                      for _left, _right in columns.values())
                              for word in line))
        candidates.append((support, len(fields), -top, columns, mode, top))
    if candidates:
        best = max(candidates, key=lambda candidate: candidate[:3])
        if any(candidate[:3] == best[:3] and candidate[3:5] != best[3:5] for candidate in candidates):
            return None
        _, _, _, columns, mode, top = best
        order = tuple(sorted(columns, key=lambda name: columns[name][0]))
        auxiliary = _auxiliary_spans(grouped, top, columns, width)
        return {'columns': columns, 'mode': mode, 'top': top,
                'bottom': float('inf'), 'x0': 0, 'x1': width, 'width': width,
                'borderless': True, 'row_bounds': [], 'auxiliary': auxiliary, 'fresh_header': True,
                **({'inline_order': order} if order == ('date', 'description', 'amount', 'balance') else {})}
    return None


def compatible(previous, current):
    if not previous or previous.get('mode', 'split') != current.get('mode', 'split'):
        return False
    fields = {'date', 'description', 'debit', 'credit', 'amount', 'direction', 'balance', *REFERENCE_FIELDS}
    if previous['columns'].keys() & fields != current['columns'].keys() & fields:
        return False
    return all(abs(a / previous['width'] - b / current['width']) < .015
               for name in previous['columns'].keys() & fields
               for a, b in zip(previous['columns'][name], current['columns'][name]))


def _body_line(row, max_gap=12):
    """A line carrying a (possibly word-split) date or a decimal amount is body text."""
    if any(parse_money(w['text']) is not None and re.search(r'\d[.,]\d{2}\b', w['text']) for w in row):
        return True
    ordered = sorted(row, key=lambda w: w['x0'])
    for size in (1, 2, 3):
        for i in range(len(ordered) - size + 1):
            window = ordered[i:i + size]
            if all(b['x0'] - a['x1'] <= max_gap for a, b in zip(window, window[1:])) and parse_date(' '.join(w['text'] for w in window)):
                return True
    return False


def _auxiliary_spans(grouped, top, columns, width):
    """Bounds for recognised non-financial columns (serial no., branch code) between semantic columns."""
    header = [w for row in grouped for w in row if w['bottom'] <= top + 1 and w['bottom'] >= top - 30]
    header = sorted(header, key=lambda w: (w['x0'], w['top']))
    clusters = []
    for word in header:
        center = (word['x0'] + word['x1']) / 2
        if any(left <= center <= right for left, right in columns.values()):
            continue
        if clusters and word['x0'] - max(w['x1'] for w in clusters[-1]) <= 12:
            clusters[-1].append(word)
        else:
            clusters.append([word])
    spans = []
    for cluster in clusters:
        by_line = {}
        for w in cluster:
            by_line.setdefault(round(w['top']), []).append(w)
        texts = [' '.join(w['text'] for w in sorted(cluster, key=lambda w: (w['top'], w['x0'])))]
        texts += [' '.join(w['text'] for w in sorted(ws, key=lambda w: w['x0'])) for ws in by_line.values()]
        matched = [ws for ws in by_line.values() if auxiliary_heading(' '.join(w['text'] for w in sorted(ws, key=lambda w: w['x0'])))]
        if auxiliary_heading(texts[0]):
            matched = [cluster]
        if not matched:
            continue
        cluster = matched[0]
        x0, x1 = min(w['x0'] for w in cluster), max(w['x1'] for w in cluster)
        left = max((r for _, r in columns.values() if r <= x0 + 1), default=0)
        right = min((l for l, _ in columns.values() if l >= x1 - 1), default=width)
        if right > left:
            spans.append((left, right))
    return spans


def _header_words(grouped, index):
    """Include nearby wrapped labels without treating a body date as a label."""
    selected = list(grouped[index])
    last_bottom = max(word['bottom'] for word in selected)
    for following in grouped[index + 1:index + 3]:
        gap = min(word['top'] for word in following) - last_bottom
        if gap < 0 or gap > 8:
            break
        if _body_line(following):
            break  # Tight spacing: the first transaction row is never part of the header.
        if any(re.search(r'\d{4}', word['text']) for word in following):
            # Wrapped column labels never carry long digit runs; reference
            # numbers, account numbers and years mark spilled body text.
            break
        selected.extend(word for word in following if not parse_date(word['text']))
        last_bottom = max(last_bottom, *(word['bottom'] for word in following))
    return sorted(selected, key=lambda word: (word['x0'], word['top']))


def _field_spans(words):
    """Resolve the best non-overlapping semantic spans from header words."""
    options = {}
    for start in range(len(words)):
        for end in range(start + 1, min(len(words), start + 4) + 1):
            if end - start > 1 and any(words[pos]['x0'] - words[pos - 1]['x1'] > 80
                                       for pos in range(start + 1, end)):
                break
            name = heading(' '.join(word['text'] for word in words[start:end]))
            if name:
                options.setdefault(start, []).append((end, name))
    all_spans = [(start, end, name) for start, choices in options.items()
                 for end, name in choices]
    recognized = [(start, end, name) for start, end, name in all_spans
                  if not any(other_start <= start and end <= other_end
                             and (other_start, other_end) != (start, end)
                             for other_start, other_end, _ in all_spans)]
    ambiguous = any(left_name == right_name
                    and (left_end <= right_start or right_end <= left_start)
                    for left_start, left_end, left_name in recognized
                    for right_start, right_end, right_name in recognized
                    if (left_start, left_end) != (right_start, right_end))
    for values in options.values():
        values.sort(key=lambda item: item[0], reverse=True)

    cache = {}
    def choose(index, used):
        cache_key = (index, tuple(sorted(used)))
        if cache_key in cache:
            return cache[cache_key]
        if index >= len(words):
            return (0, 0, {})
        best = choose(index + 1, used)
        for end, name in options.get(index, ()):
            if name in used:
                continue
            count, covered, fields = choose(end, used | {name})
            candidate = (count + 1, covered + end - index, {name: (index, end), **fields})
            if candidate[:2] > best[:2]:
                best = candidate
        cache[cache_key] = best
        return best

    _, _, chosen = choose(0, set())
    # Two words of one span that each mean a financial field ("Date Date",
    # "Debit Debit") are a merge error. Compound non-financial labels such as
    # "Ref No./Cheque No." legitimately repeat a reference meaning.
    if any(name not in ('reference', 'description', *REFERENCE_FIELDS)
           and sum(heading(word['text']) == name for word in words[start:end]) > 1
           for name, (start, end) in chosen.items()):
        ambiguous = True
    fields = {}
    for name, (start, end) in chosen.items():
        fields[name] = (min(word['x0'] for word in words[start:end])
                        + max(word['x1'] for word in words[start:end])) / 2
    if 'debit' in fields and 'credit' in fields:
        fields.pop('amount', None)
        fields.pop('direction', None)
    return fields, chosen, ambiguous


def _header_columns(fields, positions, width):
    centers = dict(fields)
    ordered = sorted(centers.values())
    if len(ordered) != len(set(ordered)) or any(b - a < max(3, width * .006)
                                                 for a, b in zip(ordered, ordered[1:])):
        return None
    # Unknown heading words still bound an unrecognised column, while semantic
    # anchors may move when observed body values provide stronger evidence.
    all_positions = sorted(set(ordered) | set(positions))
    columns = {}
    for name, center in centers.items():
        left = max((position for position in all_positions if position < center), default=0)
        right = min((position for position in all_positions if position > center), default=width)
        columns[name] = ((left + center) / 2 if left else 0,
                         (right + center) / 2 if right != width else width)
    return columns


def _body_centers(grouped, top, columns):
    observed = {name: [] for name in columns}
    for line in grouped:
        if min(word['top'] for word in line) <= top:
            continue
        if not any(parse_date(word['text']) for word in line):
            continue
        for name, (left, right) in columns.items():
            values = [word for word in line
                      if left <= (word['x0'] + word['x1']) / 2 <= right]
            if name == 'date':
                values = [word for word in values if parse_date(word['text'])]
            elif name in ('debit', 'credit', 'amount', 'balance'):
                values = [word for word in values if parse_money(word['text']) is not None]
            if values:
                observed[name].append(median((word['x0'] + word['x1']) / 2 for word in values))
    return {name: median(values) for name, values in observed.items() if values}


def continued_layout(previous, page, words, tables, scanned=False):
    if previous is None:
        return None
    scale = page.width / previous['width']
    columns = {name: (a * scale, b * scale) for name, (a, b) in previous['columns'].items()}
    if not scanned:
        for table in tables:
            edges = sorted({c.bbox[0] for c in table.columns} | {table.bbox[2]})
            if all(any(abs(x - edge) < 3 for edge in edges) for bounds in columns.values() for x in bounds):
                return {**previous, 'fresh_header': False, 'columns': columns, 'width': page.width, 'top': table.bbox[1],
                        'bottom': table.bbox[3], 'row_bounds': [tuple(r.bbox) for r in table.rows]}
        if not previous.get('borderless'):
            return None
    anchors = [w for w in words if parse_date(w['text']) and columns['date'][0] <= (w['x0'] + w['x1']) / 2 <= columns['date'][1]]
    if not anchors:
        return None
    top = min(previous['top'], min((w['top'] - 2 for w in anchors), default=previous['top']))
    top = _continuation_top(words, columns, min(w['top'] for w in anchors), top)
    return {**previous, 'fresh_header': False, 'columns': columns, 'width': page.width, 'top': top, 'bottom': page.height, 'row_bounds': []}


TEXT_FIELDS = ('description', *REFERENCE_FIELDS, 'reference')


def _continuation_top(words, columns, first_anchor, top):
    """Extend a headerless page's body upward over a carried-over narration block.

    Lines directly stacked above the first dated row whose words all sit in
    text columns (no date, no money) are the spill of the previous page's last
    row. A running header, title or summary line breaks the stack."""
    text_columns = [bounds for name, bounds in columns.items() if name in TEXT_FIELDS]
    if not text_columns:
        return top
    above = [line for line in lines([w for w in words if w['bottom'] <= first_anchor + .5])]
    edge = first_anchor
    for line in reversed(above):
        line_top = min(w['top'] for w in line)
        height = max(w['bottom'] - w['top'] for w in line)
        if edge - max(w['bottom'] for w in line) > max(4.0, height * 1.2):
            break
        if any(parse_date(w['text']) or parse_money(w['text']) is not None and re.search(r'\d[.,]\d{2}\b', w['text'])
               for w in line):
            break
        if not all(any(left <= (w['x0'] + w['x1']) / 2 <= right for left, right in text_columns) for w in line):
            break
        edge = line_top
    return min(top, edge - 1) if edge < first_anchor else top


_MONEY_FIELDS = ('debit', 'credit', 'amount', 'balance', 'direction')


def _gutter_boundaries(grouped, top, columns):
    """Place a boundary between two adjacent non-financial columns in the printed gutter.

    Header midpoints ignore how far left-aligned text runs: long narration can
    cross the midpoint and leak trailing words into a reference column. Between
    the first and last dated rows, the whitespace gap nearest the header boundary that
    no body word crosses is the printed gutter. Without such a gap the
    header-derived boundary stays unchanged."""
    dated = [index for index, line in enumerate(grouped)
             if min(word['top'] for word in line) > top and row_has_date(line)]
    if not dated:
        return columns
    body = [word for line in grouped[dated[0]:dated[-1] + 1] for word in line]
    order = sorted(columns, key=lambda name: columns[name][0])
    adjusted = dict(columns)
    for left_name, right_name in zip(order, order[1:]):
        if left_name in _MONEY_FIELDS or right_name in _MONEY_FIELDS:
            continue
        (left_start, boundary), (_, right_end) = adjusted[left_name], adjusted[right_name]
        if abs(boundary - adjusted[right_name][0]) > .5:
            continue
        low = (left_start + boundary) / 2
        high = right_end
        spans = sorted((max(low, word['x0']), min(high, word['x1'])) for word in body
                       if word['x1'] > low and word['x0'] < high)
        if not spans:
            continue
        gaps, cursor = [], low
        for start, end in spans:
            if start > cursor:
                gaps.append((start - cursor, cursor, start))
            cursor = max(cursor, end)
        gaps = [gap for gap in gaps if gap[0] >= 3]
        if not gaps:
            continue
        # The gutter nearest the header-derived boundary (containing it when
        # possible); a wider gap elsewhere separates different content.
        _, start, end = min(gaps, key=lambda gap: (max(0, gap[1] - boundary, boundary - gap[2]), -gap[0]))
        # Anchor on the right column's content edge, which repeats on every
        # page, so continued pages stay compatible however long narration runs.
        middle = end - min(2.0, (end - start) / 2)
        if middle == boundary or not low < middle < right_end - 3:
            continue  # The gutter must leave both columns a body.
        # Both columns must keep their own content on their own side.
        adjusted[left_name] = (left_start, middle)
        adjusted[right_name] = (middle, right_end)
    return adjusted
