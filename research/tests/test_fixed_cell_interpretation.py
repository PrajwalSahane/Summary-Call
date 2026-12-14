"""The model classifies fixed cells; source values and ownership remain immutable."""
import json

import httpx
import pytest

from accounting import local_slm
from accounting.statement_metadata import extract_metadata


def payload():
    return {'task': 'layout', 'cells': [{'id': f'c{i}', 'heading': text, 'examples': []} for i, text in enumerate(
        ('Date', 'Description', 'Debit', 'Credit', 'Balance'))],
        'bindings': {'region_id': 'p1h0', 'cells': [{'word_ids': [f'p1w{i}']} for i in range(5)], 'sign_ids': []}}


@pytest.mark.parametrize('change', ('extra', 'missing', 'unknown', 'duplicate_role', 'generated_amount'))
def test_invalid_classification_cannot_reassign_or_drop_source_cells(change):
    roles = {'c0': 'date', 'c1': 'description', 'c2': 'debit', 'c3': 'credit', 'c4': 'balance'}
    if change == 'extra':
        roles['c5'] = 'reference'
    elif change == 'missing':
        del roles['c4']
    elif change == 'unknown':
        roles['c4'] = 'unknown'
    elif change == 'duplicate_role':
        roles['c3'] = 'debit'
    else:
        roles['c2'] = 100
    with pytest.raises(ValueError):
        value = local_slm.classification_model(payload()).model_validate(roles).model_dump()
        local_slm.bind_classification(payload(), value)


def test_summaries_can_only_classify_existing_label_value_pairs():
    request = {'task': 'summary', 'cells': [{'id': 's0', 'label': 'Total paid out', 'printed_value': '-100.00'}],
               'bindings': {'cells': [{'label_ids': ['p1w1', 'p1w2', 'p1w3'], 'value_ids': ['p1w4']}]}}
    result = local_slm.bind_classification(request, {'s0': {'field': 'total_debits', 'scope': 'document'}})
    assert result['summaries'] == [{'field': 'total_debits', 'scope': 'document',
                                  'label_ids': ['p1w1', 'p1w2', 'p1w3'], 'value_ids': ['p1w4']}]
    with pytest.raises(ValueError):
        local_slm.classification_model(request).model_validate({'s0': {'field': 'total_debits', 'scope': 'document', 'value': 0}})


@pytest.mark.asyncio
async def test_duplicate_json_keys_rejected_before_binding():
    def handler(request):
        if request.url.path == '/apply-template':
            return httpx.Response(200, json={'prompt': 'formatted'})
        if request.url.path == '/tokenize':
            return httpx.Response(200, json={'tokens': [1]})
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {
            'content': '{"c0":"date","c0":"balance","c1":"description","c2":"debit","c3":"credit","c4":"balance"}'}}]})
    async with httpx.AsyncClient(base_url='http://127.0.0.1:18081', transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match='duplicate_classification_key'):
            await local_slm.interpret(client, payload(), [])


def test_metadata_excludes_table_heading_but_preserves_bank_conflict():
    def page(bank):
        return {'height': 800, 'width': 600, 'header_regions': [(80, 110)], 'words': [
            {'text': bank, 'x0': 10, 'x1': 150, 'top': 20, 'bottom': 30},
            {'text': 'Bank trace', 'x0': 100, 'x1': 160, 'top': 90, 'bottom': 100}]}
    result = extract_metadata([page('Example Bank')])
    assert result['bank_name'] == 'Example Bank'
    assert not result.get('conflicts')
    result = extract_metadata([page('Example Bank'), page('Other Bank')])
    assert {'field': 'bank_name'} in result['conflicts']


def test_prompt_examples_and_output_schema_are_fixed_cell_classification():
    schema = local_slm.classification_model(payload()).model_json_schema()
    assert schema['additionalProperties'] is False
    assert schema['required'] == ['c0', 'c1', 'c2', 'c3', 'c4']
    assert 'word_ids' not in json.dumps(schema)


@pytest.mark.parametrize('extra', ('amount', 'direction'))
def test_competing_monetary_conventions_cannot_hide_a_financial_column(extra):
    from accounting.statement_layout import _resolve_columns
    assert _resolve_columns({'date': 0, 'description': 1, 'debit': 2, 'credit': 3, extra: 4}) is None


def test_rejected_guidance_preserves_physical_cell_boxes_and_proposed_roles():
    from types import SimpleNamespace
    source_page = {'page': 1, 'words': [
        {'id': 'p1w0', 'text': 'Date', 'x0': 10, 'x1': 40, 'top': 20, 'bottom': 30},
        {'id': 'p1w1', 'text': 'Balance', 'x0': 100, 'x1': 150, 'top': 20, 'bottom': 30}]}
    evidence = {'headers': [{'page': 1, 'region_id': 'p1h0', 'signature': 'layout',
                             'header_ids': ['p1w0', 'p1w1']}]}
    history = [{'input': {'bindings': {'region_id': 'p1h0'}},
                'classification': {'c0': 'balance', 'c1': 'date'}}]
    events = local_slm.guidance_events(evidence, source_page, SimpleNamespace(width=200, height=300), None, history)
    assert events[0]['kind'] == 'unresolved'
    assert not events[0]['interpretation_validated']
    assert events[0]['columns']['c0: balance']['x'] == .05
    assert events[0]['word_ids'] == ['p1w0', 'p1w1']
