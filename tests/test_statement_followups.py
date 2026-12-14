"""Synthetic coverage for OCR routing, printed totals and the balance-chain status."""
from decimal import Decimal
from unittest.mock import Mock

import fitz

from AI.statement_math_validator import validate_and_autocorrect
from accounting.extraction_review import refresh
from accounting.local_statement import _summary_line, _supply_safe_closing, extract_local_statement
from main import api_documentation


def test_production_hides_interactive_api_docs():
    assert api_documentation(True) == {'docs_url': None, 'redoc_url': None, 'openapi_url': None}
    assert api_documentation(False)['docs_url'] == '/docs'


def test_unlabeled_total_line_is_a_debit_and_credit_total():
    words = [
        {'text': 'Total', 'x0': 100, 'x1': 140, 'top': 10, 'bottom': 18},
        {'text': '10.00', 'x0': 180, 'x1': 220, 'top': 10, 'bottom': 18},
        {'text': '0.00', 'x0': 260, 'x1': 300, 'top': 10, 'bottom': 18},
    ]
    columns = {'description': (0, 80), 'debit': (160, 230), 'credit': (240, 320)}
    assert _summary_line(words, columns) == ('total', 'total')


def test_last_printed_balance_supplies_closing_only_when_another_figure_anchors_it():
    rows = [{'amount': Decimal('10'), 'direction': 'Withdrawal', 'balance': Decimal('90')}]
    anchored = {'opening_balance': Decimal('100'), 'total_debits': Decimal('10'), 'total_credits': Decimal('0')}
    _supply_safe_closing(rows, anchored)
    assert anchored['closing_balance'] == Decimal('90')
    bare = {}
    _supply_safe_closing(rows, bare)
    assert 'closing_balance' not in bare


def test_exact_chain_without_printed_totals_needs_a_human_confirmation():
    report = validate_and_autocorrect(
        [{'Date': '01/04/2026', 'Amount': '10.00', 'Type': 'Withdrawal', 'Balance': '90.00'}], {})['report']
    assert report['status'] == 'BALANCES MATCH'
    refresh({'status': 'BALANCES MATCH', 'checks': report['checks'], 'review': {
        'version': 1, 'revision': 1, 'issues': [], 'summary_fields': {}}})
    review = refresh({'status': 'BALANCES MATCH', 'checks': report['checks']})
    assert any(item['reason'] == 'confirm_balance_span' and item['state'] == 'open' for item in review['issues'])
    assert not review['permission_to_post']


def test_sparse_page_is_ocrd_one_page_at_a_time_when_allowed(tmp_path, monkeypatch):
    path = tmp_path / 'vector.pdf'
    with fitz.open() as document:
        page = document.new_page(width=400, height=400)
        page.insert_text((40, 40), 'x')
        document.save(path)
    seen = []

    def fake_ocr(pdf_path, page_index):
        seen.append(page_index)
        return {'words': []}

    monkeypatch.setattr('accounting.local_ocr.ocr_words', fake_ocr)
    result = extract_local_statement(str(path), allow_ocr=True)
    assert seen == [0]
    assert 'ocr_failed' in result['reasons']


def test_ocr_page_budget_stops_later_pages(tmp_path, monkeypatch):
    monkeypatch.setenv('BANK_OCR_MAX_PAGES', '1')
    path = tmp_path / 'two.pdf'
    with fitz.open() as document:
        for _ in range(2):
            page = document.new_page(width=400, height=400)
            page.insert_text((40, 40), 'x')
        document.save(path)
    monkeypatch.setattr('accounting.local_ocr.ocr_words', Mock(return_value={'words': []}))
    result = extract_local_statement(str(path), allow_ocr=True)
    assert 'ocr_page_budget' in result['reasons']
    assert result['ocr_page_count'] == 1
