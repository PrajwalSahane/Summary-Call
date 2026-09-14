"""Versioned bank-storage changes, independent of payment catalogue migrations."""


async def initialize(pool):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(734193021)')
            await conn.execute('''CREATE TABLE IF NOT EXISTS bank_migrations (
                version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                details JSONB NOT NULL DEFAULT '{}')''')
            if await conn.fetchval("SELECT 1 FROM bank_migrations WHERE version='001'"):
                return
            columns = {
                'transactions': ('amount', 'balance', 'original_amount'),
                'statements': ('extracted_total_debits', 'extracted_total_credits', 'extracted_closing_balance',
                               'computed_total_debits', 'computed_total_credits', 'computed_closing_balance'),
            }
            for table, names in columns.items():
                for name in names:
                    # Text preserves PostgreSQL's existing float representation;
                    # do not invent lost precision or round historical evidence.
                    await conn.execute(f'''ALTER TABLE {table} ALTER COLUMN {name}
                        TYPE NUMERIC USING {name}::text::numeric''')
                    await conn.execute(f'''ALTER TABLE {table} ADD CONSTRAINT {table}_{name}_finite
                        CHECK ({name} IS NULL OR {name} NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric))''')
            await conn.execute('ALTER TABLE bank_migrations ENABLE ROW LEVEL SECURITY')
            await conn.execute('REVOKE ALL ON bank_migrations FROM PUBLIC')
            await conn.execute('''INSERT INTO bank_migrations(version,details)
                VALUES('001','{"money":"Exact NUMERIC; historical values preserved without rounding"}')''')
