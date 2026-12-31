"""App JWTs are checked by FastAPI; browser database roles must have no direct access."""

APP_TABLES = (
    'auth_request_limits', 'firms', 'users', 'companies', 'statements', 'transactions',
    'tally_config', 'firm_tally_config', 'ledger_master', 'entity_ledger_mapping', 'tally_masters',
    'subscription_plans', 'firm_subscriptions', 'payment_events', 'subscription_addons', 'firm_addon_purchases',
    'bank_migrations', 'bank_review_events', 'bank_posting_batches',
    'billing_periods', 'billing_usage', 'billing_grants', 'billing_checkouts', 'billing_webhooks',
    'billing_changes', 'billing_jobs', 'billing_audit', 'billing_receipts', 'billing_payment_guards', 'billing_migrations',
    'statement_recipes', 'statement_recipe_calls', 'statement_recipe_events',
)

RECIPE_TABLES = ('statement_recipes', 'statement_recipe_calls', 'statement_recipe_events')


async def revoke_browser_roles(conn, tables):
    """Keep PostgREST anon/authenticated roles from reading application tables."""
    roles = await conn.fetch("SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated')")
    recipients = 'PUBLIC' + ''.join(', "' + role['rolname'] + '"' for role in roles)
    for table in tables:
        if not await conn.fetchval('SELECT to_regclass($1)', table):
            continue
        await conn.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        await conn.execute(f'REVOKE ALL ON {table} FROM {recipients}')


async def initialize(pool):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193021)')
        if await conn.fetchval("SELECT 1 FROM bank_migrations WHERE version='002'"):
            return
        await revoke_browser_roles(conn, APP_TABLES)
        await conn.execute("""INSERT INTO bank_migrations(version,details)
            VALUES('002','{"access":"FastAPI only; direct browser roles revoked"}')""")
