"""Source-bound layout hints. No model calls, generated code or monetary repairs."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from accounting.statement_fields import lines, parse_date, parse_money
from accounting.statement_layout import _body_centers, _header_columns, _resolve_columns, heading

ROLE = Literal['date', 'posting_date', 'value_date', 'description', 'reference', 'transaction_id', 'cheque_number',
               'debit', 'credit', 'amount', 'direction', 'balance', 'auxiliary']


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class ColumnHint(StrictModel):
    role: ROLE
    word_ids: list[str] = Field(min_length=1, max_length=8)


class LayoutHint(StrictModel):
    region_id: str
    columns: list[ColumnHint] = Field(min_length=3, max_length=10)
    convention: Literal['split', 'amount_direction', 'signed']
    evidence_word_ids: list[str] = Field(max_length=12)
    regrouped: bool = False


class SummaryHint(StrictModel):
    field: Literal['opening_balance', 'closing_balance', 'total_debits', 'total_credits',
                   'debit_count', 'credit_count', 'transaction_count']
    scope: Literal['document', 'page', 'carry_forward']
    label_ids: list[str] = Field(min_length=1, max_length=12)
    value_ids: list[str] = Field(min_length=1, max_length=4)


class MetadataHint(StrictModel):
    field: Literal['account_number', 'account_holder', 'bank_name', 'branch', 'ifsc', 'currency', 'period',
                   'statement_start_date', 'statement_end_date']
    label_ids: list[str] = Field(max_length=12)
    value_ids: list[str] = Field(min_length=1, max_length=16)


class HintResponse(StrictModel):
    layouts: list[LayoutHint] = Field(max_length=8)
    summaries: list[SummaryHint] = Field(max_length=32)
    unresolved: list[str] = Field(max_length=16)
    metadata: list[MetadataHint] = Field(default_factory=list, max_length=64)
    disclosures: list[list[str]] = Field(default_factory=list, max_length=64)


def source_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def identify_words(words, sha, number):
    for index, word in enumerate(words):
        # IDs are scoped by source_sha256 on the evidence/hint envelope. Repeating
        # its random digest on every token makes small-model copying needlessly hard.
        word['id'] = f'p{number}w{index}'
    return words


def financial_line(row):
    return any(parse_date(w['text']) for w in row) and any(
        parse_money(w['text']) is not None and re.search(r'\d[,.]\d', w['text']) for w in row)


def heading_cells(words, ids):
    cells = []
    for word in sorted((w for w in words if w['id'] in ids), key=lambda w: (w['x0'], w['top'])):
        if not cells or word['x0'] - max(w['x1'] for w in cells[-1]) > 12:
            cells.append([])
        cells[-1].append(word)
    return [{'text': ' '.join(w['text'] for w in sorted(cell, key=lambda w: (w['top'], w['x0']))),
             'word_ids': [w['id'] for w in cell]} for cell in cells]


def region_cells(words, region):
    if not region.get('grid'):
        return heading_cells(words, region['header_ids'])
    selected = [w for w in words if w['id'] in region['header_ids']]
    return [{'text': ' '.join(w['text'] for w in sorted(cell, key=lambda w: (w['top'], w['x0']))),
             'word_ids': [w['id'] for w in cell]}
            for left, right in region['grid']['bounds']
            if (cell := [w for w in selected if left < (w['x0'] + w['x1']) / 2 < right])]


def physical_tables(page):
    # Read only printed grid geometry; table-extracted text is not source evidence.
    from contextlib import redirect_stdout
    from io import StringIO
    with redirect_stdout(StringIO()):
        return [[list(row.cells) for row in table.rows] for table in page.find_tables().tables]


def local_summary_label(label):
    return bool(re.match(r'^(?:page\s+(?:totals?|opening|closing)|(?:balance\s+)?(?:brought|carried)\s+forward|balance\s+[bc]/f|[bc]/f\b)', label.strip(), re.I))


def summary_context(evidence):
    # These figures remain in the PDF and are checked on every page by the assembler.
    excluded = {w['id'] for page in evidence['pages'] for row in lines(page['words'])
                if local_summary_label(' '.join(w['text'] for w in row)) for w in row}
    summaries = [{**region, 'word_ids': [i for i in region['word_ids'] if i not in excluded]}
                 for region in evidence['summaries']]
    return {**evidence, 'summary_mode': True, 'summaries': [r for r in summaries if r['word_ids']]}


def summary_cells(evidence, regions):
    """Physical label/value pairs, with separated currency and signs retained."""
    selected = {i for r in regions for i in r['word_ids']}
    result = []
    marker = r'[+\-−]|DR|CR|INR|Rs\.?|₹'
    for page in evidence['pages']:
        grouped = lines([w for w in page['words'] if w['id'] in selected])
        from accounting.statement_metadata import _occurrences
        for number, row in enumerate(grouped):
            if number + 1 >= len(grouped) or any(parse_money(w['text']) is not None for w in row):
                continue
            labels = [(start, end) for start, end, field in _occurrences(row, True)
                      if field in SummaryHint.model_fields['field'].annotation.__args__]
            following = grouped[number + 1]
            if (not labels or financial_line(following)
                    or min(w['top'] for w in following) - max(w['bottom'] for w in row) > 25):
                continue
            for index, (start, end) in enumerate(labels):
                left = row[start]['x0'] - 3
                right = row[labels[index + 1][0]]['x0'] - 3 if index + 1 < len(labels) else page['width']
                values = [w for w in following if left <= (w['x0'] + w['x1']) / 2 < right]
                if not values or parse_money(' '.join(w['text'] for w in values)) is None:
                    continue
                label_words = row[start:end + 1]
                result.append({'label': ' '.join(w['text'] for w in label_words),
                               'label_ids': [w['id'] for w in label_words],
                               'value': ' '.join(w['text'] for w in values), 'value_ids': [w['id'] for w in values]})
        for row in grouped:
            label, consumed = [], set()
            for index, word in enumerate(row):
                if index in consumed:
                    continue
                if parse_money(word['text']) is None:
                    label.append(word)
                    continue
                values = [word]
                while label and re.fullmatch(marker, label[-1]['text'], re.I):
                    values.insert(0, label.pop())
                if index + 1 < len(row):
                    following = row[index + 1]
                    if re.fullmatch(marker, following['text'], re.I) and following['x0'] - word['x1'] < 6:
                        values.append(following)
                        consumed.add(index + 1)
                if label:
                    result.append({'label': ' '.join(w['text'] for w in label), 'label_ids': [w['id'] for w in label],
                                   'value': ' '.join(w['text'] for w in values), 'value_ids': [w['id'] for w in values]})
                label = []
    return result


def currency_word(text):
    from accounting.local_statement import _FOREIGN_CURRENCY_CODES
    return text.upper() in _FOREIGN_CURRENCY_CODES or bool(re.fullmatch(r'inr|rs\.?|₹', text, re.I))


def pagination(row):
    return bool(re.fullmatch(r'(?:page|folio)\s*(?:no\.?\s*)?\d+\s*(?:(?:of|/)\s*\d+)?',
                             ' '.join(w['text'] for w in row), re.I))


def document_cells(evidence):
    """Find label/value pairs outside transaction bodies, including unknown labels."""
    result = []
    marker = r'[+\-−]|DR|CR|INR|Rs\.?|₹'
    summary_labels = {i for pair in summary_cells(evidence, evidence['summaries']) for i in pair['label_ids']}
    for page in evidence['pages']:
        words = page['words']
        grouped = lines(words)
        heading_ids = {i for h in evidence['headers'] if h['page'] == page['page'] for i in h['header_ids']}
        header_top = min((w['top'] for w in words if w['id'] in heading_ids), default=page['height'])
        financial = [row for row in grouped if financial_line(row)]
        last_bottom = max((w['bottom'] for row in financial for w in row), default=page['height'])
        for row in grouped:
            if any(w['id'] in heading_ids for w in row) or financial_line(row) or row[0]['text'].lower() == 'continuation:':
                continue
            if pagination(row):
                result.append({'label': ' '.join(w['text'] for w in row), 'label_ids': [w['id'] for w in row],
                               'value': '', 'value_ids': [], 'kind': 'pagination'})
                continue
            if not (max(w['bottom'] for w in row) < header_top or min(w['top'] for w in row) >= last_bottom + 16):
                continue
            if (min(w['top'] for w in row) >= last_bottom + max(32, 3 * max(w['bottom'] - w['top'] for w in row))
                    and not any(w['id'] in summary_labels or parse_money(w['text']) is not None
                                or parse_date(w['text']) for w in row)):
                result.append({'label': ' '.join(w['text'] for w in row), 'label_ids': [w['id'] for w in row],
                               'value': '', 'value_ids': [], 'kind': 'disclosure'})
                continue
            if (row is grouped[0] and max(w['bottom'] for w in row) < header_top
                    and not any(re.search(r'\d|:' if evidence.get('summary_mode') else r'\d|:|\bbank\b', w['text'], re.I) for w in row)):
                result.append({'label': 'Document title', 'label_ids': [], 'value': ' '.join(w['text'] for w in row),
                               'value_ids': [w['id'] for w in row], 'kind': 'title'})
                continue
            from accounting.statement_metadata import LABELS, _tokens
            for field in ('account_holder', 'branch', 'ifsc', 'currency'):
                for end in range(1, min(5, len(row))):
                    if ' '.join(_tokens(' '.join(w['text'] for w in row[:end]))) in LABELS[field]:
                        # Stop at the next explicit label on a multi-field line.
                        stop = next((j for j in range(end + 1, len(row))
                                     if row[j]['text'].endswith(':')), len(row))
                        values = row[end:stop]
                        result.append({'label': ' '.join(w['text'] for w in row[:end]).strip(' |:'),
                                       'label_ids': [w['id'] for w in row[:end]],
                                       'value': ' '.join(w['text'] for w in values),
                                       'value_ids': [w['id'] for w in values]})
                        break
            label, index = [], 0
            while index < len(row):
                word = row[index]
                date_end = next((end for end in range(min(len(row), index + 4), index, -1)
                                 if parse_date(' '.join(w['text'] for w in row[index:end]))), None)
                is_date = date_end is not None
                identifier = bool(label and label[-1]['text'].endswith(':')
                                  and re.fullmatch(r'[A-Za-z\d*•-]+', word['text'])
                                  and sum(c.isdigit() for c in word['text']) >= 4)
                is_value = is_date or identifier or parse_money(word['text']) is not None or currency_word(word['text'])
                if not is_value:
                    label.append(word)
                    index += 1
                    continue
                values = [word]
                index += 1
                if is_date:
                    values = row[index - 1:date_end]
                    index = date_end
                    if index < len(row) and row[index]['text'].lower() in ('to', 'through', '-', '–'):
                        end = next((end for end in range(min(len(row), index + 5), index + 1, -1)
                                    if parse_date(' '.join(w['text'] for w in row[index + 1:end]))), None)
                        if end:
                            values.extend(row[index:end])
                            index = end
                else:
                    if re.fullmatch(marker, word['text'], re.I) and index < len(row) and parse_money(row[index]['text']) is not None:
                        values.append(row[index])
                        index += 1
                    while label and re.fullmatch(marker, label[-1]['text'], re.I):
                        values.insert(0, label.pop())
                    if index < len(row) and re.fullmatch(marker, row[index]['text'], re.I) and row[index]['x0'] - values[-1]['x1'] < 6:
                        values.append(row[index])
                        index += 1
                if label and any(re.search('[A-Za-z]', w['text']) for w in label):
                    name = ' '.join(w['text'] for w in label).strip(' |:')
                    if not re.fullmatch(r'customer\s+id|micr\s+(?:code|number)|ifsc\s+(?:code|number)|account\s+statement\s+as\s+of', name, re.I):
                        result.append({'label': name, 'label_ids': [w['id'] for w in label],
                                       'value': ' '.join(w['text'] for w in values),
                                       'value_ids': [w['id'] for w in values]})
                label = []
            # Text-valued bank identity also has an explicit label/value boundary.
            colon = next((i for i, word in enumerate(row) if word['text'].endswith(':')), None)
            if colon is not None and colon + 1 < len(row):
                values = row[colon + 1:]
                if any(re.fullmatch(r'bank', w['text'], re.I) for w in values) and not any(re.search(r'\d', w['text']) for w in values):
                    result.append({'label': ' '.join(w['text'] for w in row[:colon + 1]),
                                   'label_ids': [w['id'] for w in row[:colon + 1]],
                                   'value': ' '.join(w['text'] for w in values),
                                   'value_ids': [w['id'] for w in values]})
    unique = {}
    for pair in result:
        unique.setdefault((tuple(pair['label_ids']), tuple(pair['value_ids'])), pair)
    return list(unique.values())


def regions(words, width, number, tables=()):
    """Find physical header bands without requiring recognised label names."""
    grouped = lines(words)
    result = []
    for i, row in enumerate(grouped):
        if not financial_line(row):
            continue
        above = []
        for prior in reversed(grouped[max(0, i - 3):i]):
            if prior[0]['text'].lower() == 'continuation:':
                continue
            if financial_line(prior) or min(w['top'] for w in row) - max(w['bottom'] for w in prior) > 65:
                break
            if any(re.search(r'\d', w['text']) for w in prior):
                if max(w['x1'] for w in prior) - min(w['x0'] for w in prior) < width * .3:
                    continue  # A narrow reference/narration continuation is not a heading.
                break
            above[:0] = prior
        # Physical heading cells exclude narration above the first numeric baseline.
        physical_headers = []
        for table in tables:
            for cells in table:
                if len(cells) < 3 or any(cell is None for cell in cells):
                    continue
                bottom = max(c[3] for c in cells)
                if bottom > min(w['top'] for w in row) or min(w['top'] for w in row) - bottom > 65:
                    continue
                selected = [w for w in words if any(c[0] < (w['x0'] + w['x1']) / 2 < c[2]
                            and c[1] <= (w['top'] + w['bottom']) / 2 < c[3] for c in cells)]
                if (len(selected) >= 3 and not any(re.search(r'\d', w['text']) for w in selected)
                        and max(w['x1'] for w in selected) - min(w['x0'] for w in selected) >= width * .35):
                    physical_headers.append((bottom, selected))
        if physical_headers:
            above = max(physical_headers, key=lambda item: item[0])[1]
        if len(above) < 3 or max(w['x1'] for w in above) - min(w['x0'] for w in above) < width * .35:
            continue
        if any(set(r['header_ids']) == {w['id'] for w in above} for r in result):
            continue
        region = {'region_id': f'p{number}h{len(result)}', 'page': number,
                  'header_ids': [w['id'] for w in above]}
        grids = []
        for table in tables:
            for ri, cells in enumerate(table):
                if len(cells) < 3 or any(cell is None for cell in cells):
                    continue
                if all(sum(c[0] < (w['x0'] + w['x1']) / 2 < c[2] and c[1] <= (w['top'] + w['bottom']) / 2 <= c[3]
                           for c in cells) == 1 for w in above):
                    grids.append({'bounds': [(c[0], c[2]) for c in cells],
                                  'row_bounds': [(min(c[0] for c in row if c), min(c[1] for c in row if c),
                                                  max(c[2] for c in row if c), max(c[3] for c in row if c))
                                                 for row in table[ri + 1:] if any(row)]})
        if len(grids) == 1:
            region['grid'] = grids[0]
        # Meanings survive margin changes; boundaries are recomputed from each page.
        signature = [' '.join(unicodedata.normalize('NFKC', c['text']).split())
                     for c in region_cells(above, region)]
        fingerprint = hashlib.sha256(json.dumps(signature).encode()).hexdigest()[:20]
        samples = [w for following in grouped[i:i + 5] for w in following]
        if region.get('grid'):
            samples = [w for w in words if any(box[1] <= (w['top'] + w['bottom']) / 2 < box[3]
                                              for box in region['grid']['row_bounds'][:3])]
        result.append({**region, 'signature': fingerprint, 'example_ids': [w['id'] for w in samples]})
    return result


def read_evidence(path, *, raw=False):
    import fitz
    from accounting.local_statement import _page_modes, _preflight_scope_issues, _pymupdf_words, _pymupdf_diagonal_issue

    modes = _page_modes(path)
    scope = _preflight_scope_issues(path)
    if not modes or (not raw and (scope or 'ocr' in modes)):
        raise ValueError('unsupported_or_non_native_source')
    sha = source_hash(path)
    pages, headers, summaries = [], [], []
    with fitz.open(path) as document:
        for number, page in enumerate(document, 1):
            rotation = page.rotation
            page.set_rotation(0)
            if _pymupdf_diagonal_issue(page):
                raise ValueError('unresolved_diagonal_text')
            words = identify_words(_pymupdf_words(page, number), sha, number)
            if len(words) > 50000 or any('\ufffd' in w['text'] for w in words):
                raise ValueError('unusable_text_layer')
            page_headers = regions(words, page.rect.width, number, physical_tables(page))
            headers.extend(page_headers)
            grouped = lines(words)
            for i, row in enumerate(grouped):
                text = ' '.join(w['text'] for w in row)
                if financial_line(row) or not re.search(r'opening|closing|ending|total|aggregate|turnover|summary|brought|carried', text, re.I):
                    continue
                following = grouped[i + 1] if i + 1 < len(grouped) else []
                if following and (financial_line(following) or pagination(following)
                                  or min(w['top'] for w in following) - max(w['bottom'] for w in row) > 25):
                    following = []
                block = [*row, *following]
                if any(parse_money(w['text']) is not None for w in block):
                    summaries.append({'region_id': f'p{number}s{i}', 'page': number, 'word_ids': [w['id'] for w in block]})
            pages.append({'page': number, 'width': page.rect.width, 'height': page.rect.height,
                          'rotation': rotation, 'words': words,
                          **({'fonts': sorted({re.sub(r'^[A-Z]{6}\+', '', f[3]) for f in page.get_fonts()})} if raw else {})})
    return {'source_sha256': sha, 'reader': 'pymupdf', 'pages': pages, 'headers': headers, 'summaries': summaries}


def hint_layout(page, words, region, hint):
    by_id = {w['id']: w for w in words}
    allowed = set(region['header_ids'])
    fields, claimed = {}, set()
    groups = [set(cell['word_ids']) for cell in region_cells(words, region)]
    for column in hint.columns:
        ids = set(column.word_ids)
        role = f'auxiliary_{len(fields)}' if column.role == 'auxiliary' else column.role
        if len(ids) != len(column.word_ids) or not ids <= allowed or ids & claimed or role in fields:
            raise ValueError('invalid_column_ownership')
        if ids not in groups and (not hint.regrouped or region.get('grid')):
            raise ValueError('incomplete_or_combined_heading')
        selected = [by_id[i] for i in column.word_ids]
        label = ' '.join(w['text'] for w in sorted(selected, key=lambda w: (w['top'], w['x0'])))
        known = heading(label)
        from accounting.statement_layout import auxiliary_heading
        if column.role == 'auxiliary' and not auxiliary_heading(label):
            raise ValueError('invalid_auxiliary_heading')
        if known and known != column.role and not (column.role == 'reference' and known in ('transaction_id', 'cheque_number')):
            raise ValueError('contradicts_printed_heading')
        if max(w['x1'] for w in selected) - min(w['x0'] for w in selected) > page.width * .38:
            raise ValueError('column_span_too_wide')
        fields[role] = (min(w['x0'] for w in selected) + max(w['x1'] for w in selected)) / 2
        claimed |= ids
    if hint.regrouped:
        spans = sorted((min(by_id[i]['x0'] for i in c.word_ids), max(by_id[i]['x1'] for i in c.word_ids))
                       for c in hint.columns)
        if any(left[1] > right[0] + 2 for left, right in zip(spans, spans[1:])):
            raise ValueError('overlapping_heading_groups')
    # Do not let a model erase an unfamiliar column or turn a heading into narration.
    if allowed != claimed:
        raise ValueError('unassigned_heading_words')
    resolved = _resolve_columns(fields)
    if not resolved or resolved[1] != hint.convention:
        raise ValueError('invalid_amount_convention')
    if not set(hint.evidence_word_ids) <= allowed | set(region['example_ids']):
        raise ValueError('invalid_convention_evidence')
    if hint.convention == 'signed' and not any(re.search(r'^[+\-−]|(?:CR|DR)\.?$', by_id[i]['text'], re.I)
                                              for i in hint.evidence_word_ids):
        raise ValueError('missing_sign_evidence')
    fields, mode = resolved
    columns = _header_columns(fields, [], page.width)
    if not columns:
        raise ValueError('ambiguous_column_geometry')
    top = max(by_id[i]['bottom'] for i in allowed)
    grid = region.get('grid')
    if grid:
        columns = {name: next((tuple(bounds) for bounds in grid['bounds'] if bounds[0] < center < bounds[1]), None)
                   for name, center in fields.items()}
        if any(value is None for value in columns.values()) or len(set(columns.values())) != len(columns):
            raise ValueError('ambiguous_column_geometry')
    else:
        observed = _body_centers(lines(words), top, columns)
        columns = _header_columns({**fields, **observed}, [], page.width)
        if not columns:
            raise ValueError('ambiguous_body_geometry')
        # A left-aligned text column begins at its printed start, not halfway
        # between the medians of a short date and a long wrapped description.
        for column in hint.columns:
            if column.role != 'description':
                continue
            start = min(by_id[i]['x0'] for i in column.word_ids)
            samples = [min((w['x0'] for w in row if columns['description'][0] < (w['x0'] + w['x1']) / 2 < columns['description'][1]), default=-100)
                       for row in lines(words) if min(w['top'] for w in row) > top and financial_line(row)]
            if sum(abs(x - start) < 3 for x in samples) >= 2:
                old_left = columns['description'][0]
                columns = {name: (start - 1 if name == 'description' else left,
                                  start - 1 if right == old_left else right)
                           for name, (left, right) in columns.items()}
    if not columns:
        raise ValueError('ambiguous_body_geometry')
    # Require physical separation, rather than choosing a side for straddling cells.
    for row in lines(words):
        if min(w['top'] for w in row) <= top or not financial_line(row):
            continue
        for w in row:
            if sum(left < (w['x0'] + w['x1']) / 2 < right for left, right in columns.values()) != 1:
                raise ValueError('unowned_body_word')
    from accounting.imports import key
    serial_columns = [bounds for name, bounds in columns.items() if name.startswith('auxiliary_')
                      and any(key(' '.join(by_id[i]['text'] for i in c.word_ids)) == 'no'
                              and bounds[0] < by_id[c.word_ids[0]]['x0'] < bounds[1] for c in hint.columns)]
    auxiliary = [columns.pop(name) for name in list(columns) if name.startswith('auxiliary_')]
    order = tuple(sorted(columns, key=lambda name: columns[name][0]))
    return {'columns': columns, 'mode': mode, 'top': top,
            'header_top': min(by_id[i]['top'] for i in allowed),
            'bottom': grid['row_bounds'][-1][3] if grid and grid['row_bounds'] else page.height,
            'x0': grid['bounds'][0][0] if grid else 0,
            'x1': grid['bounds'][-1][1] if grid else page.width, 'width': page.width,
            'borderless': not bool(grid), 'row_bounds': grid['row_bounds'] if grid else [],
            'auxiliary': auxiliary, 'serial_columns': serial_columns, 'fresh_header': True,
            **({'inline_order': order} if order == ('date', 'description', 'amount', 'balance') else {})}


def validated_hints(evidence, responses):
    from accounting.local_statement import _PyMuPDFPage
    from types import SimpleNamespace

    layouts, summaries, metadata, disclosures = {}, [], [], []
    by_region = {r['region_id']: r for r in evidence['headers']}
    words = {w['id']: w for p in evidence['pages'] for w in p['words']}
    summary_ids = {i for r in evidence['summaries'] for i in r['word_ids']}
    pairs = summary_cells(evidence, evidence['summaries'])
    extra_pairs = document_cells(evidence)
    extra_ids = {i for pair in extra_pairs for i in pair['label_ids'] + pair['value_ids']}
    claimed_values = set()
    for response in responses:
        hint = HintResponse.model_validate(response)
        if hint.unresolved:
            raise ValueError('model_uncertain')
        for ids in hint.disclosures:
            if not any(pair.get('kind') in ('pagination', 'disclosure', 'title')
                       and ids == (pair['value_ids'] if pair.get('kind') == 'title' else pair['label_ids']) for pair in extra_pairs):
                raise ValueError('invalid_disclosure_evidence')
            pair = next(pair for pair in extra_pairs if ids == (pair['value_ids'] if pair.get('kind') == 'title' else pair['label_ids']))
            if pair.get('kind') == 'pagination':
                numbers = [int(n) for n in re.findall(r'\d+', pair['label'])]
                if numbers[0] != words[ids[0]]['_page'] or (len(numbers) == 2 and numbers[1] != len(evidence['pages'])):
                    raise ValueError('printed_page_count_mismatch')
            disclosures.append({'label_ids': ids, 'value_ids': [], 'page': words[ids[0]]['_page']})
        for mapping in hint.layouts:
            region = by_region.get(mapping.region_id)
            if not region:
                raise ValueError('unknown_header_region')
            page = evidence['pages'][region['page'] - 1]
            hint_layout(_PyMuPDFPage(SimpleNamespace(rect=SimpleNamespace(width=page['width'], height=page['height']))),
                        page['words'], region, mapping)
            signature = region['signature']
            roles = {i: column.role for column in mapping.columns for i in column.word_ids}
            specification = {'roles': [roles[cell['word_ids'][0]]
                                       for cell in region_cells(page['words'], region)],
                             'convention': mapping.convention}
            if mapping.regrouped:
                order = {word_id: i for i, word_id in enumerate(region['header_ids'])}
                specification = {'roles': [column.role for column in mapping.columns],
                                 'groups': [[order[i] for i in column.word_ids] for column in mapping.columns],
                                 'convention': mapping.convention}
            if signature in layouts and layouts[signature] != specification:
                raise ValueError('conflicting_hints')
            layouts[signature] = specification
        for item in hint.summaries:
            ids = item.label_ids + item.value_ids
            if not set(ids) <= summary_ids | extra_ids or len(set(ids)) != len(ids):
                raise ValueError('invalid_summary_evidence')
            if not any(item.label_ids == pair['label_ids'] and item.value_ids == pair['value_ids'] for pair in pairs + extra_pairs):
                raise ValueError('incomplete_or_combined_summary')
            selected = [words[i] for i in ids]
            if len({w['_page'] for w in selected}) != 1 or max(w['bottom'] for w in selected) - min(w['top'] for w in selected) > 55:
                raise ValueError('disconnected_summary_evidence')
            if any(parse_date(w['text']) for w in selected):
                raise ValueError('transaction_is_not_summary')
            label = ' '.join(words[i]['text'] for i in item.label_ids)
            structural = any(item.label_ids == pair['label_ids'] and item.value_ids == pair['value_ids'] for pair in extra_pairs)
            if not structural and not re.search(r'opening|closing|ending|total|aggregate|turnover|brought|carried', label, re.I):
                raise ValueError('not_printed_summary_label')
            if item.scope == 'document' and re.search(r'page|cumulative|brought|carried|\bb/?f\b|\bc/?f\b', label, re.I):
                raise ValueError('wrong_summary_scope')
            is_count = bool(re.search(r'count|number|\bnos?\b', label, re.I))
            if is_count and not item.field.endswith('_count') or (not structural and is_count != item.field.endswith('_count')):
                raise ValueError('summary_unit_conflict')
            raw = ' '.join(words[i]['text'] for i in item.value_ids)
            value_words = [words[i] for i in item.value_ids]
            # A separated sign/currency/direction marker is part of the printed value.
            for word in evidence['pages'][selected[0]['_page'] - 1]['words']:
                if word['id'] in item.value_ids or not re.fullmatch(r'[+\-−]|DR|CR|INR|Rs\.?|₹', word['text'], re.I):
                    continue
                if any(abs(word['top'] - v['top']) < 2 and min(abs(word['x1'] - v['x0']), abs(v['x1'] - word['x0'])) < 6
                       for v in value_words):
                    raise ValueError('incomplete_summary_value')
            value = parse_money(raw)
            if value is None or (item.field.endswith('_count') and (value < 0 or value != value.to_integral_value())):
                raise ValueError('invalid_summary_value')
            from accounting.statement_metadata import LABELS, _tokens
            normalized = ' '.join(_tokens(label))
            known = next((field for field, labels in LABELS.items() if normalized in labels), None)
            if known and known != item.field:
                raise ValueError('contradicts_summary_label')
            if claimed_values & set(item.value_ids):
                # Repeated overlapping source regions are input context, not independent summaries.
                if any(s['value_ids'] == item.value_ids and s['field'] == item.field and s['scope'] == item.scope for s in summaries):
                    continue
                raise ValueError('overlapping_summary_values')
            claimed_values.update(item.value_ids)
            summaries.append({**item.model_dump(), 'value': str(value), 'page': selected[0]['_page']})
        for item in hint.metadata:
            title = next((pair for pair in extra_pairs if pair.get('kind') == 'title' and not item.label_ids
                          and item.field == 'bank_name' and item.value_ids
                          and any(item.value_ids == pair['value_ids'][start:start + len(item.value_ids)]
                                  for start in range(len(pair['value_ids'])))), None)
            if not title and not any(item.label_ids == pair['label_ids'] and item.value_ids == pair['value_ids'] for pair in extra_pairs):
                raise ValueError('invalid_metadata_evidence')
            from accounting.statement_metadata import LABELS, _tokens, _value
            label = ' '.join(_tokens(' '.join(words[i]['text'] for i in item.label_ids)))
            known = next((field for field, labels in LABELS.items() if label in labels), None)
            if known and known != item.field and not (known == 'boundary' and item.field == 'currency' and label == 'currency'):
                raise ValueError('contradicts_metadata_label')
            value_words = [words[i] for i in item.value_ids]
            raw = ' '.join(w['text'] for w in value_words)
            if currency_word(raw) and item.field != 'currency':
                raise ValueError('contradicts_currency_value')
            if item.field == 'currency':
                if raw.upper() not in ('INR', 'RS', 'RS.', '₹'):
                    raise ValueError('unsupported_currency')
                value = 'INR'
            else:
                if item.field == 'account_number' and not re.fullmatch(r'[A-Za-z\d*•\s-]+', raw):
                    raise ValueError('invalid_metadata_value')
                value = _value(value_words, item.field)
                if item.field in ('period', 'statement_start_date', 'statement_end_date'):
                    if not value or len(value) != (2 if item.field == 'period' else 1):
                        raise ValueError('invalid_metadata_value')
                if value in (None, '', []):
                    raise ValueError('invalid_metadata_value')
            if claimed_values & set(item.value_ids):
                raise ValueError('overlapping_metadata_values')
            claimed_values.update(item.value_ids)
            metadata.append({**item.model_dump(), 'value': value, 'page': value_words[0]['_page']})
    required_values = {i for i in summary_ids if parse_money(words[i]['text']) is not None}
    if not required_values <= claimed_values:
        raise ValueError('uninterpreted_summary_value')
    return {'source_sha256': evidence['source_sha256'], 'layouts': layouts, 'summaries': summaries,
            **({'metadata': metadata} if metadata else {}), **({'disclosures': disclosures} if disclosures else {})}


def merge_metadata(meta, hints):
    from accounting.statement_metadata import record_metadata
    for item in hints.get('metadata', []):
        field, value = item['field'], item['value']
        if field == 'period':
            record_metadata(meta, 'statement_start_date', value[0])
            record_metadata(meta, 'statement_end_date', value[1])
        else:
            record_metadata(meta, field, value[0] if field in ('statement_start_date', 'statement_end_date') else value)


def document_word_ids(hints, page):
    return {i for item in [*hints.get('metadata', []), *hints['summaries'], *hints.get('disclosures', [])]
            if item['page'] == page and item.get('scope') != 'carry_forward'
            for i in item['label_ids'] + item['value_ids']}


def page_layouts(page, words, number, hints):
    layouts = []
    for region in regions(words, page.width, number, physical_tables(page.native_page)):
        spec = hints['layouts'].get(region['signature'])
        if spec is None:
            raise ValueError('uninterpreted_page_layout')
        cells = ([{'word_ids': [region['header_ids'][i] for i in group]} for group in spec['groups']]
                 if 'groups' in spec else region_cells(words, region))
        columns = [ColumnHint(role=role, word_ids=cell['word_ids'])
                   for cell, role in zip(cells, spec['roles'], strict=True)]
        mapping = LayoutHint(region_id=region['region_id'], columns=columns,
                             convention=spec['convention'], evidence_word_ids=region['example_ids'][:0],
                             regrouped='groups' in spec)
        if mapping.convention == 'signed':
            mapping.evidence_word_ids = [w['id'] for w in words if w['id'] in region['example_ids']
                                        and re.search(r'^[+\-−]|(?:CR|DR)\.?$', w['text'], re.I)][:12]
        layouts.append(hint_layout(page, words, region, mapping))
    return layouts


def merge_summaries(meta, rows, hints):
    from decimal import Decimal
    from accounting.local_statement import _summary_values
    summary = meta['summary']
    for item in hints['summaries']:
        if item['scope'] == 'carry_forward':
            continue  # The normal assembler validates carry-forward rows.
        field, value = item['field'], Decimal(item['value'])
        if item['scope'] == 'page':
            expected = _summary_values([r for r in rows if r['page_number'] == item['page']], source_columns=True)
            if field not in expected or expected[field] != value:
                raise ValueError('page_summary_mismatch')
        elif summary.get(field) is not None and summary[field] != value:
            raise ValueError('conflicting_printed_summary')
        else:
            summary[field] = int(value) if field.endswith('_count') else value


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('path')
    args = parser.parse_args()
    print(json.dumps(read_evidence(args.path)))


if __name__ == '__main__':
    main()
