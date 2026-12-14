"""Prove model settings reach the real library, without bypassing source validation."""
from copy import deepcopy
import json

import fitz
import pytest

from experiments.pdf_agent_lab.library_config import LibraryConfig, default_config, extract_configured
from experiments.pdf_agent_lab.pdf_tools import PDFTools


def test_literal_settings_are_applied_and_no_hidden_reader_fallback(tmp_path):
    path = tmp_path / 'ruled.pdf'
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=400)
        page.insert_text((30, 25), 'Example Bank')
        page.insert_text((30, 45), 'Account Number: 00112233')
        for y in (70, 100, 135, 170):
            page.draw_line((20, y), (580, y))
        for x in (20, 110, 300, 390, 480, 580):
            page.draw_line((x, 70), (x, 170))
        for x, value in zip((25, 115, 305, 395, 485), ('Date', 'Description', 'Debit', 'Credit', 'Balance')):
            page.insert_text((x, 90), value)
        for y, date, amount, balance in [(120, '02/04/2026', '10.00', '990.00'), (155, '03/04/2026', '20.00', '970.00')]:
            for x, value in [(25, date), (115, 'Supplier'), (305, amount), (485, balance)]:
                page.insert_text((x, y), value)
        for y, value in [(210, 'Opening Balance: 1000.00'), (230, 'Closing Balance: 970.00'),
                         (250, 'Total Debit: 30.00'), (270, 'Total Credit: 0.00')]:
            page.insert_text((25, y), value)
        doc.save(path)
    pdf = PDFTools(path)
    try:
        config = default_config()
        result = extract_configured(pdf, config)
        assert result['candidate']['accepted'], result['candidate']['reasons']
        assert len(result['candidate']['transactions']) == 2
        assert result['configuration'] == config
        assert len(result['applied_pages']) == 1
        assert result['implicit_reader_fallback'] is False
        assert all(row['source_rects'] and row['source_order'] for row in result['candidate']['transactions'])
        from unittest.mock import patch
        with patch('experiments.pdf_agent_lab.library_config.table_layouts', return_value=([], [])):
            failure = extract_configured(pdf, config)
        assert not failure['candidate']['accepted']
        assert not failure['candidate']['transactions']
    finally:
        pdf.close()


@pytest.mark.asyncio
async def test_schema_is_transmitted_and_complete_contract_validates_locally(tmp_path, monkeypatch):
    from experiments.pdf_agent_lab.gateway import Gateway, claude_schema
    from experiments.pdf_agent_lab.budget import Budget
    gateway = Gateway(Budget(tmp_path / 'budget.sqlite'), tmp_path, key='test',
                      model='anthropic/claude-sonnet-4.6', provider='anthropic')
    output = default_config()
    captured = []

    async def request(body, **kwargs):
        captured.append(body)
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(output)}}]}

    monkeypatch.setattr(gateway, 'request', request)
    result = await gateway.json([], stage='test', contract=LibraryConfig)
    assert result == output
    schema = captured[0]['response_format']
    assert schema['type'] == 'json_schema'
    assert schema['json_schema']['strict'] is True
    assert schema['json_schema']['schema'] == claude_schema(LibraryConfig.model_json_schema())
    output['table_settings']['snap_tolerance'] = 500
    with pytest.raises(ValueError, match='less than or equal to 10'):
        await gateway.json([], stage='test', contract=LibraryConfig)
    output = deepcopy(default_config())
    output['engine'] = 'pymupdf'
    with pytest.raises(ValueError, match='pdfplumber'):
        await gateway.json([], stage='test', contract=LibraryConfig)
    assert gateway.budget.records() == []


@pytest.mark.asyncio
@pytest.mark.parametrize('model,provider', [('qwen/qwen3.6-35b-a3b', 'darkbloom/fp4'), ('qwen/qwen3.8-flash', 'alibaba')])
async def test_qwen_framing_preserves_json_and_rejects_prose_or_invalid_values(tmp_path, monkeypatch, model, provider):
    from experiments.pdf_agent_lab.gateway import Gateway
    from experiments.pdf_agent_lab.budget import Budget
    gateway = Gateway(Budget(tmp_path / 'budget.sqlite'), tmp_path, key='test',
                      model=model, provider=provider)
    config = default_config()
    content = '```json\n' + json.dumps(config) + '\n```'

    async def request(body, **kwargs):
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}

    monkeypatch.setattr(gateway, 'request', request)
    assert await gateway.json([], stage='test', contract=LibraryConfig) == config
    assert 'removed_single_json_fence' in (tmp_path / 'response-framing.jsonl').read_text()
    content = 'Here is the answer:\n' + content
    with pytest.raises(ValueError):
        await gateway.json([], stage='test', contract=LibraryConfig)
    config['table_settings']['snap_tolerance'] = 500
    content = '```json\n' + json.dumps(config) + '\n```'
    with pytest.raises(ValueError, match='less than or equal to 10'):
        await gateway.json([], stage='test', contract=LibraryConfig)
    content = '```json\n{"engine":"pdfplumber","engine":"pdfplumber"}\n```'
    with pytest.raises(ValueError, match='duplicate_classification_key'):
        await gateway.json([], stage='test', contract=LibraryConfig)
    assert gateway.budget.records() == []
