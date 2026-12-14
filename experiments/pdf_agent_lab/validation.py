"""Source binding and lab scoring; arithmetic is evidence, never a truth oracle."""
from collections import Counter
import re

from AI.statement_math_validator import reconcile_balances, validate_and_autocorrect
from accounting.statement_fields import parse_date, parse_money
from scripts.statement_scoring import FIELDS, METADATA_FIELDS, score

from .common import money

SUMMARY_FIELDS = (*METADATA_FIELDS, 'account_holder', 'branch', 'ifsc', 'currency')
ROW_FIELDS = (*FIELDS,)


def bind_evidence(pdf, entry):
    if not isinstance(entry, dict) or set(entry) - {'ids', 'derived', 'rule'}:
        raise ValueError('invalid_field_evidence')
    ids = entry.get('ids')
    if not isinstance(ids, list) or not ids or len(ids) > 1000 or len(set(ids)) != len(ids):
        raise ValueError('missing_or_duplicate_evidence_ids')
    result = []
    for identifier in ids:
        match = re.fullmatch(r'p(\d+)([wc])(\d+)', str(identifier))
        if not match:
            raise ValueError('canonical_evidence_ids_required')
        page, kind, index = int(match[1]), match[2], int(match[3])
        items = pdf.words(page) if kind == 'w' else pdf.chars(page)
        if index >= len(items):
            raise ValueError('unknown_evidence_id')
        result.append(items[index])
    if entry.get('derived') and not entry.get('rule'):
        raise ValueError('derived_field_requires_rule')
    return result


def normalized_rects(pdf, words):
    rects = []
    for page in sorted({w['page'] for w in words}):
        selected = [w for w in words if w['page'] == page]
        dim = pdf.dimensions(page)
        x0, y0 = min(w['bbox'][0] for w in selected), min(w['bbox'][1] for w in selected)
        x1, y1 = max(w['bbox'][2] for w in selected), max(w['bbox'][3] for w in selected)
        rects.append({'page': page, 'x': x0 / dim['width'], 'y': y0 / dim['height'],
                      'w': (x1 - x0) / dim['width'], 'h': (y1 - y0) / dim['height']})
    return rects


