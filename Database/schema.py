"""Core schema bootstrap and legacy column compatibility, serialized at startup."""
import json
from accounting import entitlements
from settings import get_settings


async def initialize(pool):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193019)')
        await conn.execute('''CREATE TABLE IF NOT EXISTS auth_request_limits (
            identity TEXT PRIMARY KEY, bucket BIGINT NOT NULL, hits INTEGER NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
            CREATE INDEX IF NOT EXISTS auth_request_limits_updated ON auth_request_limits(updated_at);''')
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS firms (
                id           SERIAL PRIMARY KEY,
                name         TEXT NOT NULL,
                invite_code  TEXT UNIQUE NOT NULL,
                created_at   TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id          SERIAL PRIMARY KEY,
                first_name  TEXT NOT NULL,
                last_name   TEXT NOT NULL,
                email       TEXT UNIQUE NOT NULL,
                mobile      TEXT,
                password    TEXT NOT NULL,
                role        TEXT DEFAULT 'tax_professional',
                firm_id     INTEGER REFERENCES firms(id),
                is_active   INTEGER DEFAULT 1,
                created_at  TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS companies (
                id         SERIAL PRIMARY KEY,
                name       TEXT NOT NULL,
                code       TEXT UNIQUE,
                gst        TEXT,
                address    TEXT,
                firm_id    INTEGER REFERENCES firms(id),
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS statements (
                id                      SERIAL PRIMARY KEY,
                company_id              INTEGER REFERENCES companies(id) ON DELETE CASCADE,
                bank_name               TEXT,
                account_no              TEXT,
                from_date               TEXT,
                to_date                 TEXT,
                file_name               TEXT,
                status                  TEXT DEFAULT 'processing',
                total                   INTEGER DEFAULT 0,
                pending                 INTEGER DEFAULT 0,
                saved                   INTEGER DEFAULT 0,
                synced                  INTEGER DEFAULT 0,
                ocr_page_count          INTEGER DEFAULT 0,
                genai_prompt_tokens     BIGINT DEFAULT 0,
                genai_output_tokens     BIGINT DEFAULT 0,
                genai_thinking_tokens   BIGINT DEFAULT 0,
                raw_json                TEXT,
                validation_status       TEXT DEFAULT '',
                validation_report_json  TEXT DEFAULT '',
                extracted_total_debits   DOUBLE PRECISION,
                extracted_total_credits  DOUBLE PRECISION,
                extracted_closing_balance DOUBLE PRECISION,
                computed_total_debits    DOUBLE PRECISION,
                computed_total_credits   DOUBLE PRECISION,
                computed_closing_balance DOUBLE PRECISION,
                job_progress            INTEGER DEFAULT 0,
                job_stage               TEXT DEFAULT '',
                created_at              TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id                 SERIAL PRIMARY KEY,
                statement_id       INTEGER NOT NULL REFERENCES statements(id) ON DELETE CASCADE,
                company_id         INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                firm_id            INTEGER REFERENCES firms(id),
                tx_date            TEXT,
                narration          TEXT,
                cheque_no          TEXT,
                tx_type            TEXT DEFAULT 'Receipt',
                direction          TEXT DEFAULT 'Withdrawal',
                amount             DOUBLE PRECISION DEFAULT 0,
                balance            DOUBLE PRECISION,
                ledger             TEXT DEFAULT '',
                clean_entity       TEXT DEFAULT '',
                math_corrected     INTEGER DEFAULT 0,
                original_amount    DOUBLE PRECISION,
                math_mismatch_flag INTEGER DEFAULT 0,
                is_saved           INTEGER DEFAULT 0,
                tally_synced       INTEGER DEFAULT 0,
                line_sort          DOUBLE PRECISION,
                created_at         TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS tally_config (
                id         INTEGER PRIMARY KEY DEFAULT 1,
                host       TEXT DEFAULT 'localhost',
                port       INTEGER DEFAULT 9000,
                connected  INTEGER DEFAULT 0,
                last_sync  TIMESTAMPTZ,
                CONSTRAINT tally_config_singleton CHECK (id = 1)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS firm_tally_config (
                firm_id INTEGER PRIMARY KEY REFERENCES firms(id),
                host TEXT NOT NULL DEFAULT 'localhost',
                port INTEGER NOT NULL DEFAULT 9000,
                connected INTEGER NOT NULL DEFAULT 0,
                last_sync TIMESTAMPTZ,
                last_ping_ms INTEGER,
                last_ping_at TIMESTAMPTZ,
                bridge_url TEXT,
                companies_seen INTEGER NOT NULL DEFAULT 0
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS ledger_master (
                id           SERIAL PRIMARY KEY,
                company_id   INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                ledger_name  TEXT NOT NULL,
                parent_group TEXT DEFAULT '',
                UNIQUE (company_id, ledger_name)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS entity_ledger_mapping (
                id          SERIAL PRIMARY KEY,
                company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                entity_name TEXT NOT NULL,
                ledger_name TEXT NOT NULL,
                UNIQUE (company_id, entity_name)
            )
        """)
        # Tally masters cache (per firm). Pulled from the local Tally bridge
        # (Companies / Ledgers / Groups / Voucher Types) so users don't have to
        # type names that already exist in their CA's Tally book.
        # tally_company is "" (empty string) for the COMPANY master rows themselves
        # and the exact Tally company name for ledgers / groups / voucher types.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS tally_masters (
                id            SERIAL PRIMARY KEY,
                firm_id       INTEGER REFERENCES firms(id) ON DELETE CASCADE,
                master_type   TEXT NOT NULL,
                tally_company TEXT NOT NULL DEFAULT '',
                name          TEXT NOT NULL,
                parent        TEXT NOT NULL DEFAULT '',
                metadata      JSONB DEFAULT '{}'::jsonb,
                synced_at     TIMESTAMPTZ DEFAULT NOW(),
                UNIQUE (firm_id, master_type, tally_company, name)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_tally_masters_lookup
            ON tally_masters(firm_id, master_type, tally_company)
        """)

        # Day-book voucher pull-in from Tally. Unlike transactions (PDF extraction),
        # these rows originate from the user's live Tally book and are used for
        # read-only reconciliation / viewing. Keyed by a composite tuple so the
        # same voucher number can legitimately exist across companies / types.


        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_statement_id
            ON transactions(statement_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_company_id
            ON transactions(company_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_firm_id
            ON transactions(firm_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_statements_company_id
            ON statements(company_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_is_saved
            ON transactions(is_saved)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_ledger_master_company_id
            ON ledger_master(company_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_entity_ledger_mapping_company_id
            ON entity_ledger_mapping(company_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_companies_firm_id
            ON companies(firm_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_line_sort
            ON transactions(statement_id, line_sort)
        """)

        for col_sql in [
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS clean_entity TEXT DEFAULT ''",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS math_corrected INTEGER DEFAULT 0",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS original_amount DOUBLE PRECISION",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS math_mismatch_flag INTEGER DEFAULT 0",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS company_id INTEGER REFERENCES companies(id)",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS firm_id INTEGER REFERENCES firms(id)",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS validation_status TEXT DEFAULT ''",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS validation_report_json TEXT DEFAULT ''",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS extracted_total_debits DOUBLE PRECISION",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS extracted_total_credits DOUBLE PRECISION",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS extracted_closing_balance DOUBLE PRECISION",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS computed_total_debits DOUBLE PRECISION",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS computed_total_credits DOUBLE PRECISION",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS computed_closing_balance DOUBLE PRECISION",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active INTEGER DEFAULT 1",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS firm_id INTEGER REFERENCES firms(id)",
            "ALTER TABLE companies ADD COLUMN IF NOT EXISTS firm_id INTEGER REFERENCES firms(id)",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS ocr_page_count INTEGER DEFAULT 0",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS genai_prompt_tokens BIGINT DEFAULT 0",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS genai_output_tokens BIGINT DEFAULT 0",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS genai_thinking_tokens BIGINT DEFAULT 0",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS job_progress INTEGER DEFAULT 0",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS job_stage TEXT DEFAULT ''",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS pdf_page INTEGER",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS odl_layout_json TEXT",
            # Push idempotency: REMOTEID is the stable cross-Tally identifier we send
            # in every voucher import. tally_pushed_at lets the UI flag rows that have
            # already gone to Tally so a re-push warns about duplicates.
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS tally_remote_id TEXT",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS tally_pushed_at TIMESTAMPTZ",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS posting_batch_id TEXT",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS manual_request_key TEXT",
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS manual_request_fingerprint TEXT",
            # Stable display / insert order (manual rows between extracted lines).
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS line_sort DOUBLE PRECISION",
            # Money direction (Withdrawal/Deposit) is the ground truth for debit/credit,
            # decoupled from the Tally voucher type (Payment/Receipt/Contra/Journal/Sales/Purchase).
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS direction TEXT",
            "UPDATE transactions SET direction = 'Deposit' WHERE direction IS NULL AND tx_type IN ('Receipt', 'Contra Deposit')",
            "UPDATE transactions SET direction = 'Withdrawal' WHERE direction IS NULL AND tx_type IN ('Payment', 'Contra Withdrawal', 'Journal')",
            "UPDATE transactions SET direction = 'Withdrawal' WHERE direction IS NULL",
            # Fold legacy split-contra voucher values into the standard Tally 'Contra' type.
            "UPDATE transactions SET tx_type = 'Contra' WHERE tx_type IN ('Contra Deposit', 'Contra Withdrawal')",
            # Binds a PVS company to its exact Tally company name so the SVCURRENTCOMPANY
            # used at push time is per-statement rather than a single global setting.
            "ALTER TABLE companies ADD COLUMN IF NOT EXISTS tally_company_name TEXT",
            # Duplicate-statement detection. Hash = sha1(company_id|bank|acct4|from|to)
            # and is set when processing finishes (it needs from/to dates from extraction).
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS dedup_hash TEXT",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS duplicate_of INTEGER REFERENCES statements(id) ON DELETE SET NULL",
            "ALTER TABLE statements ADD COLUMN IF NOT EXISTS completed_at TIMESTAMPTZ",
            "UPDATE statements SET completed_at = created_at WHERE status = 'complete' AND completed_at IS NULL",
            # TaxOne-style: global "Active Tally Company" chosen by the user.
            # Used by the Review ledger dropdown, Upload company picker, and the
            # /tally masters hub so every page is scoped to the same book.
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS active_tally_company TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS tally_auto_sync_minutes INTEGER DEFAULT 0",
            # Real connection telemetry (replaces the old simulated /api/tally/connect).
            "ALTER TABLE tally_config ADD COLUMN IF NOT EXISTS last_ping_ms INTEGER",
            "ALTER TABLE tally_config ADD COLUMN IF NOT EXISTS last_ping_at TIMESTAMPTZ",
            "ALTER TABLE tally_config ADD COLUMN IF NOT EXISTS bridge_url TEXT",
            "ALTER TABLE tally_config ADD COLUMN IF NOT EXISTS companies_seen INTEGER DEFAULT 0",
            "ALTER TABLE entity_ledger_mapping ADD COLUMN IF NOT EXISTS match_count INTEGER DEFAULT 1",
            "ALTER TABLE entity_ledger_mapping ADD COLUMN IF NOT EXISTS last_used TIMESTAMPTZ DEFAULT NOW()",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS google_sub TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS theme_preference TEXT DEFAULT 'light'",
        ]:
            await conn.execute(col_sql)
        await conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_sub ON users(google_sub) WHERE google_sub IS NOT NULL"
        )
        await conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_manual_transaction_request
            ON transactions(statement_id,manual_request_key) WHERE manual_request_key IS NOT NULL""")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_statements_dedup_hash ON statements(dedup_hash)"
        )

        await conn.execute("ALTER TABLE statements DROP COLUMN IF EXISTS suggestion")

        await conn.execute("""
            UPDATE transactions t
            SET company_id = s.company_id
            FROM statements s
            WHERE t.statement_id = s.id AND t.company_id IS NULL
        """)
        await conn.execute("""
            UPDATE transactions t
            SET firm_id = c.firm_id
            FROM statements s
            JOIN companies c ON c.id = s.company_id
            WHERE t.statement_id = s.id AND t.firm_id IS NULL
        """)
        await conn.execute(
            "UPDATE transactions SET line_sort = id::float WHERE line_sort IS NULL"
        )

        for drop_sql in (
            "ALTER TABLE transactions DROP COLUMN IF EXISTS value_date",
            "ALTER TABLE transactions DROP COLUMN IF EXISTS confidence",
            "ALTER TABLE transactions DROP COLUMN IF EXISTS last_gemini_call",
            "ALTER TABLE transactions DROP COLUMN IF EXISTS correction_reason",
            "ALTER TABLE transactions DROP COLUMN IF EXISTS correction_rule",
        ):
            await conn.execute(drop_sql)
        if not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM transactions WHERE company_id IS NULL)'):
            await conn.execute("ALTER TABLE transactions ALTER COLUMN company_id SET NOT NULL")

        await conn.execute(
            "INSERT INTO tally_config (id) VALUES (1) ON CONFLICT (id) DO NOTHING"
        )
        # Empty string violates UNIQUE like a normal value; NULL is allowed multiple times.
        await conn.execute("UPDATE companies SET code = NULL WHERE code = ''")

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS subscription_plans (
                id                SERIAL PRIMARY KEY,
                code              TEXT UNIQUE NOT NULL,
                name              TEXT NOT NULL,
                price_inr         INTEGER DEFAULT 0,
                price_usd         INTEGER DEFAULT 0,
                stripe_price_id   TEXT,
                razorpay_plan_id  TEXT,
                limits            JSONB DEFAULT '{}',
                created_at        TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS firm_subscriptions (
                id                        SERIAL PRIMARY KEY,
                firm_id                   INTEGER UNIQUE REFERENCES firms(id) ON DELETE CASCADE,
                plan_code                 TEXT NOT NULL DEFAULT 'free',
                status                    TEXT NOT NULL DEFAULT 'active',
                provider                  TEXT DEFAULT 'manual',
                external_subscription_id  TEXT,
                external_customer_id      TEXT,
                current_period_end        TIMESTAMPTZ,
                created_at                TIMESTAMPTZ DEFAULT NOW(),
                updated_at                TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS payment_events (
                id           SERIAL PRIMARY KEY,
                firm_id      INTEGER REFERENCES firms(id) ON DELETE SET NULL,
                provider     TEXT NOT NULL,
                event_type   TEXT NOT NULL,
                external_id  TEXT,
                payload      JSONB,
                created_at   TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_payment_events_firm_id
            ON payment_events(firm_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_firm_subscriptions_plan_code
            ON firm_subscriptions(plan_code)
        """)

        for code, (price, _, _) in entitlements.PLAN_DEFAULTS.items():
            await conn.execute(
                """INSERT INTO subscription_plans
                    (code,name,price_inr,price_usd,stripe_price_id,razorpay_plan_id,limits)
                    VALUES($1,$2,$3,0,NULL,$4,$5::jsonb) ON CONFLICT(code) DO NOTHING""",
                code, code.title(), price,
                getattr(get_settings(), f"RAZORPAY_PLAN_ID_{code.upper()}", "").strip() or None,
                json.dumps(entitlements.plan_limits(code)),
            )
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS subscription_addons (
                id                SERIAL PRIMARY KEY,
                code              TEXT UNIQUE NOT NULL,
                name              TEXT NOT NULL,
                price_inr         INTEGER NOT NULL DEFAULT 0,
                bonus_amount      INTEGER NOT NULL DEFAULT 0,
                stripe_price_id   TEXT,
                eligible_plans    TEXT[] DEFAULT ARRAY['plus', 'pro'],
                active            BOOLEAN DEFAULT TRUE,
                created_at        TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS firm_addon_purchases (
                id                   SERIAL PRIMARY KEY,
                firm_id              INTEGER NOT NULL REFERENCES firms(id) ON DELETE CASCADE,
                addon_code           TEXT NOT NULL REFERENCES subscription_addons(code),
                quantity             INTEGER NOT NULL DEFAULT 1,
                bonus_amount         INTEGER NOT NULL,
                billing_year         INTEGER NOT NULL,
                payment_provider     TEXT NOT NULL,
                external_payment_id  TEXT NOT NULL UNIQUE,
                purchased_at         TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_firm_addon_purchases_firm_year
            ON firm_addon_purchases(firm_id, billing_year)
        """)

        await conn.execute(
            """
            INSERT INTO subscription_addons (code, name, price_inr, bonus_amount, stripe_price_id, eligible_plans)
            VALUES ('tx_10k', 'Extra 10,000 transactions', 999, 10000, NULL, ARRAY['plus', 'pro'])
            ON CONFLICT (code) DO NOTHING
            """,
        )

