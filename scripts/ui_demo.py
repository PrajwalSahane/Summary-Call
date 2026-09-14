"""Serve the real application with generated records in a disposable schema.

Requires ACCOUNTING_TEST_DATABASE_URL explicitly. Never reads .env. Build
Frontend/dist first, then run `uv run python scripts/ui_demo.py`. Do not point
this at a production database. It applies migrations only inside its own schema.
"""
import json
import os
from pathlib import Path
import sys
import uuid
from contextlib import asynccontextmanager


def run():
    uri = os.environ.get('ACCOUNTING_TEST_DATABASE_URL')
    if not uri:
        raise SystemExit('Set ACCOUNTING_TEST_DATABASE_URL to an explicitly disposable PostgreSQL database')
    os.environ['PYTHON_DOTENV_DISABLED'] = '1'
    for key in list(os.environ):
        if key.startswith(('DATABASE_', 'STRIPE_', 'RAZORPAY_', 'GOOGLE_', 'GEMINI_', 'OPENROUTER_', 'MISTRAL_', 'OTEL_')):
            os.environ.pop(key)
    os.environ.update(
        DATABASE_URL=uri, DATABASE_SSL='0', GOOGLE_API_KEY='synthetic-test-key-never-use',
        APP_SECRET_KEY=uuid.uuid4().hex + uuid.uuid4().hex, APP_ENV='test', RENDER='false',
    )
    from tempfile import TemporaryDirectory
    with TemporaryDirectory(prefix='godvalley-ui-') as uploads:
        os.environ['DOCS_DIR'] = uploads
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import asyncpg
        import uvicorn
        import main
        from Database import supabasedb as db
        import security

        original = main.app.router.lifespan_context
        schema = 'ui_' + uuid.uuid4().hex

        @asynccontextmanager
        async def demo_lifespan(app):
            admin = await asyncpg.connect(uri)
            await admin.execute(f'CREATE SCHEMA {schema}')
            db._pool = await asyncpg.create_pool(uri, min_size=1, max_size=5, server_settings={'search_path': schema})
            try:
                async with original(app):
                    pool = db._pool
                    async with pool.acquire() as conn:
                        firm = await conn.fetchval("INSERT INTO firms(name,invite_code) VALUES('Acme & Associates · Demo','DEMO-INVITE') RETURNING id")
                        await conn.fetchval("INSERT INTO users(first_name,last_name,email,password,role,firm_id) VALUES('Aarav','Shah','demo@example.test',$1,'admin',$2) RETURNING id", security.hash_password('Demo-only-passphrase!'), firm)
                        await conn.execute("INSERT INTO users(first_name,last_name,email,password,role,firm_id) VALUES('Priya','Mehta','staff@example.test',$1,'tax_professional',$2)", security.hash_password('Demo-only-passphrase!'), firm)
                        company = await conn.fetchval("INSERT INTO companies(name,code,firm_id,tally_company_name) VALUES('Acme Trading · Demo','ACME',$1,'Acme Trading') RETURNING id", firm)
                        await conn.execute("INSERT INTO tally_masters(firm_id,master_type,tally_company,name,metadata) VALUES($1,'company','','Acme Trading',$2::jsonb)", firm, json.dumps({'gstin': '27AAAAA0000A1Z5', 'state': 'Maharashtra', 'starting_from': '2026-04-01', 'base_currency_symbol': '₹'}))
                        for name, parent in [('Evergreen Supplies', 'Sundry Creditors'), ('Purchases', 'Purchase Accounts'), ('Sales', 'Sales Accounts'), ('Input CGST', 'Duties & Taxes'), ('Input SGST', 'Duties & Taxes'), ('HDFC Bank', 'Bank Accounts')]:
                            await conn.execute("INSERT INTO tally_masters(firm_id,master_type,tally_company,name,parent,metadata) VALUES($1,'ledger','Acme Trading',$2,$3,'{}')", firm, name, parent)
                        statement = await conn.fetchval("INSERT INTO statements(company_id,file_name,bank_name,account_no,from_date,to_date,status,total,pending,completed_at) VALUES($1,'HDFC_April_2026.csv','HDFC Bank','00001234821','2026-04-01','2026-04-30','complete',12,12,NOW()) RETURNING id", company)
                        entries = [
                            ('NEFT · Evergreen Supplies · Invoice ES-0421', 18500, 'Payment', 'Withdrawal', 'Evergreen Supplies', 0),
                            ('NEFT · Orion Retail · Customer settlement', 92000, 'Receipt', 'Deposit', 'Sales', 1),
                            ('UPI · Cloud software subscription · April 2026', 2499, 'Payment', 'Withdrawal', 'Software Expenses', 0),
                            ('Bank charges · NEFT processing fee', 236, 'Payment', 'Withdrawal', 'Bank Charges', 0),
                            ('Transfer from current account · Working capital', 50000, 'Contra', 'Deposit', 'Current Account', 1),
                            ('NEFT · Evergreen Supplies · Invoice ES-0432', 12600, 'Payment', 'Withdrawal', 'Evergreen Supplies', 0),
                            ('Office rent · April 2026 · Reference 903451', 28000, 'Payment', 'Withdrawal', 'Rent Expenses', 1),
                            ('UPI · Customer receipt · Zenith Enterprises', 15400, 'Receipt', 'Deposit', 'Sales', 0),
                            ('Salary transfer · April payroll', 45000, 'Payment', 'Withdrawal', 'Salary Expenses', 0),
                            ('Interest credited · Savings account', 842, 'Receipt', 'Deposit', 'Interest Income', 0),
                            ('NEFT · Evergreen Supplies · Invoice ES-0458', 7800, 'Payment', 'Withdrawal', '', 0),
                            ('UPI · Internet service · Office broadband', 1416, 'Payment', 'Withdrawal', 'Internet Expenses', 0),
                        ]
                        balance = 80000
                        for i, (narration, amount, voucher, direction, ledger, verified) in enumerate(entries):
                            balance += amount if direction == 'Deposit' else -amount
                            await conn.execute("INSERT INTO transactions(statement_id,company_id,firm_id,tx_date,narration,amount,balance,tx_type,direction,ledger,is_saved,line_sort) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)", statement, company, firm, f'2026-04-{i+1:02}', narration, amount, balance, voucher, direction, ledger, verified, i+1)
                        summary = dict(opening_balance=80000, closing_balance=balance,
                            total_debits=sum(e[1] for e in entries if e[3]=='Withdrawal'),
                            total_credits=sum(e[1] for e in entries if e[3]=='Deposit'), transaction_count=12)
                        await conn.execute("UPDATE statements SET saved=3,pending=9,validation_status='PASSED OK',validation_report_json=$2 WHERE id=$1", statement,
                            json.dumps(dict(status='PASSED OK',computed_summary=summary,extracted_summary=summary)))
                        if os.environ.get('GODVALLEY_DEMO_LARGE_BANK') == '1':
                            large = await conn.fetchval("INSERT INTO statements(company_id,file_name,bank_name,from_date,to_date,status,total,pending) VALUES($1,'Scale_QA_5000.csv','HDFC Bank','2026-04-01','2026-04-30','complete',5000,5000) RETURNING id", company)
                            await conn.execute("""INSERT INTO transactions(statement_id,company_id,firm_id,tx_date,narration,ledger,tx_type,direction,amount,balance,line_sort)
                                SELECT $1,$2,$3,'2026-04-01','Synthetic capacity transaction '||n,'Purchases','Payment','Withdrawal',1,1000000-n,n
                                FROM generate_series(1,5000) n""", large, company, firm)
                    print('Demo: http://127.0.0.1:5176 · demo@example.test / Demo-only-passphrase!', flush=True)
                    yield
            finally:
                if db._pool:
                    await db._pool.close()
                await admin.execute(f'DROP SCHEMA {schema} CASCADE')
                await admin.close()

        main.app.router.lifespan_context = demo_lifespan
        uvicorn.run(main.app, host='127.0.0.1', port=5176, access_log=False)


if __name__ == '__main__':
    run()
