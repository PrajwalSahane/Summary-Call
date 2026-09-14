"""Manual, zero-cost OpenRouter trial using generated statements only.

Run: uv run python scripts/trial_openrouter.py
Never opens uploaded files, connects to the app database or calls Gemini/OCR.
Uses the application's free-model JSON settings and denies provider data collection.
"""
import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['OPENROUTER_MODEL'] = 'google/gemma-4-31b-it:free'

import fitz
import httpx
from AI import openrouter
from settings import get_settings


def fixture():
    rows = [
        ('01/04/2026', 'NEFT TO VENDOR XYZ REF001', '1250.25', '', '8749.75', 'Payment'),
        ('02/04/2026', 'UPI FROM CUSTOMER REF002', '', '5000.50', '13750.25', 'Receipt'),
        ('03/04/2026', 'ATM CASH WDL REF003', '1000.00', '', '12750.25', 'Contra'),
        ('04/04/2026', 'NEFT TO SELF OWN ACCOUNT REF004', '2000.00', '', '10750.25', 'Contra'),
        ('05/04/2026', 'UPI TO VENDOR XYZ REF005', '1250.25', '', '9500.00', 'Payment'),
        ('05/04/2026', 'UPI TO VENDOR XYZ REF006', '1250.25', '', '8249.75', 'Payment'),
    ]
    pages, markdowns, expected = [], [], []
    for index in range(2):
        with fitz.open() as document:
            page = document.new_page(width=842, height=595)
            header = ('SYNTHETIC DEMO BANK - NOT A REAL STATEMENT\nAccount: TEST0001\n'
                      'Holder: SYNTHETIC TRADING\nPeriod: 01/04/2026 to 30/04/2026\nOpening balance: 10000.00')
            page.insert_text((30, 35), header, fontsize=12)
            columns = (30, 135, 515, 620, 725)
            for x, value in zip(columns, ('Date', 'Narration', 'Debit', 'Credit', 'Balance'), strict=True):
                page.insert_text((x, 140), value, fontsize=11)
            markdown = header + '\n|Date|Narration|Debit|Credit|Balance|\n|---|---|---|---|---|\n'
            for offset, row in enumerate(rows[index * 3:index * 3 + 3]):
                for x, value in zip(columns, row[:5], strict=True):
                    page.insert_text((x, 170 + 35 * offset), value or '-', fontsize=10)
                markdown += '|' + '|'.join(row[:5]) + '|\n'
                expected.append(dict(page_number=index + 1, date=row[0], description=row[1],
                                     amount=Decimal(row[2] or row[3]), direction='Withdrawal' if row[2] else 'Deposit',
                                     balance=Decimal(row[4]), voucher_type=row[5]))
            if index == 1:
                footer = 'Closing balance: 8249.75\nTotal debits: 6750.75\nTotal credits: 5000.50\nTransaction count: 6'
                page.insert_text((30, 310), footer, fontsize=12)
                markdown += footer
            pages.append(document.tobytes())
            markdowns.append(markdown)
    return pages, markdowns, expected


def check(result, expected, summary):
    if summary:
        wanted = dict(statement_start_date='01/04/2026', statement_end_date='30/04/2026',
                      opening_balance=Decimal('10000'), closing_balance=Decimal('8249.75'),
                      total_debits=Decimal('6750.75'), total_credits=Decimal('5000.50'), transaction_count=6)
        return {key: result.get(key) == value for key, value in wanted.items()}
    rows = result['transactions']
    checks = {'row_count': len(rows) == len(expected)}
    for field in ('page_number', 'date', 'description', 'amount', 'direction', 'balance', 'voucher_type'):
        checks[field] = [row.get(field) for row in rows] == [row[field] for row in expected]
    return checks


async def run_trial(client, label, pages, markdowns, expected, *, summary=False):
    body = openrouter.request_payload(pages, markdowns, [1, 2], summary=summary, account_holder_hint='SYNTHETIC TRADING')
    started = time.monotonic()
    record = {'scenario': label, 'model': body['model'], 'passed': False,
              'started_at': datetime.now(timezone.utc).isoformat()}
    try:
        # One request per case; do not spend quota on retries or load testing.
        response = await client.post(openrouter.ENDPOINT, json=body)
        record['http_status'] = response.status_code
        if response.status_code == 200:
            data = response.json()
            record['provider'] = data.get('provider')
            usage = data.get('usage') or {}
            record['usage'] = {key: usage.get(key) for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cost')}
            result, _ = openrouter.parse_response(data, summary=summary)
            record['checks'] = check(result, expected, summary)
            record['passed'] = all(record['checks'].values())
        else:
            record['error'] = 'Provider rejected request; financial content and error body omitted'
            record['retry_after'] = response.headers.get('retry-after')
            try:
                error = response.json().get('error') or {}
                record['error_code'] = error.get('code')
                record['provider'] = (error.get('metadata') or {}).get('provider_name')
                message = str(error.get('message', '')).lower()
                record['upstream_throttle'] = 'upstream' in message or 'provider' in message
                record['daily_throttle'] = 'daily' in message or 'per-day' in message
            except ValueError:
                pass
    except (httpx.HTTPError, openrouter.OpenRouterError, ValueError) as exc:
        record['error'] = type(exc).__name__
    record['elapsed_seconds'] = round(time.monotonic() - started, 3)
    print(json.dumps(record), flush=True)
    return record


async def main():
    key = get_settings().OPENROUTER_API_KEY
    if not key:
        raise SystemExit('Set OPENROUTER_API_KEY in the ignored backend .env')
    pages, markdowns, expected = fixture()
    async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + key}, timeout=120, trust_env=False) as client:
        records = []
        for label, text, summary in [('images_and_markdown_1', markdowns, False),
                                     ('images_and_markdown_2', markdowns, False),
                                     ('images_only', ['', ''], False), ('printed_summary', markdowns, True)]:
            records.append(await run_trial(client, label, pages, text, expected, summary=summary))
            if records[-1].get('error'):
                break
    output = Path('/tmp/accounting-openrouter-trials.json')
    previous = json.loads(output.read_text()) if output.exists() else []
    output.write_text(json.dumps(previous + records, indent=2) + '\n')
    print(f'Trial report: {output}', flush=True)


if __name__ == '__main__':
    asyncio.run(main())
