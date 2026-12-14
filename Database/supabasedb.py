"""
PVS Bank Statement App — PostgreSQL (Supabase) via asyncpg.

Configure either:
  - DATABASE_URL=postgresql://user:password@host:5432/postgres
  - or (recommended if password contains @ or %): DATABASE_HOST, DATABASE_USER,
    DATABASE_PASSWORD, DATABASE_NAME, DATABASE_PORT

asyncpg's DSN parser splits on the first ``@``, so passwords starting with ``@`` break
host resolution unless we pass explicit connection kwargs (handled below).
"""
from accounting import auth_work
import asyncio
import hashlib
import ipaddress
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Optional
from urllib.parse import parse_qs, unquote, urlsplit

import asyncpg
from asyncpg.exceptions import UniqueViolationError
from settings import get_settings

import security
from accounting import entitlements


_pool: asyncpg.Pool | None = None


def _ssl_for_host(host: str, dsn_hint: str = "") -> bool | str:
    if not get_settings().DATABASE_SSL:
        return False
    mode = parse_qs(urlsplit(dsn_hint.strip().strip('"').strip("'")).query).get('sslmode', [])
    if mode:
        if len(mode) != 1 or mode[0] not in ('disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full'):
            raise RuntimeError('Invalid DATABASE_URL sslmode')
        return mode[0]
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == 'localhost'
    return False if loopback else 'require'


def _connection_params() -> dict:
    """Preserve discrete-variable precedence and decode PostgreSQL URLs with urllib."""
    config = get_settings()
    if config.DATABASE_HOST and config.DATABASE_USER and config.DATABASE_PASSWORD is not None:
        return {"host": config.DATABASE_HOST.strip(), "port": config.DATABASE_PORT,
                "user": config.DATABASE_USER.strip(), "password": config.DATABASE_PASSWORD,
                "database": config.DATABASE_NAME.strip() or "postgres"}
    try:
        url = urlsplit(config.DATABASE_URL.strip().strip('"').strip("'"))
        if url.scheme not in ("postgres", "postgresql") or not url.hostname or not url.username:
            raise ValueError
        return {"host": url.hostname, "port": url.port or 5432,
                "user": unquote(url.username), "password": unquote(url.password or ""),
                "database": unquote(url.path.lstrip('/')) or "postgres"}
    except ValueError:
        raise RuntimeError('Invalid database configuration: use a PostgreSQL DATABASE_URL or DATABASE_HOST, DATABASE_USER and DATABASE_PASSWORD') from None


_pool_lock = asyncio.Lock()


async def _get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        async with _pool_lock:
            if _pool is None:
                config = get_settings()
                params = _connection_params()
                options = dict(params, min_size=config.DB_POOL_MIN, max_size=config.DB_POOL_MAX,
                               command_timeout=config.DB_COMMAND_TIMEOUT,
                               max_inactive_connection_lifetime=config.DB_MAX_INACTIVE_CONN_LIFETIME)
                if config.DB_DISABLE_STATEMENT_CACHE or params['port'] == 6543:
                    options['statement_cache_size'] = 0
                options['ssl'] = _ssl_for_host(params['host'], config.DATABASE_URL)
                _pool = await asyncpg.create_pool(**options)
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def init_db():
    pool = await _get_pool()
    from Database.schema import initialize as initialize_core
    await initialize_core(pool)
    from accounting.bank_schema import initialize as initialize_bank_schema
    await initialize_bank_schema(pool)
    from accounting.statement_recipes import initialize as initialize_recipes
    await initialize_recipes(pool)
    await entitlements.initialize(pool)
    await entitlements.secure_schema(pool)
    await entitlements.upgrade_worker_schema(pool)
    await entitlements.upgrade_plan_catalogue(pool)
    await entitlements.upgrade_cleanup_schema(pool)
    await entitlements.backfill_documents(pool)
    from accounting.bank_review import initialize as initialize_review
    from Database.access import initialize as initialize_access
    await initialize_review(pool)
    await initialize_access(pool)
    from accounting.repair_schema import initialize as initialize_repairs
    await initialize_repairs(pool)
    from accounting.repair_schema import initialize_runtime
    await initialize_runtime(pool)
    from accounting.repair_schema import initialize_evidence
    await initialize_evidence(pool)
    from accounting.usage_sql import initialize as initialize_usage
    await initialize_usage(pool)
    from accounting.repair_schema import initialize_recovery
    await initialize_recovery(pool)
    from accounting.repair_schema import initialize_recovery_sessions
    await initialize_recovery_sessions(pool)


# ── CRUD helpers ──────────────────────────────────────────────────────────────


def _json_safe(v):
    """asyncpg returns TIMESTAMPTZ as datetime; JSONResponse needs JSON-serializable values."""
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    return v


def row_to_dict(row):
    if not row:
        return None
    return {k: _json_safe(row[k]) for k in row.keys()}


def rows_to_list(rows):
    return [row_to_dict(r) for r in rows]


# Firms
async def get_firm_by_invite_code(code: str):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM firms WHERE invite_code = $1", code.upper())
        return row_to_dict(row)






async def consume_auth_attempt(identity: str, window_seconds: int) -> int:
    """Atomic, shared across API workers; retain hashes rather than raw emails/IPs."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        count = await conn.fetchval('''INSERT INTO auth_request_limits(identity,bucket,hits,updated_at)
            VALUES($1,FLOOR(EXTRACT(EPOCH FROM clock_timestamp())/$2)::BIGINT,1,NOW())
            ON CONFLICT(identity) DO UPDATE SET
                hits=CASE WHEN auth_request_limits.bucket=EXCLUDED.bucket THEN auth_request_limits.hits+1 ELSE 1 END,
                bucket=EXCLUDED.bucket,updated_at=NOW() RETURNING hits''', identity, window_seconds)
        if count == 1:
            await conn.execute("DELETE FROM auth_request_limits WHERE identity IN (SELECT identity FROM auth_request_limits WHERE updated_at < NOW()-INTERVAL '1 day' LIMIT 100)")
        return count


async def get_firm(firm_id: int):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM firms WHERE id = $1", firm_id)
        return row_to_dict(row)


# ── Ownership helpers (multi-tenant isolation) ────────────────────────────────

async def company_firm_id(company_id: int) -> Optional[int]:
    pool = await _get_pool()
    async with pool.acquire() as conn:
        val = await conn.fetchval("SELECT firm_id FROM companies WHERE id = $1 AND deleted_at IS NULL", company_id)
        return int(val) if val is not None else None


async def statement_firm_id(stmt_id: int) -> Optional[int]:
    pool = await _get_pool()
    async with pool.acquire() as conn:
        val = await conn.fetchval(
            """SELECT c.firm_id FROM statements s
               JOIN companies c ON c.id = s.company_id
               WHERE s.id = $1 AND s.deleted_at IS NULL AND c.deleted_at IS NULL""",
            stmt_id,
        )
        return int(val) if val is not None else None


async def transaction_firm_id(tx_id: int) -> Optional[int]:
    pool = await _get_pool()
    async with pool.acquire() as conn:
        val = await conn.fetchval(
            """SELECT COALESCE(t.firm_id, c.firm_id) FROM transactions t
               JOIN companies c ON c.id = t.company_id JOIN statements s ON s.id=t.statement_id
               WHERE t.id = $1 AND s.deleted_at IS NULL AND c.deleted_at IS NULL""",
            tx_id,
        )
        return int(val) if val is not None else None


# Users
async def create_user(
    first_name,
    last_name,
    email,
    mobile,
    password,
    role,
    firm_id=None,
    google_sub=None,
    new_firm_name=None,
    email_verified=False,
):
    import secrets
    import string
    if new_firm_name and firm_id is not None:
        raise ValueError('Choose one firm registration mode')
    new_firm = None
    pool = await _get_pool()
    # Google-only accounts register with an empty password and can never match a
    # login attempt; email/password accounts are stored as Argon2id hashes.
    email = email.strip().lower()
    if password and not password.strip():
        return {'error': 'Password cannot consist only of whitespace'}
    stored_password = await auth_work.run(security.hash_password, password) if password else ""
    try:
        async with entitlements.connection(pool) as conn:
            async with conn.transaction():
                if firm_id is not None:
                    await entitlements.lock(conn,firm_id)
                await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))', 'identity:' + email)
                if await conn.fetchval('SELECT 1 FROM users WHERE lower(btrim(email))=$1', email):
                    return {'error': 'Email already registered'}
                if new_firm_name:
                    for _ in range(10):
                        code = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
                        new_firm = await conn.fetchrow(
                            'INSERT INTO firms(name,invite_code) VALUES($1,$2) ON CONFLICT(invite_code) DO NOTHING RETURNING id,name,invite_code',
                            new_firm_name, code)
                        if new_firm:
                            break
                    if not new_firm:
                        raise ValueError('Could not generate unique invite code')
                    firm_id = new_firm['id']
                    role = 'admin'
                if firm_id is not None:
                    # The firm lock also serializes team changes: two invitations
                    # cannot both consume the same final available seat.
                    firm = await conn.fetchval('SELECT id FROM firms WHERE id=$1 FOR UPDATE', firm_id)
                    if firm is None:
                        raise ValueError("Firm not found")
                    await entitlements.seat_available(conn, firm_id)
                await conn.execute(
                    """INSERT INTO users(first_name,last_name,email,mobile,password,role,firm_id,google_sub,email_verified_at)
                       VALUES($1,$2,$3,$4,$5,$6,$7,$8,CASE WHEN $9 THEN NOW() END)""",
                    first_name,
                    last_name,
                    email,
                    mobile,
                    stored_password,
                    role,
                    firm_id,
                    google_sub,
                    bool(email_verified),
                )
        return {"ok": True, **({"firm": dict(new_firm)} if new_firm else {})}
    except UniqueViolationError:
        return {"error": "Email already registered"}
    except ValueError as exc:
        return {"error": str(exc)}


async def get_user_by_email(email, password):
    """Verify credentials. Transparently upgrades legacy plaintext rows to Argon2."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM users WHERE lower(btrim(email)) = lower(btrim($1)) AND NOT identity_conflict AND deleted_at IS NULL", (email or "").strip()
        )
        if not row:
            return None
        d = row_to_dict(row)
        ok, upgraded = await auth_work.run(security.verify_password, d.get("password"), password or "")
        if not ok:
            return None
        if upgraded:
            await conn.execute(
                "UPDATE users SET password = $1 WHERE id = $2", upgraded, d["id"]
            )
        if d.get("is_active", 1) == 0:
            return {"error": "suspended"}
        return d


