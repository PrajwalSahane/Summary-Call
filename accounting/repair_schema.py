"""Additive, versioned repairs. Never merge identities or rewrite accounting history."""


async def initialize(pool):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193022)')
        await conn.execute('CREATE TABLE IF NOT EXISTS repair_migrations(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())')
        if await conn.fetchval("SELECT 1 FROM repair_migrations WHERE version='001'"):
            return
        await conn.execute('''
            ALTER TABLE users ADD COLUMN email_verified_at TIMESTAMPTZ;
            ALTER TABLE users ADD COLUMN identity_conflict BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE users ADD COLUMN deleted_at TIMESTAMPTZ;
            UPDATE users SET identity_conflict=TRUE,session_version=session_version+1
                WHERE lower(btrim(email)) IN (SELECT lower(btrim(email)) FROM users GROUP BY lower(btrim(email)) HAVING COUNT(*)>1);
            UPDATE users SET password='',session_version=session_version+1 WHERE COALESCE(google_sub,'')<>'' AND COALESCE(password,'')<>'';
            CREATE UNIQUE INDEX users_email_canonical ON users(lower(btrim(email))) WHERE NOT identity_conflict AND deleted_at IS NULL;
            CREATE TABLE auth_sessions (
                id UUID PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), version INTEGER NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL, revoked_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE auth_refresh_tokens (
                digest TEXT PRIMARY KEY, session_id UUID NOT NULL REFERENCES auth_sessions(id), used_at TIMESTAMPTZ
            );
            CREATE TABLE auth_challenges (
                id UUID PRIMARY KEY, digest TEXT UNIQUE NOT NULL, purpose TEXT NOT NULL,
                email TEXT NOT NULL, user_id INTEGER REFERENCES users(id), payload JSONB NOT NULL DEFAULT '{}',
                expires_at TIMESTAMPTZ NOT NULL, consumed_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE firm_invitations (
                id UUID PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id), email TEXT NOT NULL,
                digest TEXT UNIQUE NOT NULL, created_by INTEGER NOT NULL REFERENCES users(id),
                expires_at TIMESTAMPTZ NOT NULL, revoked_at TIMESTAMPTZ, consumed_at TIMESTAMPTZ
            );
            CREATE TABLE mail_outbox (
                id BIGSERIAL PRIMARY KEY, recipient TEXT NOT NULL, subject TEXT NOT NULL, payload JSONB NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt TIMESTAMPTZ NOT NULL DEFAULT NOW(), created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE bridge_enrollments (
                digest TEXT PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id), created_by INTEGER NOT NULL REFERENCES users(id),
                expires_at TIMESTAMPTZ NOT NULL, consumed_at TIMESTAMPTZ
            );
            CREATE TABLE firm_bridges (
                id UUID PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id), name TEXT NOT NULL,
                credential_digest TEXT UNIQUE NOT NULL, enrolled_by INTEGER NOT NULL REFERENCES users(id),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), revoked_at TIMESTAMPTZ
            );
            ALTER TABLE bank_posting_batches ADD COLUMN bridge_id UUID REFERENCES firm_bridges(id);
            ALTER TABLE bank_posting_batches ADD COLUMN dispatched_at TIMESTAMPTZ;
            ALTER TABLE bank_posting_batches ADD COLUMN account_snapshot JSONB;
            CREATE TABLE company_bank_accounts (
                id BIGSERIAL PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id), label TEXT NOT NULL,
                account_identifier TEXT NOT NULL, currency TEXT NOT NULL CHECK(currency='INR'),
                tally_ledger TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                UNIQUE(company_id,account_identifier)
            );
            ALTER TABLE statements ADD COLUMN bank_account_id BIGINT REFERENCES company_bank_accounts(id);
            ALTER TABLE statements ADD COLUMN bank_account_revision INTEGER;
            ALTER TABLE statements ADD COLUMN data_revision BIGINT NOT NULL DEFAULT 1;
            ALTER TABLE statements ADD COLUMN deleted_at TIMESTAMPTZ;
            ALTER TABLE statements ADD COLUMN source_purged_at TIMESTAMPTZ;
            ALTER TABLE companies ADD COLUMN deleted_at TIMESTAMPTZ;
            ALTER TABLE transactions ADD COLUMN imported_identity JSONB;
            UPDATE transactions SET imported_identity=jsonb_build_object('date',tx_date,'narration',narration,'reference',cheque_no,'direction',direction,'amount',amount::text,'balance',balance::text);
            CREATE TABLE posting_duplicate_approvals (
                id UUID PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id), statement_id INTEGER NOT NULL REFERENCES statements(id),
                approved_by INTEGER NOT NULL REFERENCES users(id), fingerprint TEXT NOT NULL, reason TEXT NOT NULL,
                consumed_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            ALTER TABLE billing_jobs ADD COLUMN input_manifest JSONB;
            ALTER TABLE billing_jobs ADD COLUMN lease_generation INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE billing_jobs ADD COLUMN cancel_requested BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE billing_jobs ADD COLUMN statement_id INTEGER REFERENCES statements(id);
            ALTER TABLE billing_jobs ADD COLUMN stage_output JSONB;
            CREATE UNIQUE INDEX one_summary_job ON billing_jobs(statement_id) WHERE kind='summary' AND state IN ('queued','processing');
            CREATE TABLE provider_attempts (
                id UUID PRIMARY KEY, job_id TEXT REFERENCES billing_jobs(id), firm_id INTEGER NOT NULL REFERENCES firms(id),
                company_id INTEGER NOT NULL REFERENCES companies(id), statement_id INTEGER REFERENCES statements(id),
                stage TEXT NOT NULL, provider TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'dispatched',
                usage JSONB NOT NULL DEFAULT '{}', cache_of UUID REFERENCES provider_attempts(id),
                started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), finished_at TIMESTAMPTZ
            );
            CREATE INDEX provider_attempts_job ON provider_attempts(job_id,started_at);
            CREATE TABLE operation_status (
                name TEXT PRIMARY KEY, last_success TIMESTAMPTZ, last_failure TIMESTAMPTZ, error_type TEXT, alerted BOOLEAN NOT NULL DEFAULT FALSE
            );
            CREATE TABLE operation_audit (
                id BIGSERIAL PRIMARY KEY, action TEXT NOT NULL, actor TEXT NOT NULL, details JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            INSERT INTO repair_migrations(version) VALUES('001');
        ''')
        for table in ('repair_migrations','auth_sessions','auth_refresh_tokens','auth_challenges','firm_invitations','mail_outbox',
                      'bridge_enrollments','firm_bridges','company_bank_accounts','posting_duplicate_approvals',
                      'provider_attempts','operation_status','operation_audit'):
            await conn.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
            await conn.execute(f'REVOKE ALL ON {table} FROM PUBLIC')