def validate_candidate(pdf, candidate):
    errors, claimed, financial_sources = [], set(), []
    rows = candidate.get('transactions') if isinstance(candidate, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
        return {'valid': False, 'errors': ['invalid_transaction_list'], 'accepted': False}
    verified = []
    for index, row in enumerate(rows):
        try:
            if not isinstance(row, dict) or any(field not in row for field in ROW_FIELDS):
                raise ValueError('missing_row_fields')
            if parse_date(row['date']) is None or row['direction'] not in ('Withdrawal', 'Deposit'):
                raise ValueError('invalid_date_or_direction')
            if money(row['amount']) <= 0 or row['balance'] is not None and not money(row['balance']).is_finite():
                raise ValueError('invalid_money')
            if not isinstance(row['description'], str) or not row['description'].strip():
                raise ValueError('missing_description')
            source = []
            evidence = row.get('evidence', {})
            for field in ROW_FIELDS:
                if row[field] is None:
                    continue
                words = bind_evidence(pdf, evidence.get(field))
                text = ' '.join(w['text'] for w in words)
                compact = ''.join(w['text'] for w in words)
                derived = evidence[field].get('derived', False)
                if field in ('amount', 'balance'):
                    options = [parse_money(text), parse_money(compact)]
                    if money(row[field]) not in [abs(v) if field == 'amount' else v for v in options if v is not None]:
                        raise ValueError(f'{field}_not_supported_by_source')
                    if derived:
                        raise ValueError('derived_money_not_allowed')
                elif field == 'date' and parse_date(row[field]) not in (parse_date(text), parse_date(compact)):
                    raise ValueError('date_not_supported_by_source')
                elif field in ('description', 'reference_number'):
                    norm = lambda value: ' '.join(value.split())
                    if norm(str(row[field])) not in (norm(text), norm(compact)):
                        raise ValueError(f'{field}_not_supported_by_source')
                elif field == 'direction':
                    if not derived:
                        raise ValueError('direction_requires_column_or_marker_rule')
                    if evidence[field]['rule'] not in ('debit_column', 'credit_column', 'dr_marker', 'cr_marker', 'signed_amount'):
                        raise ValueError('invalid_direction_rule')
                    rule = evidence[field]['rule']
                    expected = 'Withdrawal' if rule in ('debit_column', 'dr_marker') else 'Deposit' if rule in ('credit_column', 'cr_marker') else None
                    if expected is not None and row['direction'] != expected:
                        raise ValueError('direction_contradicts_rule')
                    labels = {'debit_column': r'debit|withdraw|paid|payment|dr',
                              'credit_column': r'credit|deposit|received|receipt|cr',
                              'dr_marker': r'\bdr\b', 'cr_marker': r'\bcr\b'}
                    if rule in labels and not re.search(labels[rule], text + ' ' + compact, re.I):
                        raise ValueError('direction_label_not_in_evidence')
                    if rule == 'signed_amount':
                        signed = parse_money(' '.join(w['text'] for w in words))
                        if signed is None or signed == 0 or row['direction'] != ('Withdrawal' if signed < 0 else 'Deposit'):
                            raise ValueError('direction_not_supported_by_sign')
                source.extend(words)
            amount_ids = tuple(sorted(evidence['amount']['ids']))
            financial_sources.append(amount_ids)
            claimed.update(w['id'] for w in source)
            for char in (w for w in source if 'c' in w['id']):
                cx, cy = (char['bbox'][0] + char['bbox'][2]) / 2, (char['bbox'][1] + char['bbox'][3]) / 2
                claimed.update(w['id'] for w in pdf.words(char['page'])
                               if w['bbox'][0] <= cx <= w['bbox'][2] and w['bbox'][1] <= cy <= w['bbox'][3])
            source = list({w['id']: w for w in source}.values())
            raw_evidence = {field: ' '.join(w['text'] for w in bind_evidence(pdf, entry)) for field, entry in evidence.items()}
            verified.append({**row, 'raw_evidence': raw_evidence, 'page_number': min(w['page'] for w in source),
                             'source_rects': normalized_rects(pdf, source), 'source_order': index + 1})
        except (ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
            errors.append({'row': index, 'reason': str(exc)[:160]})
    duplicates = [list(ids) for ids, count in Counter(financial_sources).items() if count > 1]
    if duplicates:
        errors.append({'reason': 'source_amount_used_twice', 'ids': duplicates[:10]})
    exclusions = candidate.get('excluded', [])
    for exclusion in exclusions:
        try:
            if exclusion.get('reason') not in ('opening_balance', 'carry_forward', 'summary', 'failed_activity', 'non_transaction'):
                raise ValueError('invalid_exclusion_reason')
            words = bind_evidence(pdf, {'ids': exclusion['ids']})
            claimed.update(w['id'] for w in words)
        except (ValueError, KeyError, TypeError) as exc:
            errors.append({'reason': str(exc)[:160]})
    uncovered = []
    for page in range(1, len(pdf.doc) + 1):
        words = pdf.words(page)
        for word in words:
            if parse_date(word['text']) is not None:
                nearby = [w for w in words if abs(w['bbox'][1] - word['bbox'][1]) < 6]
                if any(re.search(r'\d[,.]\d{2}\b', w['text']) for w in nearby) and not any(w['id'] in claimed for w in nearby):
                    uncovered.append({'page': page, 'ids': [w['id'] for w in nearby]})
    if uncovered:
        errors.append({'reason': 'uncovered_possible_transactions', 'regions': uncovered[:20]})
    declared = candidate.get('processed_pages')
    if declared != list(range(1, len(pdf.doc) + 1)):
        errors.append({'reason': 'incomplete_page_coverage'})
    math_check = reconcile_balances(verified, candidate.get('summary', {}))
    financial_report = validate_and_autocorrect(verified, candidate.get('summary', {}))['report']
    consistent = financial_report['status'] != 'FAILED'
    return {'valid': not errors, 'accepted': not errors and consistent,
            'review_required': not errors and not consistent, 'errors': errors,
            'transactions': verified, 'financial_consistent': consistent,
            'reconciliation': math_check, 'financial_report': financial_report, 'coverage_is_heuristic': True,
            'exact_accuracy_requires_independent_gold': True}


def bind_summary(pdf, raw):
    if not isinstance(raw, dict) or set(raw) != {'fields'} or not isinstance(raw['fields'], dict):
        raise ValueError('invalid_summary_response')
    meta, summary, evidence, errors = {}, {}, {}, []
    for field in SUMMARY_FIELDS:
        entry = raw['fields'].get(field)
        if entry is None:
            continue
        try:
            if not isinstance(entry, dict) or set(entry) != {'value', 'ids'}:
                raise ValueError('invalid_summary_field')
            words = bind_evidence(pdf, {'ids': entry['ids']})
            text = ' '.join(w['text'] for w in words)
            compact = ''.join(w['text'] for w in words)
            value = entry['value']
            if field in ('opening_balance', 'closing_balance', 'total_debits', 'total_credits'):
                if money(value) not in (parse_money(text), parse_money(compact)):
                    raise ValueError('unsupported_summary_amount')
                value = str(money(value))
            elif field.endswith('_count'):
                if type(value) is not int or value < 0 or compact.replace(',', '') != str(value):
                    raise ValueError('unsupported_summary_count')
            elif field.endswith('_date'):
                if parse_date(text) is None or parse_date(text) != parse_date(value):
                    raise ValueError('unsupported_summary_date')
            elif str(value).strip() not in (text.strip(), compact.strip()):
                raise ValueError('unsupported_summary_text')
            destination = summary if field in METADATA_FIELDS[2:] else meta
            destination[field] = value
            evidence[field] = {'ids': entry['ids'], 'raw_text': text, 'rects': normalized_rects(pdf, words)}
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            errors.append({'field': field, 'reason': str(exc)})
    return {'meta': meta, 'summary': summary, 'summary_evidence': evidence, 'summary_errors': errors}


def score_result(candidate, gold, audit):
    if not gold:
        return {'status': 'unscored', 'exact': None, 'incorrect_accepted': None}
    expected_meta = {**gold.get('meta', {}), **gold.get('summary', {})}
    actual_meta = {**candidate.get('meta', {}), **candidate.get('summary', {})}
    # An audited absent optional field permits null or omission, never an invented value.
    scoring_meta = {**{k: None for k, v in expected_meta.items() if v is None}, **actual_meta}
    measured = score({**candidate, 'meta': scoring_meta}, gold)
    row_mismatch = bool(measured['missing_rows'] or measured['extra_rows'] or
                        any(measured['field_mismatches'].values()) or not measured['row_order_exact'])
    source_audited = bool(audit.get('reviewer') and audit.get('verified_at')
                          and audit.get('rendered_pages_verified') is True)
    complete = (measured['scorable'] and not any(measured['unverified_fields'].values())
                and not measured['unverified_metadata'] and source_audited
                and not audit.get('ambiguous_fields'))
    geometry = []
    actual = candidate.get('transactions', [])
    reference_rows = gold.get('transactions', gold.get('rows', []))
    for index, expected in enumerate(reference_rows):
        observed = actual[index] if index < len(actual) else {}
        if 'page_number' in expected:
            geometry.append(observed.get('page_number') == expected['page_number'])
        if 'source_rects' in expected:
            left, right = observed.get('source_rects', []), expected['source_rects']
            try:
                geometry.append(len(left) == len(right) and all(
                    a['page'] == b['page'] and all(abs(money(a[k]) - money(b[k])) <= money('0.000001')
                                                 for k in ('x', 'y', 'w', 'h'))
                    for a, b in zip(left, right)))
            except (ValueError, KeyError, TypeError, ArithmeticError):
                geometry.append(False)
    geometry_verified = (audit.get('geometry_verified') is True and bool(reference_rows)
                         and all('page_number' in r and 'source_rects' in r for r in reference_rows))
    for field in set(SUMMARY_FIELDS) - set(METADATA_FIELDS):
        if field not in expected_meta:
            measured['unverified_metadata'].append(field)
        elif actual_meta.get(field) != expected_meta[field]:
            measured['metadata_mismatches'][field] = 1
    complete = complete and not measured['unverified_metadata']
    mismatch = row_mismatch or bool(measured['metadata_mismatches']) or any(v is False for v in geometry)
    return {'status': 'scored' if complete and geometry_verified else 'partially_scored',
            'transaction_exact': not row_mismatch if measured['scorable'] else None,
            'summary_exact': not measured['metadata_mismatches'] if not measured['unverified_metadata'] else None,
            'exact': bool(complete and geometry_verified and not mismatch),
            'incorrect_accepted': bool(candidate.get('accepted') and mismatch),
            'printed_inconsistencies': measured.pop('label_defects'), 'detail': measured}


def end_to_end_result(row, candidate, charges):
    """Fail closed: acceptance alone cannot count as a completed, verified run."""
    score = row.get('score', {})
    validation = candidate.get('validation', {})
    checks = {
        'extraction_completed': row.get('status') in ('accepted', 'review', 'failed'),
        'accepted_without_review': candidate.get('accepted') is True and not candidate.get('review_required'),
        'diagnostics_complete': not row.get('diagnostic_error'),
        'verified_reference': True if score.get('status') == 'scored' else None,
        'exact_reference_match': score.get('exact') if score.get('status') == 'scored' else None,
    }
    if row.get('arm') in ('C', 'D'):
        checks['source_and_page_validation'] = validation.get('valid') is True and not validation.get('errors')
        financial = validation.get('financial_report', {})
    else:
        from accounting.local_contract import _valid_local_candidate
        from accounting.local_recovery import decode_candidate
        from .common import dumps
        try:
            checks['source_and_page_validation'] = _valid_local_candidate(decode_candidate(dumps(candidate)))
            financial = validate_and_autocorrect(candidate.get('transactions', []), candidate.get('summary', {}),
                printed_summary=candidate.get('summary_evidence', {}).get('printed_summary'),
                source_activities=candidate.get('source_activities', []))['report']
        except (ValueError, TypeError, KeyError, ArithmeticError):
            checks['source_and_page_validation'], financial = False, {}
    checks['financial_validation'] = financial.get('status') in ('PASSED OK', 'RECONCILED')
    summaries = [c for c in charges if c.get('stage', '').endswith(':summary')]
    checks['separate_summary_completed'] = (all(c.get('state') == 'complete' and c.get('actual') is not None
                                               for c in summaries) if len(summaries) == 1 else None)
    checks['summary_fields_complete'] = all(candidate.get('summary', {}).get(field) is not None
        for field in ('opening_balance', 'closing_balance', 'total_debits', 'total_credits'))
    checks['summary_validation'] = bool(candidate.get('meta', {}).get('account_number')) and not any((
        candidate.get('summary_errors'), candidate.get('summary_incomplete'),
        candidate.get('summary_evidence_truncated'), candidate.get('recipe_extraction', {}).get('blockers')))
    checks['model_usage_known'] = all(c.get('state') == 'complete' and c.get('actual') is not None for c in charges)
    if row.get('status', '').startswith(('not_run', 'unsupported')):
        status = 'not_run'
    else:
        status = 'failed' if False in checks.values() else 'passed' if all(v is True for v in checks.values()) else 'unverified'
    return {'status': status, 'checks': checks,
            'failed_checks': [name for name, value in checks.items() if value is False],
            'unverified_checks': [name for name, value in checks.items() if value is None]}
