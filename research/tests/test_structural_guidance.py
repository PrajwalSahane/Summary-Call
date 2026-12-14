"""One source-bound interpretation must preserve unfamiliar layouts and metadata."""
import json

import pytest

from accounting.local_statement import extract_local_statement
from accounting.statement_guidance import compact_packet, bind_compact, parse_classification
from accounting.statement_hints import read_evidence
from scripts.generate_interpretation_holdouts import generate, _columns
from scripts.statement_scoring import score


@pytest.fixture(scope='module')
def corpus(tmp_path_factory):
    directory = tmp_path_factory.mktemp('structure-holdouts') / 'cases'
    return directory, generate(directory)['records']


def classification(packet, family):
    headings = {' '.join(label.split()): key for key, label, _ in _columns(family)}
    fields = {'Account identifier': 'account_number', 'Denomination': 'currency', 'Cycle': 'period',
              'Opening position': 'opening_balance', 'Closing position': 'closing_balance',
              'Summary counts: entries': 'transaction_count', 'debit lines': 'debit_count',
              'credit lines': 'credit_count', 'Entries': 'transaction_count',
              'Monetary debits': 'total_debits', 'monetary credits': 'total_credits'}
    result = {'layouts': {}, 'documents': {}}
    for key, payload in packet['layouts'].items():
        roles = {c['id']: headings[c['heading']] for c in payload['cells']}
        roles = {key: 'reference' if value == 'reference_number' else value for key, value in roles.items()}
        for cell in payload['cells']:
            if cell['heading'] in ('Value Date', 'Posting Date'):
                roles[cell['id']] = 'value_date' if cell['heading'] == 'Value Date' else 'posting_date'
        result['layouts'][key] = {'columns': roles, 'groups': None, 'date_order': 'day_first',
            'number_format': 'decimal_dot', 'convention': 'split' if 'debit' in roles.values()
                else 'amount_direction' if 'direction' in roles.values() else 'signed'}
    for key, pairs in packet['documents'].items():
        pair = pairs[0]
        if pair.get('kind') == 'title':
            result['documents'][key] = {'title_roles': {f'v{i}': 'bank_name' if i < 2 else 'disclosure'
                                                      for i in range(len(pair['value_ids']))}}
        elif pair.get('kind') == 'disclosure':
            result['documents'][key] = {'field': 'disclosure', 'scope': 'page'}
        else:
            result['documents'][key] = {'field': fields[pair['label'].strip(' |')], 'scope': 'document'}
    return result


@pytest.mark.parametrize('index', [i for i in range(50) if i % 10 < 6])
def test_unfamiliar_digital_layouts_reassemble_exactly_from_source(corpus, index):
    directory, records = corpus
    item = records[index]
    path = directory / item['path']
    evidence = read_evidence(path)
    packet, contract = compact_packet(evidence)
    hints = bind_compact(evidence, packet, parse_classification(json.dumps(classification(packet, item['family'])), contract))
    result = extract_local_statement(path, strategy='pymupdf', hints=hints)
    assert result['accepted'], result['reasons']
    assert not score(result, json.loads((directory / item['gold_path']).read_text()))['known_incorrect']
    assert all(row['source_rects'] for row in result['transactions'])


@pytest.mark.parametrize('index', [i for i in range(50) if i % 10 >= 7])
def test_conflicting_counts_accounts_and_currencies_still_reject(corpus, index):
    directory, records = corpus
    item = records[index]
    path = directory / item['path']
    try:
        evidence = read_evidence(path)
        packet, contract = compact_packet(evidence)
        hints = bind_compact(evidence, packet, parse_classification(json.dumps(classification(packet, item['family'])), contract))
    except ValueError:
        return
    result = extract_local_statement(path, strategy='pymupdf', hints=hints)
    assert not result['accepted']


@pytest.mark.parametrize('defect', ['hide_total', 'invent_title', 'missing_title', 'noncontiguous_title', 'partial_account'])
def test_model_cannot_ignore_money_or_rewrite_metadata(corpus, defect):
    directory, records = corpus
    item = records[20]
    evidence = read_evidence(directory / item['path'])
    packet, contract = compact_packet(evidence)
    response = classification(packet, item['family'])
    if defect == 'hide_total':
        key = next(key for key, value in response['documents'].items() if value.get('field') == 'total_debits')
        response['documents'][key] = {'field': 'disclosure', 'scope': 'page'}
    else:
        field = 'account_number' if defect == 'partial_account' else 'bank_name'
        key = next(key for key, value in response['documents'].items() if value.get('field') == field or field == 'bank_name' and 'title_roles' in value)
        if defect == 'partial_account':
            response['documents'][key]['value_pieces'] = ['v0']
        else:
            roles = response['documents'][key]['title_roles']
            if defect == 'invent_title':
                roles['v999'] = 'bank_name'
            elif defect == 'missing_title':
                roles.pop('v1')
            else:
                roles.update(v1='disclosure', v2='bank_name')
    with pytest.raises(ValueError):
        bind_compact(evidence, packet, parse_classification(json.dumps(response), contract))
