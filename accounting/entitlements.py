"""Firm-scoped billing policy, transactional metering and private processing jobs."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from settings import get_settings
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

logger = logging.getLogger(__name__)

PLAN_DEFAULTS = {'free': (0, 100, 1), 'plus': (1499, 10000, 3),
                 'pro': (4999, 40000, 5), 'max': (9999, -1, 10)}
_current_connection = ContextVar('billing_transaction', default=None)


def plan_limits(code):
    _, units, seats = PLAN_DEFAULTS[code]
    return {'limit_period': 'lifetime' if code == 'free' else 'year',
            'units_limit': units, 'max_users': seats}


def json_value(value):
    return json.loads(value) if isinstance(value, str) else value


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def key(value):
    if not value or not 8 <= len(value) <= 128 or not value.isascii():
        raise HTTPException(400, {'code': 'idempotency_key_required', 'message': 'Supply an 8–128 character Idempotency-Key.'})
    return value


class QuotaExceeded(HTTPException):
    def __init__(self, required, status):
        self.required = required
        super().__init__(403, {'code': 'plan_limit_exceeded', 'message': 'Add capacity on Billing to release this batch.',
                              'required_units': required, 'usage': status['used_units'],
                              'limit': status['effective_limit'], 'action': 'upgrade'})


@asynccontextmanager
async def connection(pool):
    existing = _current_connection.get()
    if existing is not None:
        yield existing
    else:
        async with pool.acquire() as conn:
            yield conn


@asynccontextmanager
async def bound(conn):
    token = _current_connection.set(conn)
    try:
        yield
    finally:
        _current_connection.reset(token)


async def lock(conn, firm):
    if await conn.fetchval('SELECT id FROM firms WHERE id=$1 FOR UPDATE', firm) is None:
        raise HTTPException(403, 'Firm access unavailable')


async def authorize(conn, firm, user, company=None, admin=False):
    await enforce_seats(conn, firm)
    member = await conn.fetchrow('SELECT role,is_active FROM users WHERE id=$1 AND firm_id=$2 FOR UPDATE', user, firm)
    if not member or member['is_active'] != 1 or (admin and member['role'] != 'admin'):
        raise HTTPException(403, 'Active firm membership required' if not admin else 'Firm admin required')
    if company is not None and not await conn.fetchval('SELECT id FROM companies WHERE id=$1 AND firm_id=$2 AND deleted_at IS NULL FOR KEY SHARE', company, firm):
        raise HTTPException(404, 'Company not found')


async def initialize(pool):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(734193020)')
            await conn.execute('CREATE TABLE IF NOT EXISTS billing_migrations(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), details JSONB NOT NULL DEFAULT \'{}\')')
            if await conn.fetchval("SELECT 1 FROM billing_migrations WHERE version='001'"):
                return
            await conn.execute('''
                CREATE TABLE billing_periods (
                    id BIGSERIAL PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id),
                    subscription_id TEXT NOT NULL, payment_id TEXT NOT NULL UNIQUE,
                    plan_code TEXT NOT NULL, starts_at TIMESTAMPTZ NOT NULL, ends_at TIMESTAMPTZ NOT NULL,
                    frozen BOOLEAN NOT NULL DEFAULT FALSE, revoked BOOLEAN NOT NULL DEFAULT FALSE,
                    CHECK(ends_at>starts_at), UNIQUE(subscription_id,starts_at)
                );
                CREATE TABLE billing_usage (
                    id BIGSERIAL PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id),
                    fingerprint TEXT NOT NULL, period_id BIGINT REFERENCES billing_periods(id),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE(firm_id,fingerprint)
                );
                CREATE INDEX billing_usage_period ON billing_usage(firm_id,period_id);
                CREATE TABLE billing_grants (
                    id BIGSERIAL PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id),
                    period_id BIGINT NOT NULL REFERENCES billing_periods(id), payment_id TEXT NOT NULL UNIQUE,
                    units INTEGER NOT NULL CHECK(units>0), frozen BOOLEAN NOT NULL DEFAULT FALSE,
                    revoked BOOLEAN NOT NULL DEFAULT FALSE, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE billing_checkouts (
                    id TEXT PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id), user_id INTEGER NOT NULL,
                    request_key TEXT NOT NULL, fingerprint TEXT NOT NULL, product TEXT NOT NULL,
                    product_version INTEGER NOT NULL DEFAULT 1, amount INTEGER NOT NULL CHECK(amount>0),
                    currency TEXT NOT NULL DEFAULT 'INR', provider_id TEXT UNIQUE, provider_plan TEXT,
                    period_id BIGINT REFERENCES billing_periods(id), state TEXT NOT NULL DEFAULT 'creating',
                    response JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    checked_at TIMESTAMPTZ, attempts INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(firm_id,request_key)
                );
                CREATE TABLE billing_webhooks (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), error TEXT
                );
                CREATE TABLE billing_changes (
                    firm_id INTEGER PRIMARY KEY REFERENCES firms(id), subscription_id TEXT NOT NULL,
                    target_plan TEXT NOT NULL, retained_members INTEGER[] NOT NULL,
                    effective_at TIMESTAMPTZ NOT NULL, state TEXT NOT NULL,
                    checked_at TIMESTAMPTZ, attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE billing_jobs (
                    id TEXT PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id),
                    company_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                    request_key TEXT NOT NULL, fingerprint TEXT NOT NULL, kind TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'processing', progress INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL DEFAULT '', pages INTEGER NOT NULL CHECK(pages>=0),
                    reserved_bytes BIGINT NOT NULL CHECK(reserved_bytes>=0), source_bytes BIGINT NOT NULL DEFAULT 0, payload JSONB, response JSONB,
                    required_units INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    lease_until TIMESTAMPTZ NOT NULL DEFAULT NOW()+INTERVAL '30 minutes',
                    expires_at TIMESTAMPTZ NOT NULL DEFAULT NOW()+INTERVAL '7 days',
                    UNIQUE(firm_id,request_key)
                );
                CREATE INDEX billing_jobs_firm ON billing_jobs(firm_id,created_at);
                CREATE TABLE billing_audit (
                    id BIGSERIAL PRIMARY KEY, firm_id INTEGER REFERENCES firms(id),
                    action TEXT NOT NULL, reference TEXT NOT NULL, details JSONB NOT NULL DEFAULT '{}',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            ''')
            for code, (price, _, _) in PLAN_DEFAULTS.items():
                await conn.execute('UPDATE subscription_plans SET price_inr=$2,limits=$3::jsonb WHERE code=$1', code, price,
                    json.dumps(plan_limits(code)))
            await conn.execute("UPDATE subscription_addons SET name='Extra 10,000 units',price_inr=999,bonus_amount=10000 WHERE code='tx_10k'")
            await conn.execute("UPDATE statements SET status='failed',job_stage='Restarted; please upload again',job_progress=0 WHERE status='processing'")
            # Only surviving evidence can be reconstructed. Historical deletion is unknowable.
            rows = await conn.fetch('''SELECT s.*,c.firm_id FROM statements s JOIN companies c ON c.id=s.company_id
                WHERE s.duplicate_of IS NULL''')
            for row in rows:
                txs = await conn.fetch('SELECT * FROM transactions WHERE statement_id=$1 ORDER BY line_sort NULLS LAST,id', row['id'])
                identities = bank_row_keys(row['company_id'], row['bank_name'], row['account_no'], txs)
                for index, tx in enumerate(txs):
                    if tx.get('manual_request_key'):
                        identities[index] = digest(['manual-bank', row['id'], tx['manual_request_key']])
                        await conn.execute("INSERT INTO billing_audit(firm_id,action,reference,details) VALUES($1,'manual_bank_request',$2,$3::jsonb)", row['firm_id'], identities[index], json.dumps({'fingerprint': tx['manual_request_fingerprint']}))
                await conn.executemany('INSERT INTO billing_usage(firm_id,fingerprint,created_at) VALUES($1,$2,$3) ON CONFLICT DO NOTHING',
                    [(row['firm_id'], identity, row['created_at'] or datetime.now(timezone.utc)) for identity in identities])
            await conn.execute("INSERT INTO billing_migrations(version,details) VALUES('001',$1::jsonb)",
                json.dumps({'backfill': 'Surviving bank records only; deleted historical usage cannot be reconstructed.'}))


async def backfill_documents(pool):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(734193020)')
            if await conn.fetchval("SELECT 1 FROM billing_migrations WHERE version='002'"):
                return
            rows = await conn.fetch('SELECT firm_id,company_id,fingerprint,created_at FROM accounting_documents') if await conn.fetchval("SELECT to_regclass('accounting_documents')") else []
            await conn.executemany('INSERT INTO billing_usage(firm_id,fingerprint,created_at) VALUES($1,$2,$3) ON CONFLICT DO NOTHING',
                [(r['firm_id'], digest(['invoice', r['company_id'], r['fingerprint']]), r['created_at']) for r in rows])
            from accounting.legacy_usage import normalize, fingerprint
            legacy = await conn.fetch('SELECT p.firm_id,p.company_id,l.* FROM purchase_import_lines l JOIN purchase_imports p ON p.id=l.import_id') if await conn.fetchval("SELECT to_regclass('purchase_import_lines') IS NOT NULL AND to_regclass('purchase_imports') IS NOT NULL") else []
            unparseable = 0
            for row in legacy:
                try:
                    data = normalize({**dict(row), 'party': row['supplier_name'], 'date': row['invoice_date']}, 'purchase')
                    await conn.execute('INSERT INTO billing_usage(firm_id,fingerprint) VALUES($1,$2) ON CONFLICT DO NOTHING', row['firm_id'], digest(['invoice', row['company_id'], fingerprint(data)]))
                except ValueError:
                    unparseable += 1
            await conn.execute("INSERT INTO billing_audit(action,reference,details) VALUES('backfill','legacy_invoices',$1::jsonb)", json.dumps({'unparseable': unparseable}))
            await conn.execute("INSERT INTO billing_migrations(version,details) VALUES('002','{\"backfill\":\"Surviving invoice identities, including shared portal/books identities\"}')")




def development_max_enabled(firm_name, now):
    config = get_settings()
    if config.APP_ENV != 'development' or config.production:
        return False
    target = config.BILLING_TEST_FIRM_NAME.strip()
    try:
        expiry = datetime.fromisoformat(config.BILLING_TEST_UNTIL)
        return bool(target) and target == firm_name and expiry.tzinfo is not None and now < expiry
    except ValueError:
        return False


async def status(conn, firm):
    import asyncpg
    try:
        now = datetime.now(timezone.utc)
        period = await conn.fetchrow('''SELECT p.* FROM billing_periods p JOIN firm_subscriptions s ON s.firm_id=p.firm_id
            AND s.external_subscription_id=p.subscription_id WHERE p.firm_id=$1 AND p.starts_at<=$2 AND p.ends_at>$2
            AND NOT p.revoked AND NOT p.frozen ORDER BY p.starts_at DESC LIMIT 1''', firm, now)
        config = get_settings()
        testing = (config.APP_ENV == 'development' and not config.production and bool(config.BILLING_TEST_FIRM_NAME)
                   and development_max_enabled(await conn.fetchval('SELECT name FROM firms WHERE id=$1', firm), now))
        code = 'max' if testing else period['plan_code'] if period else 'free'
        plan = await conn.fetchrow('SELECT name,limits FROM subscription_plans WHERE code=$1', code)
        if not plan:
            raise HTTPException(503, {'code': 'billing_unavailable', 'message': 'Billing configuration unavailable'})
        limits = json_value(plan['limits'])
        if not isinstance(limits, dict) or 'units_limit' not in limits:
            raise HTTPException(503, {'code': 'billing_unavailable', 'message': 'Billing migration required'})
        used = await conn.fetchval('SELECT COUNT(*) FROM billing_usage WHERE firm_id=$1 AND ($2::bigint IS NULL OR period_id=$2)', firm, period['id'] if period else None)
        bonus = await conn.fetchval('SELECT COALESCE(SUM(units),0) FROM billing_grants WHERE firm_id=$1 AND period_id=$2 AND NOT frozen AND NOT revoked', firm, period['id']) if period else 0
        base = int(limits['units_limit'])
        effective = -1 if base < 0 else base + int(bonus)
        users = await conn.fetchval('SELECT COUNT(*) FROM users WHERE firm_id=$1 AND is_active=1', firm)
        return {'plan_code': code, 'plan_name': 'Max (local testing)' if testing else plan['name'], 'testing_override': testing, 'metric': 'accounting_units', 'used_units': used,
                'remaining_units': None if effective < 0 else max(0, effective-used), 'base_limit': base,
                'effective_limit': effective, 'bonus_transactions': bonus, 'addon_units': bonus, 'addon_remaining_units': max(0, int(bonus)-max(0, int(used)-base)) if base >= 0 else 0,
                'limits': limits, 'max_users': int(limits['max_users']), 'users_used': users,
                'period_id': period['id'] if period else None, 'period': 'year' if period else 'lifetime',
                'current_period_start': period['starts_at'].isoformat() if period else None,
                'current_period_end': period['ends_at'].isoformat() if period else None,
                'status': 'active', 'provider': 'local_testing' if testing else 'razorpay' if period else None,
                'usage': {'units': used}, 'operational_limits': operational_limits(testing or bool(period))}
    except (asyncpg.PostgresError, asyncpg.InterfaceError, TimeoutError, ConnectionError) as exc:
        logger.error('billing_status_unavailable firm=%s error_type=%s', firm, type(exc).__name__)
        raise HTTPException(503, {'code': 'billing_unavailable', 'message': 'Billing verification is temporarily unavailable'}) from exc


def operational_limits(paid):
    config = get_settings()
    prefix = 'BILLING_PAID_' if paid else 'BILLING_FREE_'
    return {name: getattr(config, prefix + name.upper())
            for name in ('concurrency', 'attempts', 'pages', 'storage_bytes')}


def processing_limit_error(counts, caps, *, pages, size):
    now = counts['checked_at']
    daily_reset = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    retry_at = None
    action = 'wait'
    if counts['running'] >= caps['concurrency']:
        reason, used, limit, requested = 'concurrency', counts['running'], caps['concurrency'], 1
        retry_at = counts['next_lease_expiry']
        message = f'Processing slots full: {used}/{limit} occupied. Wait for an existing upload to finish.'
        if counts['cooldown']:
            message += f" {counts['cooldown']} slot(s) are waiting after an interrupted request."
    elif counts['attempts'] >= caps['attempts']:
        reason, used, limit, requested = 'daily_attempts', counts['attempts'], caps['attempts'], 1
        retry_at = daily_reset
        message = f'Daily processing attempt limit reached: {used}/{limit}. Failed attempts also count.'
    elif counts['pages'] + pages > caps['pages']:
        reason, used, limit, requested = 'daily_pages', int(counts['pages']), caps['pages'], pages
        message = f'Daily source-page budget: {used}/{limit} used; this upload needs {pages} pages. Failed attempts also count.'
        if pages > limit:
            action = 'split_upload'
            message += ' Split this upload to fit the daily page limit.'
        else:
            retry_at = daily_reset
    elif counts['storage'] + size > caps['storage_bytes']:
        reason, used, limit, requested = 'pending_storage', int(counts['storage']), caps['storage_bytes'], size
        action = 'review_jobs'
        message = (f'Pending storage limit reached: {used / 1024**2:.2f}/{limit / 1024**2:.2f} MiB used; '
                   f'this upload needs {size / 1024**2:.2f} MiB. Wait for processing to finish, '
                   'or release held results from Billing when capacity is available.')
    else:
        return None
    detail = {'code': 'processing_limit_exceeded', 'reason': reason, 'used': used,
              'limit': limit, 'requested': requested, 'action': action}
    headers = None
    if retry_at is not None:
        seconds = max(1, math.ceil((retry_at - now).total_seconds()))
        detail.update(retry_at=retry_at.isoformat(), retry_after_seconds=seconds)
        headers = {'Retry-After': str(seconds)}
        message += (f' The daily budget resets at {retry_at:%Y-%m-%d %H:%M} UTC.'
                    if reason.startswith('daily_') else f' Check again in {seconds} seconds if still occupied.')
    detail['message'] = message + ' This upload has not started extraction.'
    return HTTPException(429, detail, headers=headers)


async def consume(conn, firm, identities):
    await lock(conn, firm)
    identities = sorted(set(identities))
    existing = set(await conn.fetchval('SELECT COALESCE(array_agg(fingerprint),ARRAY[]::text[]) FROM billing_usage WHERE firm_id=$1 AND fingerprint=ANY($2::text[])', firm, identities))
    new = [identity for identity in identities if identity not in existing]
    if new and not get_settings().BILLING_PROCESSING_ENABLED:
        raise HTTPException(503, {'code': 'processing_unavailable', 'message': 'New processing is temporarily disabled'})
    current = await status(conn, firm)
    if current['remaining_units'] is not None and len(new) > current['remaining_units']:
        logger.info('quota_denied firm=%s required=%s remaining=%s', firm, len(new), current['remaining_units'])
        raise QuotaExceeded(len(new), current)
    await conn.executemany('INSERT INTO billing_usage(firm_id,fingerprint,period_id) VALUES($1,$2,$3)',
                          [(firm, identity, current['period_id']) for identity in new])


async def seat_available(conn, firm):
    await lock(conn, firm)
    current = await status(conn, firm)
    if current['users_used'] >= current['max_users']:
        raise ValueError('Active seat limit reached. Upgrade on Billing or suspend a member.')


def public_job(row):
    from accounting.processing_errors import public_failure
    return {'job_id': row['id'], 'status': row['state'], 'required_units': row['required_units'],
            'job_progress': row['progress'], 'job_stage': row['stage'],
            'expires_at': row['expires_at'].isoformat(),
            **(public_failure(json_value(row['response'])) if row['state'] in ('failed','retry_required','cancelled') else {}),
            **({'result': json_value(row['response'])} if row['state'] == 'complete' else {})}


async def admit(pool, firm, user, company, request_key, fingerprint, kind, pages=0, size=0, *, accept_possible_charge=False):
    if kind not in ('bank','summary'):
        raise HTTPException(409, 'Only bank statement processing is available')
    key(request_key)
    if not get_settings().BILLING_PROCESSING_ENABLED:
        raise HTTPException(503, 'New processing is temporarily disabled')
    async with connection(pool) as conn:
        async with conn.transaction():
            await authorize(conn, firm, user, company)
            old = await conn.fetchrow('SELECT * FROM billing_jobs WHERE firm_id=$1 AND request_key=$2', firm, request_key)
            if old:
                if old['fingerprint'] != fingerprint or old['company_id'] != company or old['kind'] != kind:
                    raise HTTPException(409, 'Idempotency key was used for different input')
                if old['state'] == 'failed':
                    logger.warning('processing_failed_job_replayed job=%s firm=%s company=%s; explicit retry requires a new request key',
                                   old['id'], firm, company)
                return dict(old), False
            if not accept_possible_charge and await conn.fetchval('''SELECT 1 FROM billing_jobs j
                WHERE j.firm_id=$1 AND j.company_id=$2 AND j.fingerprint=$3 AND j.kind=$4
                AND (j.state='retry_required' OR EXISTS(SELECT 1 FROM provider_attempts p
                    WHERE p.job_id=j.id AND p.state IN ('dispatched','unknown'))) LIMIT 1''', firm,company,fingerprint,kind):
                raise HTTPException(409,detail={'code':'processing_interrupted','action':'review_jobs',
                    'message':'Review the saved job and explicitly confirm a possible additional charge before retrying.'})
            current = await status(conn, firm)
            if kind == 'bank' and current['remaining_units'] == 0:
                raise QuotaExceeded(1, current)
            caps = current['operational_limits']
            counts = await conn.fetchrow('''SELECT NOW() AS checked_at,
                COUNT(*) FILTER(WHERE state IN ('queued','processing','failed') AND lease_until>NOW()) AS running,
                COUNT(*) FILTER(WHERE state='failed' AND lease_until>NOW()) AS cooldown,
                MIN(lease_until) FILTER(WHERE state IN ('queued','processing','failed') AND lease_until>NOW()) AS next_lease_expiry,
                COUNT(*) FILTER(WHERE created_at>=date_trunc('day',NOW() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC') AS attempts,
                COALESCE(SUM(pages) FILTER(WHERE created_at>=date_trunc('day',NOW() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),0) AS pages,
                COALESCE(SUM(reserved_bytes) FILTER(WHERE state IN ('queued','processing','held','retry_required')),0) AS storage FROM billing_jobs WHERE firm_id=$1''', firm)
            denial = processing_limit_error(counts, caps, pages=pages, size=size)
            if denial:
                detail = denial.detail
                logger.warning('processing_admission_denied firm=%s company=%s reason=%s used=%s limit=%s requested=%s retry_after_seconds=%s',
                               firm, company, detail['reason'], detail['used'], detail['limit'], detail['requested'], detail.get('retry_after_seconds'))
                raise denial
            row = await conn.fetchrow('''INSERT INTO billing_jobs(id,firm_id,company_id,user_id,request_key,fingerprint,kind,pages,reserved_bytes,source_bytes)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$9) RETURNING *''', str(uuid.uuid4()), firm, company, user, request_key, fingerprint, kind, pages, size)
            return dict(row), True


async def finish(pool, job_id, payload, persist, release_user=None):
    """Savepoints keep held financial content out of all normal accounting tables."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            job = await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1', job_id)
            if not job:
                raise HTTPException(404, 'Job not found')
            await authorize(conn, job['firm_id'], release_user or job['user_id'], job['company_id'])
            from accounting.durable_jobs import ensure_current
            await ensure_current(conn,job_id)
            job = await conn.fetchrow('SELECT * FROM billing_jobs WHERE id=$1 FOR UPDATE', job_id)
            if job['state'] == 'complete':
                return public_job(job)
            if job['expires_at'] <= datetime.now(timezone.utc) or job['state'] not in ('held', 'processing'):
                raise HTTPException(409, 'Job expired or failed; submit a new request')
            if job['state'] == 'processing' and job['lease_until'] <= datetime.now(timezone.utc):
                raise HTTPException(409, 'Processing deadline exceeded')
            payload = payload if payload is not None else json_value(job['payload'])
            try:
                async with conn.transaction():
                    async with bound(conn):
                        result = await persist(dict(job, user_id=release_user or job['user_id']), payload)
            except QuotaExceeded as exc:
                serialized = json.dumps(payload, default=str)
                caps = (await status(conn, job['firm_id']))['operational_limits']
                other = await conn.fetchval("SELECT COALESCE(SUM(reserved_bytes),0) FROM billing_jobs WHERE firm_id=$1 AND id<>$2 AND state IN ('processing','held')", job['firm_id'], job_id)
                storage = job['source_bytes'] + len(serialized.encode())
                if other + storage > caps['storage_bytes']:
                    row = await conn.fetchrow("""UPDATE billing_jobs SET state='failed',payload=NULL,reserved_bytes=0,
                        lease_until=NOW(),response='{"error_code":"processing_storage_limit"}'::jsonb WHERE id=$1 RETURNING *""", job_id)
                else:
                    row = await conn.fetchrow("UPDATE billing_jobs SET state='held',payload=$2::jsonb,required_units=$3,reserved_bytes=$4 WHERE id=$1 RETURNING *", job_id, serialized, exc.required, storage)
                return public_job(row)
            row = await conn.fetchrow("UPDATE billing_jobs SET state='complete',response=$2::jsonb,payload=NULL,reserved_bytes=0 WHERE id=$1 RETURNING *", job_id, json.dumps(result, default=str))
            return public_job(row)


