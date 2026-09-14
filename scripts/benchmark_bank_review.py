"""Synthetic capacity baseline. Explicit disposable DB only; no .env, OCR or Tally.

uv run python scripts/benchmark_bank_review.py --customers 10000 --requests 400 --concurrency 20
Creates and drops a private schema. In-process HTTP excludes network/TLS costs.
"""
import argparse
from contextlib import asynccontextmanager
import asyncio
import importlib.util
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['PYTHON_DOTENV_DISABLED'] = '1'

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException
from accounting import bank_review
from accounting.bank_api import create_router
import security


async def run(args):
    uri = os.environ.get('ACCOUNTING_TEST_DATABASE_URL')
    if not uri: raise SystemExit('An explicit disposable ACCOUNTING_TEST_DATABASE_URL is required')
    os.environ['APP_SECRET_KEY'] = uuid.uuid4().hex * 2
    os.environ['APP_ENV'] = 'test'
    schema = 'bench_' + uuid.uuid4().hex
    admin = await asyncpg.connect(uri)
    await admin.execute(f'CREATE SCHEMA {schema}')
    pool = await asyncpg.create_pool(uri, min_size=1, max_size=args.pool_size, server_settings={'search_path': schema})
    spec = importlib.util.spec_from_file_location('isolated_benchmark_db', Path(__file__).parents[1]/'Database/supabasedb.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._pool = pool
    try:
        await module.init_db()
        await bank_review.initialize(pool)
        async with pool.acquire() as conn:
            await conn.execute("INSERT INTO firms(id,name,invite_code) SELECT n,'QA '||n,'QA'||n FROM generate_series(1,$1) n", args.customers)
            await conn.execute("INSERT INTO users(id,first_name,last_name,email,password,firm_id) SELECT n,'QA','User','qa'||n||'@example.invalid','unused',n FROM generate_series(1,$1) n", args.customers)
            await conn.execute("INSERT INTO companies(id,name,code,firm_id) SELECT n,'QA '||n,'QA'||n,n FROM generate_series(1,$1) n", args.customers)
            await conn.execute("INSERT INTO statements(id,company_id,file_name) SELECT n,n,'synthetic.csv' FROM generate_series(1,$1) n", args.customers)
            await conn.execute("""INSERT INTO transactions(statement_id,company_id,firm_id,tx_date,narration,ledger,amount,direction,tx_type,line_sort)
                SELECT firm,firm,firm,'2026-04-01','Synthetic customer transaction '||n,'Supplier',n,'Withdrawal','Payment',n
                FROM generate_series(1,$1) firm CROSS JOIN generate_series(1,10) n""", args.customers)
            await conn.execute("""INSERT INTO transactions(statement_id,company_id,firm_id,tx_date,narration,ledger,amount,direction,tx_type,line_sort)
                SELECT 1,1,1,'2026-04-01','Synthetic large statement '||n,'Supplier',n,'Withdrawal','Payment',n
                FROM generate_series(11,5000) n""")
            await conn.execute('ANALYZE')
        before = json.dumps(await module.get_transactions(1), separators=(',', ':')).encode()
        after = json.dumps(await bank_review.listing(pool, 1, 1), separators=(',', ':')).encode()

        query_counts = {}
        async with pool.acquire() as conn:
            class MeasuredPool:
                @asynccontextmanager
                async def acquire(self):
                    yield conn
            measured = MeasuredPool()
            txids = [row['id'] for row in await conn.fetch('SELECT id FROM transactions WHERE statement_id=1 ORDER BY id LIMIT 100')]
            queries = []
            with conn.query_logger(lambda record: queries.append(record.query)):
                module._pool = measured
                try:
                    await bank_review.mutate(measured, 1, 1, dict.fromkeys(txids, 1), {'ledger': 'Revision-checked benchmark'})
                    await asyncio.sleep(0)
                    query_counts['bulk_sql_statements'] = len(queries)
                finally:
                    module._pool = pool

        async def caller(authorization):
            claims = security.decode_access_token((authorization or '').removeprefix('Bearer '))
            if not claims: raise HTTPException(401)
            user = await module.get_user_by_id(claims['user_id'])
            if not security.session_matches(claims, user): raise HTTPException(401)
            return {'firm_id': user['firm_id'], 'user_id': user['id']}
        async def owned(info, statement):
            if await module.statement_firm_id(statement) != info['firm_id']: raise HTTPException(404)
        async def get_pool(): return pool
        app = FastAPI()
        app.include_router(create_router(caller, lambda info: info['firm_id'], owned, get_pool))
        timings, errors = [], []
        semaphore = asyncio.Semaphore(args.concurrency)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
            async def request(index):
                # Half exercise a 5,000-entry statement; half cross isolated customer firms.
                customer = 1 if index % 2 == 0 else index % args.customers + 1
                token = security.create_access_token(customer, f'qa{customer}@example.invalid', 0)
                async with semaphore:
                    start = time.perf_counter()
                    response = await client.get(f'/api/bank-review/{customer}', headers={'Authorization': 'Bearer '+token})
                    timings.append((time.perf_counter()-start)*1000)
                    if response.status_code != 200: errors.append(response.status_code)
            await request(0)
            timings.clear()
            started = time.perf_counter()
            await asyncio.gather(*(request(index) for index in range(args.requests)))
            elapsed = time.perf_counter()-started
        ordered = sorted(timings)
        summary = dict(**query_counts, customers=args.customers, transaction_rows=args.customers*10+4990,
            large_statement_rows=5000, page_rows=50, legacy_payload_bytes=len(before), paginated_payload_bytes=len(after),
            requests=args.requests, concurrency=args.concurrency, pool_connections=args.pool_size,
            errors=len(errors), elapsed_seconds=round(elapsed,3), requests_per_second=round(args.requests/elapsed,1),
            p50_ms=round(statistics.median(timings),2), p95_ms=round(ordered[math.ceil(len(ordered)*.95)-1],2),
            p99_ms=round(ordered[math.ceil(len(ordered)*.99)-1],2),
            scope='Local in-process HTTP, real JWT/session and ownership reads, disposable PostgreSQL; no network, TLS, OCR, uploads or Tally')
        print(json.dumps(summary, indent=2))
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA {schema} CASCADE')
        await admin.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--customers', type=int, default=10000)
    parser.add_argument('--requests', type=int, default=400)
    parser.add_argument('--concurrency', type=int, default=20)
    parser.add_argument('--pool-size', type=int, default=8)
    args = parser.parse_args()
    if min(vars(args).values()) < 1: parser.error('All counts must be positive')
    asyncio.run(run(args))