async def initialize_runtime(pool):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193022)')
        if await conn.fetchval("SELECT 1 FROM repair_migrations WHERE version='002'"):
            return
        await conn.execute('''
            CREATE FUNCTION preserve_import_identity() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP='UPDATE' AND NEW.imported_identity IS DISTINCT FROM OLD.imported_identity THEN
                    RAISE EXCEPTION 'Imported identity is immutable';
                END IF;
                IF TG_OP='INSERT' THEN
                    NEW.imported_identity=jsonb_build_object('date',NEW.tx_date,'narration',NEW.narration,'reference',NEW.cheque_no,
                        'direction',NEW.direction,'amount',NEW.amount::text,'balance',NEW.balance::text);
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER preserve_import_identity BEFORE INSERT OR UPDATE ON transactions FOR EACH ROW EXECUTE FUNCTION preserve_import_identity();
            CREATE FUNCTION statement_data_revision() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW IS DISTINCT FROM OLD AND NEW.data_revision=OLD.data_revision THEN
                    NEW.data_revision=OLD.data_revision+1;
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER statement_data_revision BEFORE UPDATE ON statements FOR EACH ROW EXECUTE FUNCTION statement_data_revision();
            CREATE FUNCTION transactions_data_revision() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP='DELETE' THEN
                    UPDATE statements SET data_revision=data_revision+1 WHERE id IN (SELECT DISTINCT statement_id FROM old_rows);
                ELSE
                    UPDATE statements SET data_revision=data_revision+1 WHERE id IN (SELECT DISTINCT statement_id FROM new_rows);
                END IF;
                RETURN NULL;
            END $$;
            CREATE TRIGGER transactions_insert_revision AFTER INSERT ON transactions REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION transactions_data_revision();
            CREATE TRIGGER transactions_update_revision AFTER UPDATE ON transactions REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION transactions_data_revision();
            CREATE TRIGGER transactions_delete_revision AFTER DELETE ON transactions REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION transactions_data_revision();
            INSERT INTO repair_migrations(version) VALUES('002');
        ''')


async def initialize_evidence(pool):
    async with pool.acquire() as conn,conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193022)')
        if await conn.fetchval("SELECT 1 FROM repair_migrations WHERE version='003'"):
            return
        await conn.execute("""
            ALTER TABLE statements ADD COLUMN original_source TEXT;
            ALTER TABLE statements ADD COLUMN original_source_sha256 TEXT;
            ALTER TABLE statements ADD COLUMN processing_job_id TEXT REFERENCES billing_jobs(id);
            CREATE TABLE operation_control (id INTEGER PRIMARY KEY CHECK(id=1), mutations_paused BOOLEAN NOT NULL DEFAULT FALSE);
            INSERT INTO operation_control(id) VALUES(1);
            ALTER TABLE operation_control ENABLE ROW LEVEL SECURITY;
            REVOKE ALL ON operation_control FROM PUBLIC;
            INSERT INTO repair_migrations(version) VALUES('003');
        """)


async def initialize_recovery(pool):
    async with pool.acquire() as conn,conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193022)')
        if await conn.fetchval("SELECT 1 FROM repair_migrations WHERE version='005'"):
            return
        await conn.execute("""
            ALTER TABLE bank_posting_batches ADD COLUMN quiesced_at TIMESTAMPTZ;
            ALTER TABLE bank_posting_batches ADD COLUMN dispatch_invalidated_at TIMESTAMPTZ;
            INSERT INTO repair_migrations(version) VALUES('005');
        """)


async def initialize_recovery_sessions(pool):
    async with pool.acquire() as conn,conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193022)')
        if await conn.fetchval("SELECT 1 FROM repair_migrations WHERE version='006'"):
            return
        await conn.execute("""ALTER TABLE auth_sessions ADD COLUMN scope TEXT NOT NULL DEFAULT 'application' CHECK(scope IN ('application','recovery'));
            CREATE INDEX statements_processing_job ON statements(processing_job_id) WHERE processing_job_id IS NOT NULL;
            INSERT INTO repair_migrations(version) VALUES('006');""")
