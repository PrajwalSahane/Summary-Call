"""120 labelled source PDFs; model-independent labels are fixed before rendering."""
import argparse
from decimal import Decimal
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.generate_statement_cases import _rows

FAMILIES = ('aliases', 'wrapped', 'reordered', 'posting_value', 'drcr', 'signed',
            'summary_first', 'summary_middle', 'no_balance', 'sparse_balance', 'shifted_pages', 'continuations')
HOLDOUT = ('wrapped', 'reordered', 'summary_middle')
NEGATIVES = ('lost_date', 'broken_total', 'missing_net_zero_pair', 'account_change')


def generate(output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    records = []
    for fi, family in enumerate(FAMILIES):
        for variation in range(10):
            ident = f'slm-{family}-{variation:02d}'
            negative = NEGATIVES[variation - 6] if variation >= 6 else None
            rows = _rows(400 + fi * 10 + variation, 'borderless', count=6)
            opening = Decimal(rows[0]['balance']) - (Decimal(rows[0]['amount']) if rows[0]['direction'] == 'Deposit' else -Decimal(rows[0]['amount']))
            if negative == 'missing_net_zero_pair':
                # The document's printed turnover still includes this omitted pair.
                rows[1].update(amount='33.00', direction='Deposit')
                rows[2].update(amount='33.00', direction='Withdrawal')
                balance = opening
                for row in rows:
                    balance += Decimal(row['amount']) * (1 if row['direction'] == 'Deposit' else -1)
                    row['balance'] = f'{balance:.2f}'
            debit = sum(Decimal(r['amount']) for r in rows if r['direction'] == 'Withdrawal')
            credit = sum(Decimal(r['amount']) for r in rows if r['direction'] == 'Deposit')
            closing = rows[-1]['balance']
            if family == 'continuations':
                for row in rows:
                    row['description'] += '\nInvoice / 2026-09'
            gold_rows = [{k: v for k, v in r.items() if k != 'display_date'} for r in rows]
            if family == 'no_balance':
                for row in gold_rows:
                    row['balance'] = None
            if family == 'sparse_balance':
                for i in (1, 3):
                    gold_rows[i]['balance'] = None
            expected = 'reject' if negative == 'account_change' else 'ai' if negative else 'local'
            gold = {'rows': gold_rows, 'expected_route': expected, 'source_rows': rows,
                    'meta': {'account_number': '123456789012', 'bank_name': 'Synthetic National Bank'},
                    'summary': {'opening_balance': str(opening), 'closing_balance': closing,
                                'total_debits': str(debit), 'total_credits': str(credit)}}
            (output / f'{ident}.gold.json').write_text(json.dumps(gold, indent=2))
            labels = {'date': 'Booked on', 'description': 'Transaction explanation', 'reference_number': 'Bank trace',
                      'debit': 'Funds withdrawn', 'credit': 'Funds received', 'balance': 'Running position',
                      'amount': 'Movement', 'direction': 'Dr/Cr', 'value_date': 'Value Date'}
            fields = ['date', 'description', 'reference_number', 'debit', 'credit', 'balance']
            if family in ('drcr', 'signed'):
                fields[3:5] = ['amount', 'direction'] if family == 'drcr' else ['amount']
            if family == 'posting_value':
                fields.insert(0, 'value_date')
                labels['date'] = 'Posting Date'
            if family == 'reordered':
                fields = ['balance', 'date', 'description', 'reference_number', 'credit', 'debit']
            if family == 'no_balance':
                fields.remove('balance')
            if family == 'wrapped':
                labels = {k: v.replace(' ', '\n', 1) for k, v in labels.items()}
            width = 1100
            spans = {'date': 110, 'value_date': 110, 'description': 250, 'reference_number': 140,
                     'debit': 130, 'credit': 130, 'balance': 140, 'amount': 130, 'direction': 80}
            with fitz.open() as pdf:
                for page_index in range(2):
                    page = pdf.new_page(width=width, height=650)
                    margin = 30 + (45 if family == 'shifted_pages' and page_index else 0)
                    page.insert_text((margin, 25), 'Synthetic National Bank', fontsize=12)
                    account = '998877665544' if negative == 'account_change' and page_index else '123456789012'
                    page.insert_text((margin, 45), f'Account Number: {account} Currency: INR', fontsize=9)
                    page.insert_text((margin, 65), 'Statement period: 01/04/2026 - 30/04/2026', fontsize=9)
                    x = margin
                    positions = {}
                    for field in fields:
                        positions[field] = x
                        for n, text in enumerate(labels[field].split('\n')):
                            page.insert_text((x, 138 + n * 11), text, fontsize=9)
                        x += spans[field]
                    for slot, i in enumerate(range(page_index * 3, page_index * 3 + 3)):
                        if negative == 'missing_net_zero_pair' and i in (1, 2):
                            continue
                        row = rows[i]
                        values = {**row, 'date': '' if negative == 'lost_date' and i == 2 else row['date'],
                                  'value_date': (datetime.strptime(row['date'], '%d/%m/%Y') - timedelta(days=1)).strftime('%d/%m/%Y'),
                                  'debit': row['amount'] if row['direction'] == 'Withdrawal' else '',
                                  'credit': row['amount'] if row['direction'] == 'Deposit' else '',
                                  'amount': (('-' if row['direction'] == 'Withdrawal' else '+') if family == 'signed' else '') + row['amount'],
                                  'direction': 'DR' if row['direction'] == 'Withdrawal' else 'CR',
                                  'balance': '-' if family == 'sparse_balance' and i in (1, 3) else row['balance']}
                        for field in fields:
                            for n, text in enumerate(str(values[field]).split('\n')):
                                if family == 'continuations' and i == 2 and field == 'description' and n:
                                    continue
                                page.insert_text((positions[field], 180 + slot * 45 + n * 12), text, fontsize=9)
                    if family == 'continuations' and page_index == 1:
                        page.insert_text((positions['description'], 160), 'Invoice / 2026-09', fontsize=9)
                    page.insert_text((margin, 370), 'End of statement transactions on this page', fontsize=9)
                    summary_page = 0 if family in ('summary_first', 'summary_middle') else 1
                    if page_index == summary_page:
                        y = 85 if family == 'summary_first' else 415
                        page.insert_text((margin, y), 'Statement Summary', fontsize=9)
                        db = debit + (Decimal('0.01') if negative == 'broken_total' else Decimal(0))
                        page.insert_text((margin, y + 14), f'Opening Balance: {opening:.2f}    Closing Balance: {closing}', fontsize=9)
                        page.insert_text((margin, y + 28), f'Total Debit Amount: {db:.2f}    Total Credit Amount: {credit:.2f}', fontsize=9)
                    page.insert_text((margin, 600), 'Contact customer services for queries about this statement.', fontsize=8)
                    page.insert_text((margin, 625), f'Page {page_index + 1} of 2', fontsize=8)
                path = output / f'{ident}.pdf'
                pdf.save(path, no_new_id=True)
            records.append({'id': ident, 'path': path.name, 'gold_path': f'{ident}.gold.json',
                            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'source': 'synthetic_slm',
                            'family': family, 'statement_group': ident, 'split': 'holdout' if family in HOLDOUT else 'dev',
                            'expected_route': expected, 'negative_reason': negative, 'labelled_before_rendering': True})
    manifest = {'records': records, 'holdout_families': list(HOLDOUT), 'positive': 72, 'negative': 48}
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=Path('var/slm-evaluation/generated'))
    generate(parser.parse_args().output)