async def get_user_by_google_sub(google_sub: str):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE google_sub = $1", google_sub)
        return row_to_dict(row) if row else None


async def get_user_by_email_only(email: str):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE lower(btrim(email)) = lower(btrim($1)) AND NOT identity_conflict AND deleted_at IS NULL", email.strip())
        return row_to_dict(row) if row else None




async def list_users(firm_id: int = None):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        if firm_id is not None:
            rows = await conn.fetch(
                """SELECT id, first_name, last_name, email, mobile, role, is_active, firm_id, created_at
                   FROM users WHERE firm_id = $1 ORDER BY id""",
                firm_id,
            )
        else:
            rows = await conn.fetch(
                """SELECT id, first_name, last_name, email, mobile, role, is_active, firm_id, created_at
                   FROM users ORDER BY id"""
            )
        return rows_to_list(rows)


async def _lock_firm_member(conn, user_id):
    firm_id = await conn.fetchval('SELECT firm_id FROM users WHERE id=$1', user_id)
    # Serialize membership changes per firm before counting remaining admins.
    if firm_id is not None:
        await conn.fetchval('SELECT id FROM firms WHERE id=$1 FOR UPDATE', firm_id)
    row = await conn.fetchrow('SELECT * FROM users WHERE id=$1 FOR UPDATE', user_id)
    if not row:
        raise ValueError('User not found')
    return row


async def _require_another_admin(conn, user):
    if user['role'] == 'admin' and user['is_active'] == 1 and user['firm_id'] is not None:
        other = await conn.fetchval("SELECT id FROM users WHERE firm_id=$1 AND id<>$2 AND role='admin' AND is_active=1 LIMIT 1", user['firm_id'], user['id'])
        if other is None:
            raise ValueError('Your firm must retain at least one active admin')


async def update_user_access(user_id: int, *, role=None, is_active=None):
    if role is not None and role not in ('admin', 'tax_professional'):
        raise ValueError('Invalid role')
    if is_active is not None and is_active not in (0, 1):
        raise ValueError('Invalid account status')
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            user = await _lock_firm_member(conn, user_id)
            if user['deleted_at'] is not None:
                raise ValueError('Deleted membership cannot be reactivated; use verified account recovery')
            next_role = role if role is not None else user['role']
            next_active = is_active if is_active is not None else user['is_active']
            if next_active == 1 and user['is_active'] != 1:
                await entitlements.seat_available(conn, user['firm_id'])
            if next_role != 'admin' or next_active != 1:
                await _require_another_admin(conn, user)
            await conn.execute("UPDATE users SET role=$1,is_active=$2,session_version=session_version+1 WHERE id=$3 AND (role IS DISTINCT FROM $1 OR is_active IS DISTINCT FROM $2)", next_role, next_active, user_id)
    return {'ok': True}


async def delete_user(user_id: int):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            user = await _lock_firm_member(conn, user_id)
            await _require_another_admin(conn, user)
            await conn.execute("UPDATE users SET is_active=0,deleted_at=NOW(),session_version=session_version+1 WHERE id=$1", user_id)
    return {"ok": True}


async def update_user_profile(user_id: int, first_name=None, last_name=None, password=None, current_password=None) -> dict:
    if first_name is not None and not first_name.strip():
        raise ValueError('First name is required')
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT * FROM users WHERE id=$1 FOR UPDATE", user_id)
            if not row or row['is_active'] != 1:
                raise ValueError('Account is unavailable')
            if password is not None:
                if not 12 <= len(password) <= 128 or not password.strip():
                    raise ValueError('Use a password between 12 and 128 characters')
                if not current_password or not (await auth_work.run(security.verify_password, row['password'], current_password))[0]:
                    raise ValueError('Current password is incorrect; Google-only accounts must use Google sign-in')
                await conn.execute("UPDATE users SET password=$1, session_version=session_version+1 WHERE id=$2", await auth_work.run(security.hash_password, password), user_id)
            if first_name is not None:
                await conn.execute("UPDATE users SET first_name=$1 WHERE id=$2", first_name.strip(), user_id)
            if last_name is not None:
                await conn.execute("UPDATE users SET last_name=$1 WHERE id=$2", last_name.strip(), user_id)
            updated = await conn.fetchrow("SELECT id, first_name, last_name, email, role, firm_id, session_version FROM users WHERE id=$1", user_id)
            return row_to_dict(updated)


async def set_user_theme_preference(user_id: int, theme: str) -> dict:
    if theme not in ("light", "dark"):
        return {"error": "Invalid theme. Use 'light' or 'dark'."}
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET theme_preference = $1 WHERE id = $2", theme, user_id
        )
    return {"ok": True, "theme_preference": theme}


# Companies
async def list_companies(firm_id=None):
    """Firm-scoped only. Never return global rows (avoids leaking legacy NULL-firm_id seeds)."""
    pool = await _get_pool()
    if firm_id is None:
        return []
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM companies WHERE firm_id = $1 AND deleted_at IS NULL ORDER BY name", firm_id
        )
        return rows_to_list(rows)


async def get_company_display_name(company_id: int) -> Optional[str]:
    """Return the company display name for LLM Contra classification context."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        name = await conn.fetchval("SELECT name FROM companies WHERE id = $1", company_id)
    s = (name or "").strip()
    return s or None


async def add_company(name, code, gst, address, firm_id=None, tally_company_name=None):
    pool = await _get_pool()
    code_val = (code or "").strip() or None
    gst_val = (gst or "").strip() or None
    addr_val = (address or "").strip() or None
    tally_val = (tally_company_name or "").strip() or None
    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO companies(name, code, gst, address, firm_id, tally_company_name)
                   VALUES($1, $2, $3, $4, $5, $6) RETURNING id, name, code, tally_company_name""",
                name,
                code_val,
                gst_val,
                addr_val,
                firm_id,
                tally_val,
            )
        return {
            "id": row["id"],
            "name": row["name"],
            "code": row["code"],
            "tally_company_name": row["tally_company_name"],
        }
    except UniqueViolationError:
        return {"error": f"Company code '{code_val}' already exists"}


def _tally_company_metadata_to_gst_address(meta: object) -> tuple[str, str]:
    """Map a tally_masters.company metadata JSON object to companies.gst / companies.address."""
    if not meta:
        return "", ""
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except Exception:
            return "", ""
    if not isinstance(meta, dict):
        return "", ""
    gst = (meta.get("gstin") or meta.get("income_tax_number") or "").strip()
    addr_main = (meta.get("address") or "").strip()
    parts = [p for p in (addr_main,) if p]
    pc = (meta.get("pincode") or "").strip()
    if pc:
        parts.append(pc)
    st = (meta.get("state") or "").strip()
    if st and st.lower() not in addr_main.lower():
        parts.append(st)
    address = ", ".join(parts) if parts else ""
    return gst, address