async def fail(pool, job_id, uncertain=False, failure=None):
    from accounting.processing_errors import public_failure
    details = public_failure(failure or {'error_code': 'processing_interrupted' if uncertain else 'processing_failed'})
    from accounting.durable_jobs import current_job
    context = current_job.get()
    generation = context[1]['lease_generation'] if context else None
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""UPDATE billing_jobs SET state='failed',payload=NULL,reserved_bytes=0,response=$3::jsonb,
            lease_until=NOW()+CASE WHEN $2 THEN INTERVAL '5 minutes' ELSE INTERVAL '0 seconds' END
            WHERE id=$1 AND state='processing' AND ($4::int IS NULL OR lease_generation=$4) RETURNING *""", job_id, uncertain, json.dumps(details), generation)
        return dict(row) if row else None


async def maintenance(pool):
    async with pool.acquire() as conn:
        if await conn.fetchval('SELECT mutations_paused FROM operation_control WHERE id=1'):
            return
    # Diagnostics tied to retained evidence are removed by source-aware retention.
    async with pool.acquire() as conn:
        await conn.execute("""UPDATE billing_jobs SET state='failed',payload=NULL,reserved_bytes=0,
            response='{"error_code":"processing_interrupted"}'::jsonb WHERE state='processing' AND input_manifest IS NULL AND lease_until<NOW()""")
        await conn.execute("UPDATE billing_jobs SET state='expired',payload=NULL,reserved_bytes=0 WHERE state='held' AND expires_at<NOW()")
        abandoned = await conn.fetch("""SELECT id FROM billing_jobs WHERE kind='bank'
            AND (state IN ('expired','failed','cancelled') OR (state='complete' AND EXISTS(SELECT 1 FROM statements s WHERE starts_with(s.file_name,'billing-'||billing_jobs.id||'-') AND s.source_purged_at IS NOT NULL)))
            AND cleaned_at IS NULL AND lease_until<=NOW() AND (input_manifest IS NULL OR expires_at<=NOW())
            ORDER BY created_at,id LIMIT 100""")
        from accounting.processing import cleanup_unreferenced_sources
        for job in abandoned:
            try:
                cleaned=await cleanup_unreferenced_sources(pool, job['id'])
                if cleaned:
                    from accounting.extraction_diagnostics import delete_job
                    await asyncio.to_thread(delete_job,job['id'])
                    await conn.execute('UPDATE billing_jobs SET cleaned_at=NOW() WHERE id=$1', job['id'])
            except OSError:
                logger.warning('source_cleanup_retry job=%s',job['id'])


async def enforce_seats(conn, firm):
    await lock(conn, firm)
    current = await status(conn, firm)
    members = await conn.fetch("SELECT id,role FROM users WHERE firm_id=$1 AND is_active=1 ORDER BY (role='admin') DESC,id", firm)
    if len(members) <= current['max_users']:
        return
    change = await conn.fetchrow('SELECT * FROM billing_changes WHERE firm_id=$1 AND effective_at<=NOW()', firm)
    selected = list(change['retained_members']) if change else []
    active = {r['id'] for r in members}
    selected = [member for member in selected if member in active]
    admins = [r['id'] for r in members if r['role'] == 'admin']
    payer = await conn.fetchval("SELECT user_id FROM billing_checkouts WHERE firm_id=$1 AND state='paid' ORDER BY created_at DESC LIMIT 1", firm)
    preferred = next((member for member in selected if member in admins), payer if payer in admins else next(iter(admins), None))
    retained = list(dict.fromkeys(([preferred] if preferred is not None else []) + selected + [r['id'] for r in members]))[:current['max_users']]
    await conn.execute('UPDATE users SET is_active=0,session_version=session_version+1 WHERE firm_id=$1 AND is_active=1 AND NOT(id=ANY($2::int[]))', firm, retained)
    await conn.execute("INSERT INTO billing_audit(firm_id,action,reference,details) VALUES($1,'seats_enforced',$2,$3::jsonb)", firm, current['plan_code'], json.dumps({'retained': retained}))



def bank_row_keys(company, bank, account, rows):
    from collections import Counter
    from decimal import Decimal
    from accounting.imports import iso_date
    occurrences = Counter()
    identities = []
    for row in rows:
        value = dict(row)
        try:
            date = iso_date(value.get('tx_date'))
        except ValueError:
            date = str(value.get('tx_date') or '').strip()
        def amount(field):
            raw = value.get(field)
            return str(Decimal(str(raw)).normalize()) if raw is not None else ''
        transaction = [company, (bank or '').strip().casefold(), ''.join(c for c in (account or '') if c.isdigit())[-4:],
            date, ' '.join((value.get('narration') or '').split()).casefold(), value.get('cheque_no') or '',
            value.get('direction') or '', amount('amount'), amount('balance')]
        identity = digest(transaction)
        occurrences[identity] += 1
        identities.append(digest(['bank-row', identity, occurrences[identity]]))
    return identities


async def secure_schema(pool):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(734193020)')
            if await conn.fetchval("SELECT 1 FROM billing_migrations WHERE version='003'"):
                return
            await conn.execute("""CREATE TABLE billing_payment_guards (
                payment_id TEXT PRIMARY KEY, frozen BOOLEAN NOT NULL DEFAULT FALSE);
                CREATE TABLE billing_receipts (
                payment_id TEXT PRIMARY KEY, firm_id INTEGER NOT NULL REFERENCES firms(id),
                intent_id TEXT NOT NULL REFERENCES billing_checkouts(id), product TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount>0), currency TEXT NOT NULL, invoice_id TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
                CREATE FUNCTION billing_immutable_usage() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'Billing usage is immutable'; END $$;
                CREATE TRIGGER billing_usage_immutable BEFORE UPDATE OR DELETE ON billing_usage
                FOR EACH ROW EXECUTE FUNCTION billing_immutable_usage();""")
            for table in ('billing_periods','billing_usage','billing_grants','billing_checkouts','billing_webhooks',
                          'billing_changes','billing_jobs','billing_audit','billing_receipts','billing_payment_guards','billing_migrations'):
                await conn.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
                await conn.execute(f'REVOKE ALL ON {table} FROM PUBLIC')
            await conn.execute("INSERT INTO billing_migrations(version) VALUES('003')")


async def upgrade_worker_schema(pool):
    """Upgrade databases that recorded earlier revisions of migrations 001/003."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(734193020)')
            if await conn.fetchval("SELECT 1 FROM billing_migrations WHERE version='004'"):
                return
            await conn.execute("""
                ALTER TABLE billing_changes
                    ADD COLUMN IF NOT EXISTS checked_at TIMESTAMPTZ,
                    ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
                ALTER TABLE billing_jobs
                    ADD COLUMN IF NOT EXISTS progress INTEGER NOT NULL DEFAULT 0,
                    ADD COLUMN IF NOT EXISTS stage TEXT NOT NULL DEFAULT '';
            """)
            # Legacy reservations include source storage. Keep the full reservation
            # as a conservative bound when its source/payload split is unknown.
            has_source_bytes = await conn.fetchval("""SELECT EXISTS (
                SELECT 1 FROM pg_attribute WHERE attrelid='billing_jobs'::regclass
                AND attname='source_bytes' AND NOT attisdropped)""")
            if not has_source_bytes:
                await conn.execute("""
                    ALTER TABLE billing_jobs ADD COLUMN source_bytes BIGINT NOT NULL DEFAULT 0;
                    UPDATE billing_jobs SET source_bytes=reserved_bytes
                    WHERE state IN ('processing','held');
                """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS billing_payment_guards (
                    payment_id TEXT PRIMARY KEY, frozen BOOLEAN NOT NULL DEFAULT FALSE);
                ALTER TABLE billing_payment_guards ENABLE ROW LEVEL SECURITY;
                REVOKE ALL ON billing_payment_guards FROM PUBLIC;
                INSERT INTO billing_migrations(version) VALUES('004');
            """)


async def upgrade_cleanup_schema(pool):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(734193020)')
            if await conn.fetchval("SELECT 1 FROM billing_migrations WHERE version='006'"):
                return
            await conn.execute("""ALTER TABLE billing_jobs ADD COLUMN cleaned_at TIMESTAMPTZ;
                CREATE INDEX billing_jobs_cleanup ON billing_jobs(created_at,id)
                    WHERE kind='bank' AND state IN ('expired','failed') AND cleaned_at IS NULL;
                CREATE INDEX billing_jobs_processing_lease ON billing_jobs(lease_until) WHERE state='processing';
                CREATE INDEX billing_jobs_held_expiry ON billing_jobs(expires_at) WHERE state='held';
                INSERT INTO billing_migrations(version) VALUES('006');""")


async def upgrade_plan_catalogue(pool):
    """Repair legacy rules, including drift caused by an older app's startup seed."""
    repaired = []
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(734193020)')
            for code in PLAN_DEFAULTS:
                changed = await conn.fetchval("""UPDATE subscription_plans SET limits =
                    (CASE WHEN jsonb_typeof(limits)='object' THEN limits ELSE '{}'::jsonb END
                        - 'transactions_limit' - 'statements_per_year') || $2::jsonb
                    WHERE code=$1 AND NOT COALESCE(jsonb_typeof(limits)='object'
                        AND limits ? 'units_limit',FALSE) RETURNING code""", code, json.dumps(plan_limits(code)))
                if changed:
                    repaired.append(changed)
                    await conn.execute("""INSERT INTO billing_audit(action,reference,details)
                        VALUES('plan_catalogue_repaired',$1,'{"version":"005"}')""", changed)
            await conn.execute("""INSERT INTO billing_migrations(version,details)
                VALUES('005','{"catalogue":"Shared unit allowances and active-seat limits"}')
                ON CONFLICT(version) DO NOTHING""")
    if repaired:
        logger.warning('billing_catalogue_repaired version=005 plans=%s', ','.join(repaired))


class IdempotencyConflict(ValueError):
    """A stable request key cannot authorize different accounting input."""


async def job_progress(pool, job_id, percent, stage):
    async with pool.acquire() as conn:
        await conn.execute("UPDATE billing_jobs SET progress=GREATEST(progress,$2),stage=$3 WHERE id=$1 AND state='processing' AND lease_until>NOW()", job_id, max(0,min(99,percent)), stage[:120])
