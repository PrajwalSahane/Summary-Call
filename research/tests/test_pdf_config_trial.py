"""Constrained recipes must remain source-bound; a passing spot audit is not full gold."""
import json

import fitz
import pytest

from experiments.pdf_agent_lab.config_tools import configuration
from experiments.pdf_agent_lab.pdf_tools import PDFTools


def test_configuration_rejects_wrong_heading_and_reuses_without_model(tmp_path):
    path = tmp_path / 'statement.pdf'
    with fitz.open() as doc:
        for _ in range(2):
            page = doc.new_page(width=600, height=500)
            for x, text in [(30, 'Date'), (150, 'Description'), (320, 'Debit'), (390, 'Credit'), (490, 'Balance')]:
                page.insert_text((x, 90), text)
            for x, text in [(30, '02/04/2026'), (150, 'Supplier invoice'), (320, '10.00'), (490, '990.00')]:
                page.insert_text((x, 130), text)
            page.insert_text((30, 35), 'Example Bank')
            page.insert_text((30, 55), 'Account Number: 00112233')
        doc.save(path)
    pdf = PDFTools(path)
    try:
        prepared = configuration(pdf)
        assert prepared['pages_scanned'] == 2
        response = {'layouts': {'l0': {'columns': {'c0': 'date', 'c1': 'description', 'c2': 'debit', 'c3': 'credit', 'c4': 'balance'},
                    'groups': None, 'convention': 'split', 'date_order': 'day_first', 'number_format': 'decimal_dot'}}, 'documents': {}}
        result = configuration(pdf, response=response)
        assert len(result['candidate']['transactions']) == 2
        reused = configuration(pdf, recipe=result['recipe'])
        assert reused['candidate']['transactions'] == result['candidate']['transactions']
        assert '990.00' not in json.dumps(result['recipe'])
        response['layouts']['l0']['columns'].update(c2='credit', c3='debit')
        with pytest.raises(ValueError, match='contradicts_printed_heading'):
            configuration(pdf, response=response)
    finally:
        pdf.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('model,provider,price,allowed', [
    ('qwen/qwen3.5-397b-a17b', 'parasail/fp8', '0.0000036', True),
    ('qwen/qwen3.5-397b-a17b', 'parasail/fp8', '0.0000037', False),
    ('qwen/qwen3.5-397b-a17b', 'alibaba', '0.00000235', False),
    ('google/gemma-4-31b-it', 'parasail/fp8', '0.0000036', False),
])
async def test_endpoint_price_ceiling_stays_model_and_provider_scoped(tmp_path, monkeypatch, model, provider, price, allowed):
    from experiments.pdf_agent_lab.gateway import Gateway
    from experiments.pdf_agent_lab.budget import Budget
    import httpx
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def get(self, url):
            return httpx.Response(200, request=httpx.Request('GET', url), json={'data': {
                'architecture': {'input_modalities': ['text', 'image']},
                'endpoints': [{'tag': provider, 'status': 0, 'supported_parameters': ['response_format', 'max_tokens'],
                               'pricing': {'prompt': '0.0000005', 'completion': price}}]}})
    monkeypatch.setattr(httpx, 'AsyncClient', Client)
    gateway = Gateway(Budget(tmp_path / 'budget.sqlite'), tmp_path, model=model, provider=provider, key='synthetic-test-key')
    if allowed:
        await gateway.capabilities()
    else:
        with pytest.raises(ValueError, match='missing_or_excessive_price'):
            await gateway.capabilities()
    assert gateway.budget.records() == []


def test_claude_reservation_bounds_payload_and_rejects_paid_features(tmp_path):
    import base64
    from experiments.pdf_agent_lab.gateway import Gateway
    from experiments.pdf_agent_lab.budget import Budget
    gateway = Gateway(Budget(tmp_path / 'budget.sqlite'), tmp_path,
                      model='anthropic/claude-sonnet-4.6', provider='anthropic', key='synthetic-test-key')
    gateway.endpoint = {'context_length': 1000000}
    body = {'messages': [{'role': 'user', 'content': 'Inspect this statement.'}]}
    text_bound = gateway.input_reservation_tokens(body)
    assert 4096 < text_bound < 10000
    with fitz.open() as doc:
        page = doc.new_page(width=180, height=70)
        page.insert_text((10, 30), '4729')
        image = base64.b64encode(page.get_pixmap().tobytes('png')).decode()
    body['messages'][0]['content'] = [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + image}}]
    assert gateway.input_reservation_tokens(body) > text_bound + 1568
    with pytest.raises(ValueError, match='unsupported_claude_request_feature'):
        gateway.input_reservation_tokens({**body, 'tools': [{'type': 'web_search'}]})
    body['messages'][0]['content'][0]['image_url']['url'] = 'https://example.com/unknown-sized.png'
    with pytest.raises(ValueError, match='unsupported_claude_image'):
        gateway.input_reservation_tokens(body)
    assert gateway.budget.records() == []