async def find_or_create_company_by_tally(firm_id: int, tally_company_name: str) -> dict:
    """Idempotent helper for the Upload "Pick from Tally" flow: if a PVS company already
    exists for this firm with the same tally_company_name (or display name), return it;
    otherwise create one. Avoids the "create company in two places" pain point."""
    if not firm_id:
        return {"error": "firm_id required"}
    name = (tally_company_name or "").strip()
    if not name:
        return {"error": "tally_company_name required"}
    pool = await _get_pool()
    gst_prefill, addr_prefill = "", ""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, name, code, tally_company_name
            FROM companies
            WHERE firm_id = $1 AND (LOWER(tally_company_name) = LOWER($2) OR LOWER(name) = LOWER($2))
            ORDER BY id ASC
            LIMIT 1
            """,
            firm_id,
            name,
        )
        if row:
            if not row["tally_company_name"]:
                await conn.execute(
                    "UPDATE companies SET tally_company_name = $1 WHERE id = $2",
                    name,
                    row["id"],
                )
            return {
                "id": row["id"],
                "name": row["name"],
                "code": row["code"],
                "tally_company_name": name,
                "created": False,
            }
        meta_row = await conn.fetchrow(
            """
            SELECT metadata
            FROM tally_masters
            WHERE firm_id = $1
              AND master_type = 'company'
              AND tally_company = ''
              AND LOWER(TRIM(name)) = LOWER(TRIM($2))
            LIMIT 1
            """,
            firm_id,
            name,
        )
        if meta_row and meta_row.get("metadata") is not None:
            gst_prefill, addr_prefill = _tally_company_metadata_to_gst_address(meta_row["metadata"])
    created = await add_company(
        name=name,
        code="",
        gst=gst_prefill or "",
        address=addr_prefill or "",
        firm_id=firm_id,
        tally_company_name=name,
    )
    if "error" in created:
        return created
    return {**created, "created": True}


async def delete_company(company_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.fetchrow('SELECT id FROM companies WHERE id=$1 FOR UPDATE', company_id)
            for table in ('statements', 'transactions', 'purchase_imports', 'accounting_documents', 'bank_posting_batches'):
                if await conn.fetchval('SELECT to_regclass($1)', table) is None:
                    continue
                if await conn.fetchval(f'SELECT EXISTS(SELECT 1 FROM {table} WHERE company_id=$1)', company_id):
                    raise ValueError('This company has accounting records and cannot be deleted. Only unused companies can be removed.')
            await conn.execute("UPDATE companies SET deleted_at=NOW() WHERE id=$1", company_id)
    return {"ok": True}


# Statements
# UI/API SELECT lists — omit raw_json, odl_layout_json (large TOAST blobs). List grid also omits validation_report_json.
_STATEMENT_SELECT_LIST_SQL = (
    "s.id, s.company_id, s.bank_name, s.account_no, s.from_date, s.to_date, s.file_name, "
    "s.status, s.total, s.pending, s.saved, s.synced, "
    "s.ocr_page_count, s.genai_prompt_tokens, s.genai_output_tokens, s.genai_thinking_tokens, "
    "s.validation_status, "
    "s.extracted_total_debits, s.extracted_total_credits, s.extracted_closing_balance, "
    "s.computed_total_debits, s.computed_total_credits, s.computed_closing_balance, "
    "s.job_progress, s.job_stage, s.created_at, s.completed_at, s.dedup_hash, s.duplicate_of"
)
_STATEMENT_SELECT_DETAIL_SQL = (
    "s.id, s.company_id, s.bank_name, s.account_no, s.from_date, s.to_date, s.file_name, "
    "s.status, s.total, s.pending, s.saved, s.synced, "
    "s.ocr_page_count, s.genai_prompt_tokens, s.genai_output_tokens, s.genai_thinking_tokens, "
    "s.validation_status, s.validation_report_json, s.review_revision, s.data_revision, "
    "s.extracted_total_debits, s.extracted_total_credits, s.extracted_closing_balance, "
    "s.computed_total_debits, s.computed_total_credits, s.computed_closing_balance, "
    "s.job_progress, s.job_stage, s.created_at, s.completed_at, s.dedup_hash, s.duplicate_of"
)


def _statements_list_scope(company_id, firm_id):
    """WHERE clause (without leading WHERE) and params for firm/company-scoped statement lists."""
    if company_id is not None:
        if firm_id is not None:
            return "s.company_id = $1 AND c.firm_id = $2", [company_id, firm_id]
        return "s.company_id = $1", [company_id]
    if firm_id is not None:
        return "c.firm_id = $1", [firm_id]
    return "TRUE", []


def _normalize_completed_bound(raw: str, bound: str) -> datetime | None:
    """Parse filter value into UTC bounds for ``completed_at`` (day start/end when date-only)."""
    from datetime import timezone

    s = str(raw).strip()
    if not s:
        return None
    date_part = s[:10]
    if len(date_part) != 10 or date_part[4] != '-' or date_part[7] != '-':
        return None
    try:
        y, mo, d = int(date_part[:4]), int(date_part[5:7]), int(date_part[8:10])
    except ValueError:
        return None

    if len(s) > 10 and ('T' in s[10:] or ' ' in s[10:]):
        try:
            ts = datetime.fromisoformat(s.replace('Z', '+00:00'))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            return ts
        except ValueError:
            return None

    if bound == 'from':
        return datetime(y, mo, d, 0, 0, 0, tzinfo=timezone.utc)
    return datetime(y, mo, d, 23, 59, 59, 999999, tzinfo=timezone.utc)


def _stmt_date_iso_sql(col: str) -> str:
    """Best-effort YYYY-MM-DD text for statement period overlap filters."""
    c = f"trim(COALESCE({col}, ''))"
    return f"""(
        CASE
            WHEN {c} = '' THEN ''
            WHEN {c} ~ '^\\d{{4}}-\\d{{1,2}}-\\d{{1,2}}' THEN
                to_char(to_date(substring({c} from 1 for 10), 'YYYY-MM-DD'), 'YYYY-MM-DD')
            WHEN {c} ~ '^\\d{{1,2}}[/.-]\\d{{1,2}}[/.-]\\d{{4}}$' THEN
                to_char(
                    to_date(REPLACE(REPLACE({c}, '-', '/'), '.', '/'), 'DD/MM/YYYY'),
                    'YYYY-MM-DD'
                )
            ELSE {c}
        END
    )"""


async def list_statements(
    company_id=None,
    firm_id=None,
    *,
    page: int = 1,
    page_size: int = 10,
    search=None,
    company=None,
    bank=None,
    account=None,
    status=None,
    period_from=None,
    period_to=None,
    completed_from=None,
    completed_to=None,
    tx_min=None,
    tx_max=None,
):
    """
    Paginated statement list (newest first).
    Returns ``{"items": [...], "total": int, "page": int, "page_size": int}``.
    """
    page = max(1, int(page))
    page_size = max(1, min(100, int(page_size)))
    offset = (page - 1) * page_size

    where_sql, params = _statements_list_scope(company_id, firm_id)
    if search and str(search).strip():
        q = f"%{str(search).strip().lower()}%"
        n = len(params) + 1
        where_sql += (
            f" AND (lower(s.bank_name) LIKE ${n}"
            f" OR lower(s.file_name) LIKE ${n}"
            f" OR lower(c.name) LIKE ${n}"
            f" OR lower(s.account_no) LIKE ${n})"
        )
        params.append(q)
    if company and str(company).strip():
        n = len(params) + 1
        where_sql += f" AND lower(c.name) LIKE ${n}"
        params.append(f"%{str(company).strip().lower()}%")
    if bank and str(bank).strip():
        n = len(params) + 1
        where_sql += f" AND lower(s.bank_name) LIKE ${n}"
        params.append(f"%{str(bank).strip().lower()}%")
    if account and str(account).strip():
        n = len(params) + 1
        where_sql += f" AND lower(s.account_no) LIKE ${n}"
        params.append(f"%{str(account).strip().lower()}%")
    if status and str(status).strip():
        n = len(params) + 1
        where_sql += f" AND s.status = ${n}"
        params.append(str(status).strip())
    if period_from and str(period_from).strip():
        n = len(params) + 1
        from_iso = _stmt_date_iso_sql("s.from_date")
        to_iso = _stmt_date_iso_sql("s.to_date")
        where_sql += (
            f" AND ({to_iso} = '' OR {to_iso} >= ${n})"
        )
        params.append(str(period_from).strip())
    if period_to and str(period_to).strip():
        n = len(params) + 1
        from_iso = _stmt_date_iso_sql("s.from_date")
        where_sql += (
            f" AND ({from_iso} = '' OR {from_iso} <= ${n})"
        )
        params.append(str(period_to).strip())
    if completed_from and str(completed_from).strip():
        ts = _normalize_completed_bound(str(completed_from).strip(), 'from')
        if ts is not None:
            n = len(params) + 1
            where_sql += f" AND s.completed_at >= ${n}"
            params.append(ts)
    if completed_to and str(completed_to).strip():
        ts = _normalize_completed_bound(str(completed_to).strip(), 'to')
        if ts is not None:
            n = len(params) + 1
            where_sql += f" AND s.completed_at <= ${n}"
            params.append(ts)
    if tx_min is not None:
        try:
            tx_min_n = int(tx_min)
            if tx_min_n >= 0:
                n = len(params) + 1
                where_sql += f" AND s.total >= ${n}"
                params.append(tx_min_n)
        except (TypeError, ValueError):
            pass
    if tx_max is not None:
        try:
            tx_max_n = int(tx_max)
            if tx_max_n >= 0:
                n = len(params) + 1
                where_sql += f" AND s.total <= ${n}"
                params.append(tx_max_n)
        except (TypeError, ValueError):
            pass
    base = f"""FROM statements s JOIN companies c ON s.company_id = c.id
               WHERE {where_sql} AND s.deleted_at IS NULL AND c.deleted_at IS NULL"""

    pool = await _get_pool()
    async with pool.acquire() as conn:
        total = await conn.fetchval(f"SELECT COUNT(*) {base}", *params)
        n = len(params)
        lim_sql = (
            f"SELECT {_STATEMENT_SELECT_LIST_SQL}, c.name AS company_name, c.code AS company_code "
            f"{base} ORDER BY s.created_at DESC LIMIT ${n + 1} OFFSET ${n + 2}"
        )
        rows = await conn.fetch(lim_sql, *params, page_size, offset)

    rows_out = rows_to_list(rows)
    return {
        "items": rows_out,
        "total": int(total or 0),
        "page": page,
        "page_size": page_size,
    }


def _transaction_insert_tuple(stmt_id: int, company_id: int, firm_id, tx: dict, line_sort: float) -> tuple:
    amount = Decimal(str(tx.get("Amount") or 0))
    suggested_type = tx.get("Suggested_VoucherType")

    # Money direction is the ground truth for debit/credit. Prefer the explicit
    # Type (Withdrawal/Deposit); fall back to the legacy voucher-type encoding.
    kind = (tx.get("Type") or "").strip()
    if kind == "Deposit":
        direction = "Deposit"
    elif kind == "Withdrawal":
        direction = "Withdrawal"
    elif suggested_type in ("Receipt", "Contra Deposit"):
        direction = "Deposit"
    else:
        direction = "Withdrawal"

    # Fold legacy split-contra values into the standard Tally 'Contra' type.
    if suggested_type in ("Contra Deposit", "Contra Withdrawal"):
        suggested_type = "Contra"
    if suggested_type in ("Payment", "Receipt", "Contra", "Journal", "Sales", "Purchase"):
        tx_type = suggested_type
    else:
        tx_type = "Receipt" if direction == "Deposit" else "Payment"

    ledger = tx.get("_matched_ledger") or ""
    clean_entity = tx.get("Clean_Entity_Name") or ""
    math_corrected = 1 if int(tx.get("Math_Corrected") or 0) else 0
    original_amount = tx.get("Original_Amount")
    original_amount = None if original_amount is None else Decimal(str(original_amount))
    math_mismatch_flag = 1 if int(tx.get("Math_Mismatch_Flag") or 0) else 0

    pdf_page = tx.get("pdf_page")
    if pdf_page is not None:
        try:
            pdf_page = int(pdf_page)
        except (TypeError, ValueError):
            pdf_page = None

    return (
        stmt_id,
        company_id,
        firm_id,
        tx.get("Date"),
        tx.get("Description"),
        tx.get("Reference_Number"),
        tx_type,
        direction,
        amount,
        None if tx.get("Balance") is None else Decimal(str(tx['Balance'])),
        ledger,
        clean_entity,
        math_corrected,
        original_amount,
        math_mismatch_flag,
        pdf_page,
        line_sort,
        json.dumps({k:tx[k] for k in ('source_id','source_rects','source_blank_fields','source_order','source_reversal','source_sheet','source_row') if k in tx}, default=str),
    )


_INSERT_TX_SQL = """INSERT INTO transactions(
       statement_id, company_id, firm_id, tx_date, narration, cheque_no,
       tx_type, direction, amount, balance, ledger, clean_entity,
       math_corrected, original_amount, math_mismatch_flag, pdf_page, line_sort, source_evidence)
   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18::jsonb)"""


async def _renormalize_line_sort_stmt(conn, stmt_id: int) -> None:
    ids = await conn.fetch(
        "SELECT id FROM transactions WHERE statement_id = $1 ORDER BY line_sort ASC NULLS LAST, id ASC",
        stmt_id,
    )
    if not ids:
        return
    await conn.executemany(
        "UPDATE transactions SET line_sort = $1 WHERE id = $2",
        [
            (float((i + 1) * 1000.0), row["id"])
            for i, row in enumerate(ids)
        ],
    )


async def _insert_transactions_for_statement(conn, stmt_id: int, company_id: int, transactions: list) -> None:
    if not transactions:
        return
    firm_row = await conn.fetchrow("SELECT firm_id FROM companies WHERE id = $1 AND deleted_at IS NULL", company_id)
    firm_id = firm_row["firm_id"] if firm_row else None
    statement = await conn.fetchrow('SELECT * FROM statements WHERE id=$1', stmt_id)
    rows = [
        _transaction_insert_tuple(stmt_id, company_id, firm_id, tx, float((i + 1) * 1000.0))
        for i, tx in enumerate(transactions)
    ]
    canonical = [dict(zip(('tx_date','narration','cheque_no','tx_type','direction','amount','balance'), row[3:10])) for row in rows]
    await entitlements.consume(conn, firm_id, entitlements.bank_row_keys(company_id, statement['bank_name'], statement['account_no'], canonical))
    await conn.executemany(_INSERT_TX_SQL, rows)
    from accounting.extraction_review import object_value, refresh
    report = object_value(statement['validation_report_json'])
    if report.get('review'):
        saved = [dict(r) for r in await conn.fetch('SELECT id,source_evidence FROM transactions WHERE statement_id=$1',stmt_id)]
        refresh(report,saved)
        await conn.execute('UPDATE statements SET validation_report_json=$2 WHERE id=$1',stmt_id,json.dumps(report,default=str))


def _validation_extracted_computed(validation_report: dict) -> tuple[dict, dict]:
    validation_report = validation_report or {}
    extracted = (
        validation_report.get("extracted_summary", {})
        if isinstance(validation_report, dict)
        else {}
    )
    computed = (
        validation_report.get("computed_summary", {})
        if isinstance(validation_report, dict)
        else {}
    )
    def numeric_values(values):
        return {key: None if value is None else Decimal(str(value))
                for key, value in values.items() if key in ('total_debits', 'total_credits', 'closing_balance')}
    return numeric_values(extracted), numeric_values(computed)


async def create_statement(
    company_id,
    bank_name,
    account_no,
    from_date,
    to_date,
    file_name,
    raw_json,
    transactions,
    validation_report=None,
    *,
    ocr_page_count: int = 0,
    genai_prompt_tokens: int = 0,
    genai_output_tokens: int = 0,
    genai_thinking_tokens: int = 0,
    odl_layout: dict | None = None,
):
    pool = await _get_pool()
    total = len(transactions)
    validation_report = validation_report or {}
    extracted, computed = _validation_extracted_computed(validation_report)
    layout_blob = json.dumps(odl_layout) if isinstance(odl_layout, dict) else None

    async with entitlements.connection(pool) as conn:
        async with conn.transaction():
            firm_id = await conn.fetchval('SELECT firm_id FROM companies WHERE id=$1', company_id)
            await entitlements.lock(conn, firm_id)
            dedup = compute_statement_dedup_hash(company_id, bank_name, account_no, from_date, to_date)
            duplicate = await conn.fetchval("SELECT id FROM statements WHERE dedup_hash=$1 AND status='complete' ORDER BY id LIMIT 1", dedup)
            stmt_id = await conn.fetchval(
                """INSERT INTO statements(
                       company_id, bank_name, account_no, from_date, to_date, file_name,
                       status, total, pending, raw_json,
                       validation_status, validation_report_json,
                       extracted_total_debits, extracted_total_credits, extracted_closing_balance,
                       computed_total_debits, computed_total_credits, computed_closing_balance,
                       ocr_page_count, genai_prompt_tokens, genai_output_tokens, genai_thinking_tokens,
                       job_progress, job_stage, odl_layout_json, completed_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22,$23,$24,$25,NOW())
                   RETURNING id""",
                company_id,
                bank_name,
                account_no,
                from_date,
                to_date,
                file_name,
                "complete",
                total,
                total,
                json.dumps(raw_json, default=str),
                validation_report.get("status", ""),
                json.dumps(validation_report, default=str),
                extracted.get("total_debits"),
                extracted.get("total_credits"),
                extracted.get("closing_balance"),
                computed.get("total_debits"),
                computed.get("total_credits"),
                computed.get("closing_balance"),
                ocr_page_count,
                genai_prompt_tokens,
                genai_output_tokens,
                genai_thinking_tokens,
                100,
                "",
                layout_blob,
            )
            await conn.execute('UPDATE statements SET dedup_hash=$2,duplicate_of=$3,original_extraction_json=$4::jsonb WHERE id=$1', stmt_id, dedup, duplicate, json.dumps(raw_json,default=str))
            await _insert_transactions_for_statement(conn, stmt_id, company_id, transactions)

    return {"id": stmt_id, "total": total, "duplicate_of": duplicate,
            "extraction_status":validation_report.get("review",{}).get("completeness","unknown"),
            "review_required":not validation_report.get("review",{}).get("permission_to_post",False)}


def compute_statement_dedup_hash(
    company_id, bank_name: str, account_no: str, from_date: str, to_date: str
) -> str:
    """Stable per-firm fingerprint of a bank statement. Last 4 of account_no only so
    masked statements (****1234) match unmasked ones with the same suffix."""
    acct_digits = "".join(ch for ch in (account_no or "") if ch.isdigit())
    acct4 = acct_digits[-4:] if acct_digits else ""
    raw = "|".join([
        str(company_id or ""),
        (bank_name or "").strip().lower(),
        acct4,
        (from_date or "").strip(),
        (to_date or "").strip(),
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


async def get_statement_by_id_for_firm(stmt_id: int, firm_id: int):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT s.* FROM statements s
               INNER JOIN companies c ON c.id = s.company_id
               WHERE s.id = $1 AND c.firm_id = $2 AND s.deleted_at IS NULL AND c.deleted_at IS NULL""",
            stmt_id,
            firm_id,
        )
        return row_to_dict(row)


_STATEMENT_SELECT_STATUS_SQL = (
    "s.id, s.file_name, s.status, s.total, s.job_progress, s.job_stage, "
    "s.validation_report_json, s.raw_json, s.duplicate_of"
)


async def get_statement_processing_status_for_firm(stmt_id: int, firm_id: int):
    """Slim row for processing-status polling (omits odl_layout_json and other large blobs)."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""SELECT {_STATEMENT_SELECT_STATUS_SQL}
               FROM statements s
               INNER JOIN companies c ON c.id = s.company_id
               WHERE s.id = $1 AND c.firm_id = $2 AND s.deleted_at IS NULL AND c.deleted_at IS NULL""",
            stmt_id,
            firm_id,
        )
        return row_to_dict(row)


async def get_statement_by_id_with_company(stmt_id: int, firm_id: int):
    """One statement row for UI (slim columns; no raw_json / odl_layout_json)."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""SELECT {_STATEMENT_SELECT_DETAIL_SQL}, c.name AS company_name, c.code AS company_code, c.tally_company_name
               FROM statements s
               INNER JOIN companies c ON c.id = s.company_id
               WHERE s.id = $1 AND c.firm_id = $2 AND s.deleted_at IS NULL AND c.deleted_at IS NULL""",
            stmt_id,
            firm_id,
        )
        return row_to_dict(row)


async def delete_statement(stmt_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.fetchrow('SELECT id FROM statements WHERE id=$1 FOR UPDATE', stmt_id)
            rows = await conn.fetch('''SELECT tally_synced,tally_pushed_at,posting_batch_id
                FROM transactions WHERE statement_id=$1 ORDER BY id FOR UPDATE''', stmt_id)
            if any(row['posting_batch_id'] for row in rows):
                raise ValueError('Posting is awaiting confirmation. Check the recorded result before deleting this statement.')
            if any(row['tally_synced'] or row['tally_pushed_at'] for row in rows):
                raise ValueError('Statements with posted entries cannot be deleted. Keep the source and record corrections in Tally.')
            await conn.execute("UPDATE statements SET deleted_at=NOW() WHERE id=$1", stmt_id)
    return {"ok": True}


# Transactions
async def get_transactions(stmt_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM transactions WHERE statement_id = $1 ORDER BY line_sort ASC NULLS LAST, id ASC",
            stmt_id,
        )
        return rows_to_list(rows)


async def insert_manual_transaction(stmt_id: int, after_tx_id: int | None = None, *,
                                    values: dict | None = None, user_id: int | None = None,
                                    expected_firm_id: int | None = None, request_key: str | None = None) -> dict | None:
    """Insert submitted values and their audit record atomically; legacy callers may omit values."""
    from accounting.bank_review import normalize_changes, invalidate_validation

    changes = normalize_changes(values)
    if changes.get('is_saved') == 1:
        raise ValueError('Add the transaction and recheck balances before verification')
    fingerprint = None
    accepted_fingerprints = set()
    if request_key is not None:
        if values is None:
            raise ValueError('A manual request key requires transaction values')
        request_key = entitlements.key(request_key)
        fingerprint = entitlements.digest({'values': changes, 'after_tx_id': after_tx_id})
        accepted_fingerprints.add(fingerprint)
        # Accept retries of pre-NUMERIC requests only if converting their values
        # back to the former representation loses no decimal digits.
        old_values = {key: float(value) if isinstance(value, Decimal) else value for key, value in changes.items()}
        if all(not isinstance(value, Decimal) or Decimal(str(old_values[key])) == value for key, value in changes.items()):
            accepted_fingerprints.add(entitlements.digest({'values': old_values, 'after_tx_id': after_tx_id}))
    entry = {'tx_date': '', 'narration': '', 'cheque_no': '', 'tx_type': 'Payment',
             'direction': 'Withdrawal', 'amount': 0.0, 'balance': None, 'ledger': '', **changes}
    pool = await _get_pool()
    async with entitlements.connection(pool) as conn:
        async with conn.transaction():
            owner = await conn.fetchval('SELECT c.firm_id FROM statements s JOIN companies c ON c.id=s.company_id WHERE s.id=$1', stmt_id)
            if owner is None or (expected_firm_id is not None and owner != expected_firm_id):
                raise ValueError('Statement not available in your firm')
            if user_id is not None:
                await entitlements.authorize(conn, owner, user_id)
            else:
                await entitlements.lock(conn, owner)
            st = await conn.fetchrow("SELECT company_id FROM statements WHERE id = $1 FOR UPDATE", stmt_id)
            if not st:
                return None
            company_id = st["company_id"]
            firm_row = await conn.fetchrow("SELECT firm_id FROM companies WHERE id = $1 AND deleted_at IS NULL", company_id)
            firm_id = firm_row["firm_id"] if firm_row else None
            if expected_firm_id is not None and firm_id != expected_firm_id:
                raise ValueError('This statement is not available in your firm')
            if request_key is not None:
                previous = await conn.fetchrow('''SELECT t.*,
                    1+(SELECT COUNT(*) FROM transactions earlier WHERE earlier.statement_id=t.statement_id
                        AND (earlier.line_sort<t.line_sort OR (earlier.line_sort=t.line_sort AND earlier.id<t.id))) AS sl_no
                    FROM transactions t WHERE statement_id=$1 AND manual_request_key=$2''', stmt_id, request_key)
                if previous:
                    if previous['manual_request_fingerprint'] not in accepted_fingerprints:
                        raise entitlements.IdempotencyConflict('This manual transaction request was already used for different values. Reload the statement.')
                    return row_to_dict(previous)
            if await conn.fetchval('SELECT EXISTS(SELECT 1 FROM transactions WHERE statement_id=$1 AND posting_batch_id IS NOT NULL)', stmt_id):
                raise ValueError('Check the pending posting result before adding transactions to this statement.')

            new_sort: float
            if after_tx_id is None:
                mx = await conn.fetchval(
                    "SELECT MAX(line_sort) FROM transactions WHERE statement_id = $1",
                    stmt_id,
                )
                new_sort = float(mx or 0.0) + 1000.0
            else:
                anchor = await conn.fetchrow(
                    "SELECT id, line_sort FROM transactions WHERE id = $1 AND statement_id = $2",
                    after_tx_id,
                    stmt_id,
                )
                if not anchor:
                    raise ValueError("after_tx_id is not a row on this statement")
                prev_sort = float(anchor["line_sort"]) if anchor["line_sort"] is not None else float(anchor["id"])
                nxt = await conn.fetchrow(
                    """SELECT line_sort FROM transactions WHERE statement_id = $1
                       AND (line_sort > $2 OR (line_sort = $2 AND id > $3))
                       ORDER BY line_sort ASC NULLS LAST, id ASC LIMIT 1""",
                    stmt_id,
                    prev_sort,
                    after_tx_id,
                )
                if nxt is None or nxt["line_sort"] is None:
                    new_sort = prev_sort + 1000.0
                else:
                    next_sort = float(nxt["line_sort"])
                    new_sort = (prev_sort + next_sort) / 2.0
                    if next_sort - prev_sort < 1e-9:
                        await _renormalize_line_sort_stmt(conn, stmt_id)
                        anchor = await conn.fetchrow(
                            "SELECT id, line_sort FROM transactions WHERE id = $1 AND statement_id = $2",
                            after_tx_id,
                            stmt_id,
                        )
                        prev_sort = float(anchor["line_sort"]) if anchor["line_sort"] is not None else float(anchor["id"])
                        nxt = await conn.fetchrow(
                            """SELECT line_sort, id FROM transactions WHERE statement_id = $1
                               AND (line_sort > $2 OR (line_sort = $2 AND id > $3))
                               ORDER BY line_sort ASC NULLS LAST, id ASC LIMIT 1""",
                            stmt_id,
                            prev_sort,
                            after_tx_id,
                        )
                        if nxt is None or nxt["line_sort"] is None:
                            new_sort = prev_sort + 1000.0
                        else:
                            new_sort = (prev_sort + float(nxt["line_sort"])) / 2.0

            if not request_key:
                raise ValueError('Idempotency key required for manual rows')
            identity = entitlements.digest(['manual-bank', stmt_id, request_key])
            old_fingerprint = await conn.fetchval("SELECT details->>'fingerprint' FROM billing_audit WHERE firm_id=$1 AND action='manual_bank_request' AND reference=$2", firm_id, identity)
            if old_fingerprint and old_fingerprint not in accepted_fingerprints:
                raise entitlements.IdempotencyConflict('Idempotency key was used with different input')
            await entitlements.consume(conn, firm_id, [identity])
            if not old_fingerprint:
                await conn.execute("INSERT INTO billing_audit(firm_id,action,reference,details) VALUES($1,'manual_bank_request',$2,$3::jsonb)", firm_id, identity, json.dumps({'fingerprint': fingerprint}))
            new = await conn.fetchrow(
                """INSERT INTO transactions(
                       statement_id, company_id, firm_id, tx_date, narration, cheque_no,
                       tx_type, direction, amount, balance, ledger, clean_entity,
                       math_corrected, original_amount, math_mismatch_flag, pdf_page, line_sort,
                       manual_request_key,manual_request_fingerprint)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)
                   RETURNING *""",
                stmt_id,
                company_id,
                firm_id,
                entry['tx_date'],
                entry['narration'],
                entry['cheque_no'],
                entry['tx_type'],
                entry['direction'],
                entry['amount'],
                entry['balance'],
                entry['ledger'],
                "",
                0,
                None,
                1 if values is not None else 0,
                None,
                new_sort,
                request_key,
                fingerprint,
            )
            if user_id is not None and firm_id is not None:
                await conn.execute('''INSERT INTO bank_review_events
                    (firm_id,user_id,statement_id,transaction_id,action,details)
                    VALUES($1,$2,$3,$4,'created',$5::jsonb)''',
                    firm_id, user_id, stmt_id, new['id'], json.dumps({'values': changes}, default=str))
            await conn.execute(
                """UPDATE statements SET
                       total = (SELECT COUNT(*) FROM transactions WHERE statement_id = $1),
                       saved = (SELECT COUNT(*) FROM transactions WHERE statement_id = $1 AND is_saved = 1),
                       pending = (SELECT COUNT(*) FROM transactions WHERE statement_id = $1 AND is_saved = 0)
                   WHERE id = $1""",
                stmt_id,
            )
            new_id = new["id"]
            await invalidate_validation(conn, [stmt_id])
            from accounting.extraction_review import object_value, invalidate, save_review
            saved_report = object_value(await conn.fetchval('SELECT validation_report_json FROM statements WHERE id=$1',stmt_id))
            invalidate(saved_report, [], ['amount'])
            saved_report['status'] = 'STALE'
            await save_review(conn,stmt_id,saved_report)
            sl_no = await conn.fetchval(
                """SELECT 1 + COUNT(*) FROM transactions WHERE statement_id = $1 AND (
                       line_sort < $2 OR (line_sort = $2 AND id < $3)
                   )""",
                stmt_id,
                new_sort,
                new_id,
            )
    d = row_to_dict(new)
    d["sl_no"] = int(sl_no) if sl_no is not None else 1
    return d


async def apply_statement_revalidation(
    stmt_id: int,
    *,
    bank_name: str,
    account_no: str,
    from_date: str,
    to_date: str,
    raw_json: dict,
    validation_report: dict,
    tx_updates: list[dict],
    expected_snapshot: dict,
    audit_details: dict | None = None,
    firm_id: int | None = None,
    user_id: int | None = None,
) -> dict:
    """Persist statement header + validation report + row-level math corrections."""
    pool = await _get_pool()
    validation_report = validation_report or {}
    extracted, computed = _validation_extracted_computed(validation_report)
    changed_rows = []
    from accounting.bank_review import statement_snapshot

    async with pool.acquire() as conn:
        async with conn.transaction():
            current = await conn.fetchrow('SELECT * FROM statements WHERE id=$1 FOR UPDATE', stmt_id)
            if current is None or statement_snapshot(current) != expected_snapshot:
                raise ValueError('Statement details changed during validation. Reload and recheck balances.')
            locked = await conn.fetch('SELECT id,revision,posting_batch_id FROM transactions WHERE statement_id=$1 ORDER BY id FOR UPDATE', stmt_id)
            if any(row['posting_batch_id'] for row in locked):
                raise ValueError('Check the pending posting result before revalidating this statement.')
            expected = {row['id']: row['revision'] for row in tx_updates}
            if {row['id']: row['revision'] for row in locked} != expected:
                raise ValueError('Transactions changed during validation. Recheck balances again.')
            await conn.execute(
                """UPDATE statements SET
                       bank_name = $2,
                       account_no = $3,
                       from_date = $4,
                       to_date = $5,
                       raw_json = $6,
                       validation_status = $7,
                       validation_report_json = $8,
                       extracted_total_debits = $9,
                       extracted_total_credits = $10,
                       extracted_closing_balance = $11,
                       computed_total_debits = $12,
                       computed_total_credits = $13,
                       computed_closing_balance = $14, review_revision=review_revision+1
                   WHERE id = $1""",
                stmt_id,
                bank_name,
                account_no,
                from_date,
                to_date,
                json.dumps(raw_json or {}, default=str),
                validation_report.get("status", ""),
                json.dumps(validation_report, default=str),
                extracted.get("total_debits"),
                extracted.get("total_credits"),
                extracted.get("closing_balance"),
                computed.get("total_debits"),
                computed.get("total_credits"),
                computed.get("closing_balance"),
            )

            if tx_updates:
                from accounting.bank_review import sync_math_flags
                changed_rows = await sync_math_flags(conn,stmt_id,tx_updates)

            await conn.execute("""UPDATE statements SET
                saved=(SELECT COUNT(*) FROM transactions WHERE statement_id=$1 AND is_saved=1),
                pending=(SELECT COUNT(*) FROM transactions WHERE statement_id=$1 AND COALESCE(is_saved,0)=0)
                WHERE id=$1""", stmt_id)
            if changed_rows and firm_id is not None and user_id is not None:
                await conn.execute("""INSERT INTO bank_review_events(firm_id,user_id,statement_id,transaction_id,action,details)
                    SELECT $1,$2,$3,u.id,'revalidated',jsonb_build_object('math_mismatch_flag',u.flag,'revision',u.revision)
                    FROM unnest($4::int[],$5::int[],$6::int[]) AS u(id,flag,revision)""", firm_id,user_id,stmt_id,
                    [row['id'] for row in changed_rows], [row['math_mismatch_flag'] for row in changed_rows],
                    [row['revision'] for row in changed_rows])
            if audit_details and firm_id is not None and user_id is not None:
                await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,transaction_id,action,details)
                    VALUES($1,$2,$3,NULL,'summary_updated',$4::jsonb)''',
                    firm_id, user_id, stmt_id, json.dumps(audit_details, default=str))

    return {"updated": len(tx_updates), "status": validation_report.get("status", ""), "review_revision":current["review_revision"]+1,
            "revisions": {row['id']: row['revision'] for row in changed_rows}}




async def _dashboard_fetchval(sql: str, *params):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(sql, *params)


async def _dashboard_fetch(sql: str, *params):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(sql, *params)


# Dashboard stats
async def get_dashboard_stats(firm_id: int | None = None):
    if firm_id is not None:
        scope_join = "JOIN companies c ON s.company_id = c.id"
        scope_where = "c.firm_id = $1"
        tx_scope = "JOIN companies c ON t.company_id = c.id WHERE c.firm_id = $1"
        p = [firm_id]

        (
            statements_all,
            statements_month,
            tx_total,
            tx_pushed,
            tx_verified,
            tx_pending,
            banking_success,
            recent_rows,
            month_rows,
        ) = await asyncio.gather(
            _dashboard_fetchval(f"SELECT COUNT(*) FROM statements s {scope_join} WHERE {scope_where}", *p),
            _dashboard_fetchval(
                f"""SELECT COUNT(*) FROM statements s {scope_join}
                    WHERE {scope_where} AND s.created_at >= date_trunc('month', NOW())""",
                *p,
            ),
            _dashboard_fetchval(f"SELECT COUNT(*) FROM transactions t {tx_scope}", *p),
            _dashboard_fetchval(f"SELECT COUNT(*) FROM transactions t {tx_scope} AND t.tally_synced = 1", *p),
            _dashboard_fetchval(f"SELECT COUNT(*) FROM transactions t {tx_scope} AND t.is_saved = 1", *p),
            _dashboard_fetchval(f"SELECT COUNT(*) FROM transactions t {tx_scope} AND t.is_saved = 0", *p),
            _dashboard_fetchval(
                f"SELECT COUNT(*) FROM statements s {scope_join} WHERE {scope_where} AND s.status = 'complete'",
                *p,
            ),
            _dashboard_fetch(
                f"""SELECT s.id, s.file_name, s.status, s.total, s.created_at,
                           c.name AS company_name, s.bank_name
                    FROM statements s {scope_join}
                    WHERE {scope_where}
                    ORDER BY s.created_at DESC LIMIT 5""",
                *p,
            ),
            _dashboard_fetch(
                f"""SELECT TO_CHAR(t.created_at, 'Mon') AS month, COUNT(*)::bigint AS cnt
                    FROM transactions t {tx_scope}
                    GROUP BY TO_CHAR(t.created_at, 'Mon'), date_trunc('month', t.created_at)
                    ORDER BY date_trunc('month', t.created_at) DESC
                    LIMIT 6""",
                *p,
            ),
        )
    else:
        (
            statements_all,
            statements_month,
            tx_total,
            tx_pushed,
            tx_verified,
            tx_pending,
            banking_success,
            recent_rows,
            month_rows,
        ) = await asyncio.gather(
            _dashboard_fetchval("SELECT COUNT(*) FROM statements"),
            _dashboard_fetchval(
                "SELECT COUNT(*) FROM statements WHERE created_at >= date_trunc('month', NOW())"
            ),
            _dashboard_fetchval("SELECT COUNT(*) FROM transactions"),
            _dashboard_fetchval("SELECT COUNT(*) FROM transactions WHERE tally_synced = 1"),
            _dashboard_fetchval("SELECT COUNT(*) FROM transactions WHERE is_saved = 1"),
            _dashboard_fetchval("SELECT COUNT(*) FROM transactions WHERE is_saved = 0"),
            _dashboard_fetchval("SELECT COUNT(*) FROM statements WHERE status = 'complete'"),
            _dashboard_fetch(
                """SELECT s.id, s.file_name, s.status, s.total, s.created_at,
                          c.name AS company_name, s.bank_name
                   FROM statements s
                   LEFT JOIN companies c ON s.company_id = c.id
                   ORDER BY s.created_at DESC LIMIT 5"""
            ),
            _dashboard_fetch(
                """SELECT TO_CHAR(created_at, 'Mon') AS month, COUNT(*)::bigint AS cnt
                   FROM transactions
                   GROUP BY TO_CHAR(created_at, 'Mon'), date_trunc('month', created_at)
                   ORDER BY date_trunc('month', created_at) DESC
                   LIMIT 6"""
            ),
        )

    accuracy = round(100.0 * tx_verified / tx_pushed, 1) if tx_pushed else None
    recent_activity = [
        {
            "id": r["id"],
            "file_name": r.get("file_name") or "",
            "status": r.get("status") or "",
            "total": int(r.get("total") or 0),
            "company_name": r.get("company_name") or "",
            "bank_name": r.get("bank_name") or "",
            "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
        }
        for r in recent_rows
    ]

    return {
        "statements_all_time": int(statements_all or 0),
        "statements_this_month": int(statements_month or 0),
        "transactions_extracted": int(tx_total or 0),
        "transactions_pushed": int(tx_pushed or 0),
        "transactions_pending": int(tx_pending or 0),
        "accuracy_rate": accuracy,
        "recent_activity": recent_activity,
        "banking": {
            "processing": int(statements_all or 0),
            "pending": int(tx_pending or 0),
            "success": int(banking_success or 0),
        },
        "total_transactions": int(tx_total or 0),
        "monthly_data": [{"month": r["month"], "count": int(r["cnt"])} for r in month_rows],
    }


# Tally
async def get_tally_config(firm_id: int):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM firm_tally_config WHERE firm_id=$1", firm_id)
        return row_to_dict(row) if row else {
            'firm_id': firm_id, 'host': 'localhost', 'port': 9000, 'connected': 0,
            'last_sync': None, 'last_ping_ms': None, 'last_ping_at': None,
            'bridge_url': None, 'companies_seen': 0,
        }


async def update_tally_config(firm_id: int, host, port, connected):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO firm_tally_config(firm_id,host,port,connected) VALUES($1,$2,$3,$4)
                ON CONFLICT(firm_id) DO UPDATE SET host=$2,port=$3,connected=$4""",
            firm_id,
            host,
            port,
            connected,
        )
    return {"ok": True}


async def mark_tally_sync(stmt_id, remote_ids: Optional[dict] = None):
    """Mark verified rows as synced. ``remote_ids`` is an optional ``{tx_id: remote_id}``
    mapping written to ``transactions.tally_remote_id`` so future re-pushes can be
    detected (and a future iteration can switch them to ACTION="Alter")."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            if remote_ids:
                tx_ids: list[int] = []
                rids: list[str] = []
                for tx_id, rid in remote_ids.items():
                    try:
                        tx_ids.append(int(tx_id))
                        rids.append(str(rid))
                    except (TypeError, ValueError):
                        continue
                if tx_ids:
                    await conn.execute(
                        """
                        UPDATE transactions AS t
                        SET tally_remote_id = data.rid,
                            tally_pushed_at = NOW(),
                            tally_synced    = 1
                        FROM (SELECT UNNEST($1::int[]) AS id, UNNEST($2::text[]) AS rid) AS data
                        WHERE t.id = data.id AND t.statement_id = $3
                        """,
                        tx_ids,
                        rids,
                        stmt_id,
                    )
            synced_count = await conn.fetchval(
                "SELECT COUNT(*) FROM transactions WHERE statement_id = $1 AND tally_synced = 1",
                stmt_id,
            )
            await conn.execute(
                "UPDATE statements SET synced = $1 WHERE id = $2", synced_count, stmt_id
            )
            await conn.execute("UPDATE tally_config SET last_sync = NOW() WHERE id = 1")
    return {"synced": synced_count}


async def list_tally_push_history(stmt_id: int) -> list:
    """Compact push-history view used by the Review UI: only rows that were actually pushed."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, tx_date, narration, tx_type, ledger, amount,
                   tally_remote_id, tally_pushed_at
            FROM transactions
            WHERE statement_id = $1 AND tally_pushed_at IS NOT NULL
            ORDER BY tally_pushed_at DESC, id ASC
            """,
            stmt_id,
        )
        return rows_to_list(rows)


# Ledger Master




async def upsert_entity_ledger_mapping(company_id: int, entity_name: str, ledger_name: str) -> None:
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO entity_ledger_mapping (company_id, entity_name, ledger_name, match_count, last_used)
            VALUES ($1, $2, $3, 1, NOW())
            ON CONFLICT (company_id, entity_name)
            DO UPDATE SET ledger_name = EXCLUDED.ledger_name,
                          match_count = entity_ledger_mapping.match_count + 1,
                          last_used = NOW()
            """,
            company_id,
            entity_name,
            ledger_name,
        )


async def list_entity_ledger_mappings(company_id: int) -> list:
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, entity_name, ledger_name,
                      COALESCE(match_count, 1) AS match_count,
                      last_used
               FROM entity_ledger_mapping
               WHERE company_id = $1
               ORDER BY last_used DESC NULLS LAST, entity_name""",
            company_id,
        )
        return rows_to_list(rows)


async def delete_entity_ledger_mapping(company_id: int, entity_name: str) -> bool:
    pool = await _get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute(
            "DELETE FROM entity_ledger_mapping WHERE company_id = $1 AND entity_name = $2",
            company_id,
            entity_name,
        )
        return res.endswith("1")


async def update_entity_ledger_mapping(company_id: int, entity_name: str, ledger_name: str) -> bool:
    pool = await _get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute(
            """UPDATE entity_ledger_mapping
               SET ledger_name = $3, last_used = NOW()
               WHERE company_id = $1 AND entity_name = $2""",
            company_id,
            entity_name,
            ledger_name,
        )
        return res.endswith("1")


# ── Purchase import (GSTR-2A/2B) ─────────────────────────────────────────────


# ── Tally masters cache (Companies / Ledgers / Groups / Voucher Types) ───────
# Single source of truth: the bridge fetches from Tally → frontend forwards →
# we upsert here. Reads are scoped to the caller's firm so different firms in the
# same multi-tenant deployment never see each other's CA-defined ledger names.

_TALLY_MASTER_TYPES = {
    "company",
    "ledger",
    "group",
    "voucher_type",
    "stock_item",
    "stock_group",
    "unit",
    "godown",
    "cost_center",
    "cost_category",
}


async def upsert_tally_masters(
    firm_id: int,
    master_type: str,
    tally_company: str,
    items: list,
    *,
    replace: bool = True,
) -> dict:
    """Replace (default) or merge the cached masters of a given type for a firm + Tally company.

    items: list of dicts containing at least {'name'}, optionally 'parent' and 'metadata'.
    Returns counts: {'inserted', 'updated', 'deleted', 'kept'}.
    """
    if firm_id is None:
        raise ValueError("firm_id is required to upsert Tally masters")
    if master_type not in _TALLY_MASTER_TYPES:
        raise ValueError(f"Unknown Tally master_type: {master_type!r}")
    company = (tally_company or "").strip()

    cleaned: list[dict] = []
    seen: set[str] = set()
    for raw in items or []:
        name = str((raw or {}).get("name") or "").strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(
            {
                "name": name,
                "parent": str((raw or {}).get("parent") or "").strip(),
                "metadata": (raw or {}).get("metadata") or {},
            }
        )

    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetch(
                """
                SELECT name FROM tally_masters
                WHERE firm_id = $1 AND master_type = $2 AND tally_company = $3
                """,
                firm_id,
                master_type,
                company,
            )
            existing_names = {r["name"] for r in existing}

            inserted = 0
            updated = 0
            for item in cleaned:
                metadata_json = json.dumps(item["metadata"]) if item["metadata"] else "{}"
                result = await conn.execute(
                    """
                    INSERT INTO tally_masters
                        (firm_id, master_type, tally_company, name, parent, metadata, synced_at)
                    VALUES ($1, $2, $3, $4, $5, $6::jsonb, NOW())
                    ON CONFLICT (firm_id, master_type, tally_company, name)
                    DO UPDATE SET parent = EXCLUDED.parent,
                                  metadata = EXCLUDED.metadata,
                                  synced_at = NOW()
                    """,
                    firm_id,
                    master_type,
                    company,
                    item["name"],
                    item["parent"],
                    metadata_json,
                )
                if item["name"] in existing_names:
                    updated += 1
                else:
                    inserted += 1
                if not result:
                    continue

            deleted = 0
            kept = len(existing_names)
            # Never treat an **empty** sync as authoritative: ``new_names == ∅`` would mark
            # every existing row as stale and wipe the whole cache (e.g. bridge returned no
            # COMPANY nodes after an export-format change).
            if replace and cleaned:
                new_names = {item["name"] for item in cleaned}
                stale = list(existing_names - new_names)
                if stale:
                    await conn.execute(
                        """
                        DELETE FROM tally_masters
                        WHERE firm_id = $1 AND master_type = $2 AND tally_company = $3
                          AND name = ANY($4::text[])
                        """,
                        firm_id,
                        master_type,
                        company,
                        stale,
                    )
                    deleted = len(stale)
                kept = len(existing_names) - deleted

            return {
                "inserted": inserted,
                "updated": updated,
                "deleted": deleted,
                "kept": kept,
                "total": len(cleaned),
            }


async def list_tally_masters(
    firm_id: int,
    master_type: str,
    *,
    tally_company: Optional[str] = None,
) -> list:
    """List cached Tally masters for the firm. tally_company=None = any (companies live with '')."""
    if firm_id is None:
        return []
    if master_type not in _TALLY_MASTER_TYPES:
        raise ValueError(f"Unknown Tally master_type: {master_type!r}")
    pool = await _get_pool()
    async with pool.acquire() as conn:
        if tally_company is None:
            rows = await conn.fetch(
                """
                SELECT name, parent, tally_company, metadata, synced_at
                FROM tally_masters
                WHERE firm_id = $1 AND master_type = $2
                ORDER BY name
                """,
                firm_id,
                master_type,
            )
        else:
            rows = await conn.fetch(
                """
                SELECT name, parent, tally_company, metadata, synced_at
                FROM tally_masters
                WHERE firm_id = $1 AND master_type = $2 AND tally_company = $3
                ORDER BY name
                """,
                firm_id,
                master_type,
                (tally_company or "").strip(),
            )
        return rows_to_list(rows)


async def get_tally_masters_status(firm_id: int) -> dict:
    """Per-master-type sync summary used by the Bridge dialog 'last synced' indicator."""
    if firm_id is None:
        return {"by_type": {}, "by_company": {}}
    pool = await _get_pool()
    async with pool.acquire() as conn:
        type_rows = await conn.fetch(
            """
            SELECT master_type, COUNT(*) AS cnt, MAX(synced_at) AS last_synced
            FROM tally_masters
            WHERE firm_id = $1
            GROUP BY master_type
            """,
            firm_id,
        )
        company_rows = await conn.fetch(
            """
            SELECT tally_company,
                   COUNT(*) FILTER (WHERE master_type = 'ledger')         AS ledgers,
                   COUNT(*) FILTER (WHERE master_type = 'group')          AS groups,
                   COUNT(*) FILTER (WHERE master_type = 'voucher_type')   AS voucher_types,
                   COUNT(*) FILTER (WHERE master_type = 'stock_item')     AS stock_items,
                   COUNT(*) FILTER (WHERE master_type = 'stock_group')    AS stock_groups,
                   COUNT(*) FILTER (WHERE master_type = 'unit')           AS units,
                   COUNT(*) FILTER (WHERE master_type = 'godown')         AS godowns,
                   COUNT(*) FILTER (WHERE master_type = 'cost_center')    AS cost_centers,
                   COUNT(*) FILTER (WHERE master_type = 'cost_category')  AS cost_categories,
                   MAX(synced_at) AS last_synced
            FROM tally_masters
            WHERE firm_id = $1 AND tally_company <> ''
            GROUP BY tally_company
            ORDER BY tally_company
            """,
            firm_id,
        )
        return {
            "by_type": {
                r["master_type"]: {
                    "count": int(r["cnt"]),
                    "last_synced": r["last_synced"].isoformat() if r["last_synced"] else None,
                }
                for r in type_rows
            },
            "by_company": [
                {
                    "tally_company": r["tally_company"],
                    "ledgers": int(r["ledgers"] or 0),
                    "groups": int(r["groups"] or 0),
                    "voucher_types": int(r["voucher_types"] or 0),
                    "stock_items": int(r["stock_items"] or 0),
                    "stock_groups": int(r["stock_groups"] or 0),
                    "units": int(r["units"] or 0),
                    "godowns": int(r["godowns"] or 0),
                    "cost_centers": int(r["cost_centers"] or 0),
                    "cost_categories": int(r["cost_categories"] or 0),
                    "last_synced": r["last_synced"].isoformat() if r["last_synced"] else None,
                }
                for r in company_rows
            ],
        }


async def delete_tally_masters(
    firm_id: int,
    *,
    master_type: Optional[str] = None,
    tally_company: Optional[str] = None,
) -> int:
    """Drop cached masters (used when the user hits 'Reset cache' or removes a company)."""
    if firm_id is None:
        return 0
    pool = await _get_pool()
    async with pool.acquire() as conn:
        params: list = [firm_id]
        clauses = ["firm_id = $1"]
        if master_type is not None:
            if master_type not in _TALLY_MASTER_TYPES:
                raise ValueError(f"Unknown Tally master_type: {master_type!r}")
            params.append(master_type)
            clauses.append(f"master_type = ${len(params)}")
        if tally_company is not None:
            params.append((tally_company or "").strip())
            clauses.append(f"tally_company = ${len(params)}")
        sql = f"DELETE FROM tally_masters WHERE {' AND '.join(clauses)}"
        result = await conn.execute(sql, *params)
        try:
            return int(result.split(" ")[-1])
        except (ValueError, IndexError):
            return 0


# ── User Tally preferences (active company + auto-sync) ──────────────────────


async def get_user_tally_prefs(user_id: int) -> dict:
    """Return per-user Tally preferences. Safe for NULL rows."""
    if not user_id:
        return {"active_tally_company": None, "tally_auto_sync_minutes": 0}
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT active_tally_company, COALESCE(tally_auto_sync_minutes, 0) AS mins "
            "FROM users WHERE id = $1",
            user_id,
        )
        if not row:
            return {"active_tally_company": None, "tally_auto_sync_minutes": 0}
        return {
            "active_tally_company": row["active_tally_company"],
            "tally_auto_sync_minutes": int(row["mins"] or 0),
        }


async def set_user_tally_prefs(
    user_id: int,
    *,
    active_tally_company: Optional[str] = None,
    tally_auto_sync_minutes: Optional[int] = None,
) -> dict:
    """Patch-style updater for Tally prefs. Only non-None fields are written."""
    if not user_id:
        return {"ok": False, "error": "user_id required"}
    pool = await _get_pool()
    async with pool.acquire() as conn:
        if active_tally_company is not None:
            val = (active_tally_company or "").strip() or None
            await conn.execute(
                "UPDATE users SET active_tally_company = $1 WHERE id = $2", val, user_id
            )
        if tally_auto_sync_minutes is not None:
            mins = max(0, min(1440, int(tally_auto_sync_minutes)))
            await conn.execute(
                "UPDATE users SET tally_auto_sync_minutes = $1 WHERE id = $2", mins, user_id
            )
    return {"ok": True}


# ── Tally vouchers (day-book pull-in) ─────────────────────────────────────────


# ── Tally connect telemetry (real ping report from the browser) ──────────────


async def record_tally_connect(
    *,
    firm_id: int,
    bridge_url: Optional[str],
    tally_url: Optional[str],
    last_ping_ms: Optional[int],
    companies_seen: int,
    connected: int,
) -> dict:
    """Called by /api/tally/connect/report after the browser has successfully pinged the
    local bridge. Persists the telemetry so `/api/tally/status` reflects reality rather
    than the old simulated connect state."""
    pool = await _get_pool()
    host_val = ""
    port_val: int | None = None
    if tally_url:
        try:
            from urllib.parse import urlparse

            p = urlparse(tally_url if "://" in tally_url else f"http://{tally_url}")
            host_val = p.hostname or ""
            port_val = p.port
        except Exception:
            pass
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO firm_tally_config(firm_id,host,port,connected,last_sync,last_ping_ms,last_ping_at,bridge_url,companies_seen)
               VALUES($1,COALESCE(NULLIF($2,''),'localhost'),COALESCE($3,9000),$4,
                   CASE WHEN $4=1 THEN NOW() END,$5,NOW(),NULLIF($6,''),$7)
               ON CONFLICT(firm_id) DO UPDATE SET
                   host           = COALESCE(NULLIF($2, ''), firm_tally_config.host),
                   port           = COALESCE($3, firm_tally_config.port),
                   connected      = $4,
                   last_sync      = CASE WHEN $4 = 1 THEN NOW() ELSE firm_tally_config.last_sync END,
                   last_ping_ms   = $5,
                   last_ping_at   = NOW(),
                   bridge_url     = COALESCE(NULLIF($6, ''), firm_tally_config.bridge_url),
                   companies_seen = $7""",
            firm_id,
            host_val,
            port_val,
            int(connected),
            last_ping_ms,
            bridge_url or "",
            int(companies_seen or 0),
        )
    return {"ok": True}


# ── Billing / subscriptions ─────────────────────────────────────────────────────


def _parse_jsonb(val):
    if val is None:
        return {}
    if isinstance(val, str):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return {}
    if isinstance(val, dict):
        return val
    return {}


async def get_user_by_id(user_id: int):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            firm = await conn.fetchval('SELECT firm_id FROM users WHERE id=$1', user_id)
            if firm is not None:
                await entitlements.enforce_seats(conn, firm)
            row = await conn.fetchrow('SELECT id,first_name,last_name,email,role,firm_id,is_active,session_version,email_verified_at,identity_conflict,deleted_at FROM users WHERE id=$1', user_id)
            return row_to_dict(row) if row else None


async def list_subscription_plans():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, code, name, price_inr, price_usd, stripe_price_id, razorpay_plan_id, limits "
            "FROM subscription_plans ORDER BY id"
        )
        out = []
        for r in rows:
            d = row_to_dict(r)
            d["limits"] = _parse_jsonb(d.get("limits"))
            out.append(d)
        return out


async def get_subscription_plan(code: str):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, code, name, price_inr, price_usd, stripe_price_id, razorpay_plan_id, limits "
            "FROM subscription_plans WHERE code = $1",
            code,
        )
        if not row:
            return None
        d = row_to_dict(row)
        d["limits"] = _parse_jsonb(d.get("limits"))
        return d


async def get_firm_subscription(firm_id: int):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT id, firm_id, plan_code, status, provider,
                      external_subscription_id, external_customer_id,
                      current_period_end, created_at, updated_at
               FROM firm_subscriptions WHERE firm_id = $1""",
            firm_id,
        )
        return row_to_dict(row) if row else None


async def list_subscription_addons():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, code, name, price_inr, bonus_amount, stripe_price_id, eligible_plans, active
            FROM subscription_addons
            WHERE active = TRUE
            ORDER BY id
            """
        )
        return [row_to_dict(r) for r in rows]


async def get_subscription_addon(code: str):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, code, name, price_inr, bonus_amount, stripe_price_id, eligible_plans, active
            FROM subscription_addons
            WHERE code = $1 AND active = TRUE
            """,
            code,
        )
        return row_to_dict(row) if row else None


async def get_firm_plan_limits(firm_id: int) -> dict:
    pool = await _get_pool()
    async with pool.acquire() as conn:
        return await entitlements.status(conn, firm_id)
