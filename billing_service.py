"""Razorpay-only billing: local intents, verified settlements and durable delivery."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from settings import get_settings
import uuid
from datetime import datetime, timezone

import razorpay
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

import db as database
from accounting import entitlements as ent

logger = logging.getLogger(__name__)
RAZORPAY_KEY_ID = get_settings().RAZORPAY_KEY_ID.strip()
RAZORPAY_KEY_SECRET = get_settings().RAZORPAY_KEY_SECRET.strip()
RAZORPAY_WEBHOOK_SECRET = get_settings().RAZORPAY_WEBHOOK_SECRET.strip()


def _razorpay_client():
    if not RAZORPAY_KEY_ID or not RAZORPAY_KEY_SECRET:
        raise RuntimeError('Razorpay is not configured')
    return razorpay.Client(auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET))


async def pool():
    from Database.supabasedb import _get_pool
    return await _get_pool()


def _plan_id(item):
    return (item.get('razorpay_plan_id') or getattr(get_settings(), 'RAZORPAY_PLAN_ID_' + item['code'].upper(), '') or '').strip()


def _razorpay_addon_amount(addon):
    return int(addon['price_inr']) * 100


def checkout_availability(item, *, addon=False):
    configured = (get_settings().BILLING_CHECKOUT_ENABLED and RAZORPAY_KEY_ID
                  and RAZORPAY_KEY_SECRET and RAZORPAY_WEBHOOK_SECRET)
    return {'stripe_available': False, 'razorpay_available': bool(configured and (item['code'] == 'tx_10k' if addon else _plan_id(item)))}


async def call(method, *args, **kwargs):
    return await run_in_threadpool(method, *args, **kwargs, timeout=(5, 20))


def validate_plan(remote, expected_amount):
    item = remote.get('item') or {}
    if remote.get('period') != 'yearly' or remote.get('interval') != 1 or item.get('currency') != 'INR' or item.get('amount') != expected_amount:
        raise ValueError('Provider plan must match the annual INR catalogue price')


async def create_razorpay_checkout(*, firm_id, user_id, request_key, plan_code=None, addon=None, customer_email=''):
    ent.key(request_key)
    product = addon or plan_code
    item = await (database.get_subscription_addon(addon) if addon else database.get_subscription_plan(plan_code))
    if not item or (addon and addon != 'tx_10k') or (not addon and plan_code not in ('plus', 'pro', 'max')):
        raise ValueError('Unknown paid product')
    if not checkout_availability(item, addon=bool(addon))['razorpay_available']:
        raise RuntimeError('Checkout is disabled until billing readiness has been verified')
    client = _razorpay_client()
    amount = int(item['price_inr']) * 100
    provider_plan = None if addon else _plan_id(item)
    if provider_plan:
        validate_plan(await call(client.plan.fetch, provider_plan), amount)
    db_pool = await pool()
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            await ent.authorize(conn, firm_id, user_id, admin=True)
            old = await conn.fetchrow('SELECT * FROM billing_checkouts WHERE firm_id=$1 AND request_key=$2', firm_id, request_key)
            fingerprint = ent.digest([product, bool(addon)])
            if old:
                if old['fingerprint'] != fingerprint:
                    raise HTTPException(409, 'Idempotency key was used for a different product')
                if old['response']:
                    return ent.json_value(old['response'])
                raise HTTPException(409, 'Checkout is being reconciled; do not start another payment')
            current = await ent.status(conn, firm_id)
            if addon and current['plan_code'] not in ('plus', 'pro'):
                raise ValueError('Add-ons require an active Plus or Pro period')
            if not addon and current['plan_code'] != 'free':
                raise ValueError('Use a scheduled plan change; this firm already has a paid period')
            pending = await conn.fetchrow("SELECT * FROM billing_checkouts WHERE firm_id=$1 AND state IN ('creating','pending','uncertain')", firm_id)
            if pending:
                if pending['product'] == product and pending['response']:
                    return ent.json_value(pending['response'])
                raise HTTPException(409, 'An existing checkout must be resolved first')
            if not addon:
                sub = await conn.fetchrow('SELECT * FROM firm_subscriptions WHERE firm_id=$1', firm_id)
                if sub and sub['external_subscription_id']:
                    remote = await call(client.subscription.fetch, sub['external_subscription_id'])
                    if remote.get('status') not in ('cancelled', 'completed', 'expired'):
                        raise HTTPException(409, 'Resolve the existing subscription before creating another')
            identifier = str(uuid.uuid4())
            await conn.execute('''INSERT INTO billing_checkouts(id,firm_id,user_id,request_key,fingerprint,product,amount,provider_plan,period_id)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)''', identifier, firm_id, user_id, request_key, fingerprint, product, amount, provider_plan, current['period_id'])
    # The durable creating row survives process failure and ambiguous provider timeouts.
    try:
        notes = {'billing_intent': identifier}
        if addon:
            remote = await call(client.order.create, {'amount': amount, 'currency': 'INR', 'receipt': identifier, 'notes': notes})
            response = {'key_id': RAZORPAY_KEY_ID, 'order_id': remote['id'], 'amount': amount, 'currency': 'INR', 'addon': addon}
        else:
            remote = await call(client.subscription.create, {'plan_id': provider_plan, 'total_count': 10, 'customer_notify': 1, 'notes': notes})
            response = {'key_id': RAZORPAY_KEY_ID, 'subscription_id': remote['id'], 'plan_code': plan_code}
        response['prefill'] = {'email': customer_email}
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE billing_checkouts SET provider_id=$2,state='pending',response=$3::jsonb WHERE id=$1", identifier, remote['id'], json.dumps(response))
        return response
    except Exception:
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE billing_checkouts SET state='uncertain' WHERE id=$1", identifier)
        raise


async def handle_razorpay_webhook(payload, signature, event_id=None):
    if not RAZORPAY_WEBHOOK_SECRET:
        raise RuntimeError('Webhook verification is not configured')
    expected = hmac.new(RAZORPAY_WEBHOOK_SECRET.encode(), payload, hashlib.sha256).hexdigest()
    if not isinstance(signature, str) or len(signature) != 64 or any(c not in '0123456789abcdef' for c in signature) or not hmac.compare_digest(expected, signature):
        raise ValueError('Invalid Razorpay signature')
    if len(payload) > 1024*1024 or not event_id or len(event_id) > 200 or not event_id.isascii() or any(not(c.isalnum() or c in '-_') for c in event_id):
        raise ValueError('Missing event identifier or oversized event')
    body = json.loads(payload)
    if not isinstance(body, dict) or not isinstance(body.get('payload'), dict):
        raise ValueError('Invalid event payload')
    db_pool = await pool()
    async with db_pool.acquire() as conn:
        await conn.execute('INSERT INTO billing_webhooks(id,payload) VALUES($1,$2::jsonb) ON CONFLICT DO NOTHING', event_id, json.dumps(body))
    return {'received': True}


def _entity(body, name):
    return ((body.get('payload') or {}).get(name) or {}).get('entity') or {}


async def settle_payment(conn, intent, payment, subscription=None):
    """Caller holds the firm lock; every grant is bound to one captured payment."""
    payment_id = payment.get('id')
    if not payment_id:
        raise ValueError('Payment identifier missing')
    await conn.execute('INSERT INTO billing_payment_guards(payment_id) VALUES($1) ON CONFLICT DO NOTHING', payment_id)
    if await conn.fetchval('SELECT frozen FROM billing_payment_guards WHERE payment_id=$1 FOR UPDATE', payment_id):
        raise ValueError('Payment frozen for operator resolution')
    receipt = await conn.fetchrow('SELECT * FROM billing_receipts WHERE payment_id=$1', payment_id)
    if receipt:
        if receipt['firm_id'] != intent['firm_id'] or receipt['intent_id'] != intent['id']:
            raise ValueError('Payment was already bound to a different checkout')
        return
    invoice = None
    if intent['product'] != 'tx_10k':
        invoice = await call(_razorpay_client().invoice.fetch, payment.get('invoice_id') or '')
        change = await conn.fetchrow("SELECT * FROM billing_changes WHERE firm_id=$1 AND subscription_id=$2 AND state IN ('scheduled','applied','uncertain','requesting')", intent['firm_id'], intent['provider_id'])
        if change and change['target_plan'] != 'free' and invoice.get('billing_start', 0) >= change['effective_at'].timestamp():
            target = await database.get_subscription_plan(change['target_plan'])
            intent = dict(intent, product=change['target_plan'], amount=int(target['price_inr'])*100, provider_plan=_plan_id(target))
    frozen_payment = await conn.fetchval("SELECT 1 FROM billing_audit WHERE action='payment_frozen' AND reference=$1", payment.get('id'))
    if frozen_payment:
        raise ValueError('Payment frozen for operator resolution')
    if payment.get('status') != 'captured' or payment.get('currency') != intent['currency'] or payment.get('amount') != intent['amount']:
        raise ValueError('Payment amount, currency or capture status mismatch')
    if not payment.get('id'):
        raise ValueError('Payment identifier missing')
    if payment.get('amount_refunded', 0):
        raise ValueError('Refunded payment requires reconciliation')
    if intent['product'] == 'tx_10k':
        if payment.get('order_id') != intent['provider_id']:
            raise ValueError('Payment does not belong to this order')
        order = await call(_razorpay_client().order.fetch, intent['provider_id'])
        if order.get('id') != intent['provider_id'] or order.get('status') != 'paid' or order.get('amount') != intent['amount'] or order.get('amount_paid') != intent['amount'] or order.get('currency') != intent['currency']:
            raise ValueError('Captured payment does not match the paid order')
        period = await conn.fetchrow('SELECT * FROM billing_periods WHERE id=$1 AND firm_id=$2', intent['period_id'], intent['firm_id'])
        if not period or period['revoked'] or period['frozen'] or period['ends_at'] <= datetime.now(timezone.utc):
            raise ValueError('Add-on period expired or frozen; operator resolution required')
        await conn.execute('''INSERT INTO billing_grants(firm_id,period_id,payment_id,units) VALUES($1,$2,$3,10000)
            ON CONFLICT(payment_id) DO NOTHING''', intent['firm_id'], period['id'], payment['id'])
    else:
        if not subscription or subscription.get('id') != intent['provider_id'] or subscription.get('plan_id') != intent['provider_plan']:
            raise ValueError('Subscription binding mismatch')
        # Fetching the invoice binds the payment to the subscription and paid service interval.
        if invoice.get('subscription_id') != intent['provider_id'] or invoice.get('payment_id') != payment['id'] or invoice.get('status') != 'paid':
            raise ValueError('Paid subscription invoice mismatch')
        start, end = invoice.get('billing_start'), invoice.get('billing_end')
        if not start or not end or end <= start:
            raise ValueError('Verified service period missing')
        start, end = datetime.fromtimestamp(start, timezone.utc), datetime.fromtimestamp(end, timezone.utc)
        previous = await conn.fetchrow('SELECT * FROM firm_subscriptions WHERE firm_id=$1 FOR UPDATE', intent['firm_id'])
        if previous and previous['external_subscription_id'] not in (None, intent['provider_id']):
            newer = await conn.fetchval('SELECT MAX(starts_at) FROM billing_periods WHERE firm_id=$1', intent['firm_id'])
            if newer and newer >= start:
                raise ValueError('Stale subscription cannot replace the current subscription')
        await conn.execute('''INSERT INTO billing_periods(firm_id,subscription_id,payment_id,plan_code,starts_at,ends_at)
            VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING''', intent['firm_id'], intent['provider_id'], payment['id'], intent['product'], start, end)
        await conn.execute('''INSERT INTO firm_subscriptions(firm_id,plan_code,status,provider,external_subscription_id,current_period_end)
            VALUES($1,$2,'active','razorpay',$3,$4) ON CONFLICT(firm_id) DO UPDATE SET
            plan_code=EXCLUDED.plan_code,status='active',provider='razorpay',external_subscription_id=EXCLUDED.external_subscription_id,
            current_period_end=GREATEST(firm_subscriptions.current_period_end,EXCLUDED.current_period_end)''', intent['firm_id'], intent['product'], intent['provider_id'], end)
    await conn.execute("""INSERT INTO billing_receipts(payment_id,firm_id,intent_id,product,amount,currency,invoice_id)
        VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(payment_id) DO NOTHING""", payment['id'], intent['firm_id'], intent['id'], intent['product'], intent['amount'], intent['currency'], payment.get('invoice_id'))
    await conn.execute("UPDATE billing_checkouts SET state='paid',checked_at=NOW() WHERE id=$1", intent['id'])
    if invoice:
        await conn.execute("UPDATE billing_changes SET state='applied' WHERE firm_id=$1 AND (subscription_id=$2 OR target_plan=$4) AND effective_at<=to_timestamp($3) AND state IN ('scheduled','authorization_required','requesting','uncertain')", intent['firm_id'], intent['provider_id'], invoice.get('billing_start', 0), intent['product'])


async def process_event(conn, body):
    client = _razorpay_client()
    event = body.get('event', '')
    payment = _entity(body, 'payment')
    refund = _entity(body, 'refund')
    dispute = _entity(body, 'dispute')
    if refund or dispute:
        payment_id = refund.get('payment_id') or dispute.get('payment_id')
        actual = await call(client.payment.fetch, payment_id)
        firm = await conn.fetchval('SELECT firm_id FROM billing_receipts WHERE payment_id=$1', payment_id)
        if firm is None:
            invoice = await call(client.invoice.fetch, actual['invoice_id']) if actual.get('invoice_id') else {}
            firm = await conn.fetchval('SELECT firm_id FROM billing_checkouts WHERE provider_id=$1', invoice.get('subscription_id') or actual.get('order_id'))
        if firm is not None:
            await ent.lock(conn, firm)
        await conn.execute('INSERT INTO billing_payment_guards(payment_id,frozen) VALUES($1,TRUE) ON CONFLICT(payment_id) DO UPDATE SET frozen=TRUE', payment_id)
        await conn.execute("INSERT INTO billing_audit(action,reference,details) VALUES('payment_frozen',$1,$2::jsonb)", payment_id, json.dumps({'event': event}))
        full = actual.get('amount_refunded', 0) >= actual.get('amount', 1)
        for table in ('billing_periods', 'billing_grants'):
            grant = await conn.fetchrow(f'SELECT firm_id FROM {table} WHERE payment_id=$1', payment_id)
            if grant:
                await conn.execute(f'UPDATE {table} SET frozen=TRUE,revoked=revoked OR $2 WHERE payment_id=$1', payment_id, full)
        return
    subscription = _entity(body, 'subscription')
    order = _entity(body, 'order')
    invoice = await call(client.invoice.fetch, payment['invoice_id']) if payment.get('invoice_id') else {}
    provider_id = subscription.get('id') or invoice.get('subscription_id') or payment.get('order_id') or order.get('id')
    intent = await conn.fetchrow('SELECT * FROM billing_checkouts WHERE provider_id=$1', provider_id)
    if not intent:
        raise ValueError('Provider object has no locally bound checkout')
    await ent.lock(conn, intent['firm_id'])
    if event == 'subscription.charged' or event in ('payment.captured', 'order.paid'):
        if not payment.get('id'):
            candidates = await call(client.order.payments, provider_id)
            payments = [p for p in candidates.get('items', []) if p.get('status') == 'captured']
        else:
            payments = [await call(client.payment.fetch, payment['id'])]
        remote = await call(client.subscription.fetch, provider_id) if intent['product'] != 'tx_10k' else None
        for actual in payments:
            await settle_payment(conn, intent, actual, remote)
    # Activation and lifecycle notifications never create paid capacity.


async def reconcile_intent(conn, intent):
    client = _razorpay_client()
    provider_id = intent['provider_id']
    service = client.order if intent['product'] == 'tx_10k' else client.subscription
    if not provider_id:
        found = []
        for skip in range(0, 1000, 100):
            page = await call(service.all, {'count': 100, 'skip': skip, 'from': int(intent['created_at'].timestamp())-60})
            items = page.get('items', [])
            found.extend(item for item in items if (item.get('notes') or {}).get('billing_intent') == intent['id'])
            if len(items) < 100:
                break
        if len(found) != 1:
            raise ValueError('Ambiguous checkout requires operator resolution; creation remains blocked')
        provider_id = found[0]['id']
        await conn.execute('UPDATE billing_checkouts SET provider_id=$2 WHERE id=$1', intent['id'], provider_id)
        intent = dict(intent, provider_id=provider_id)
    await ent.lock(conn, intent['firm_id'])
    remote = await call(service.fetch, provider_id)
    if not intent['response']:
        if intent['product'] == 'tx_10k':
            if remote.get('amount') != intent['amount'] or remote.get('currency') != intent['currency']:
                raise ValueError('Recovered order does not match the checkout snapshot')
            response = {'key_id': RAZORPAY_KEY_ID, 'order_id': provider_id, 'amount': intent['amount'], 'currency': intent['currency'], 'addon': intent['product']}
        else:
            if remote.get('plan_id') != intent['provider_plan']:
                raise ValueError('Recovered subscription does not match the checkout snapshot')
            response = {'key_id': RAZORPAY_KEY_ID, 'subscription_id': provider_id, 'plan_code': intent['product']}
        await conn.execute("UPDATE billing_checkouts SET response=$2::jsonb,state='pending' WHERE id=$1", intent['id'], json.dumps(response))
    if intent['product'] == 'tx_10k':
        payments = (await call(client.order.payments, provider_id)).get('items', [])
    else:
        invoices = (await call(client.invoice.all, {'subscription_id': provider_id, 'count': 100})).get('items', [])
        payments = [await call(client.payment.fetch, i['payment_id']) for i in invoices if i.get('status') == 'paid' and i.get('payment_id')]
    for payment in payments:
        if payment.get('status') == 'captured':
            await settle_payment(conn, intent, payment, remote if intent['product'] != 'tx_10k' else None)
    if remote.get('status') in ('cancelled', 'completed', 'expired'):
        await conn.execute("UPDATE billing_checkouts SET state='closed' WHERE id=$1", intent['id'])




async def change_plan(firm, user, target, retained):
    if target not in ent.PLAN_DEFAULTS:
        raise ValueError('Unknown plan')
    db_pool = await pool()
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            await ent.authorize(conn, firm, user, admin=True)
            current = await ent.status(conn, firm)
            if current['plan_code'] == 'free' or target == current['plan_code']:
                raise ValueError('Choose a different plan for an active subscription')
            target_plan = await database.get_subscription_plan(target)
            cap = int(target_plan['limits']['max_users'])
            if len(set(retained)) != len(retained) or len(retained) > cap or user not in retained:
                raise ValueError('Select retained members including yourself within the new seat limit')
            valid = await conn.fetchval('SELECT COUNT(*) FROM users WHERE firm_id=$1 AND is_active=1 AND id=ANY($2::int[])', firm, retained)
            if valid != len(retained):
                raise ValueError('Retained members must be active members of this firm')
            sub = await conn.fetchrow('SELECT * FROM firm_subscriptions WHERE firm_id=$1', firm)
            if await conn.fetchval("SELECT 1 FROM billing_changes WHERE firm_id=$1 AND state IN ('requesting','uncertain','scheduled','authorization_required')", firm):
                raise HTTPException(409, 'A plan change is already pending')
            await conn.execute('''INSERT INTO billing_changes(firm_id,subscription_id,target_plan,retained_members,effective_at,state)
                VALUES($1,$2,$3,$4,$5,'requesting') ON CONFLICT(firm_id) DO UPDATE SET
                subscription_id=EXCLUDED.subscription_id,target_plan=EXCLUDED.target_plan,retained_members=EXCLUDED.retained_members,
                effective_at=EXCLUDED.effective_at,state='requesting' ''', firm, sub['external_subscription_id'], target, retained, datetime.fromisoformat(current['current_period_end']))
    try:
        client = _razorpay_client()
        invoices = (await call(client.invoice.all, {'subscription_id': sub['external_subscription_id'], 'count': 100})).get('items', [])
        paid = next((i for i in invoices if i.get('payment_id')), None)
        payment = await call(client.payment.fetch, paid['payment_id']) if paid else {}
        if target != 'free' and payment.get('method') == 'card':
            item = await database.get_subscription_plan(target)
            validate_plan(await call(client.plan.fetch, _plan_id(item)), int(item['price_inr'])*100)
            await call(client.subscription.edit, sub['external_subscription_id'], {'plan_id': _plan_id(item), 'schedule_change_at': 'cycle_end', 'customer_notify': 1})
            state = 'scheduled'
        else:
            await call(client.subscription.cancel, sub['external_subscription_id'], {'cancel_at_cycle_end': 1})
            state = 'scheduled' if target == 'free' else 'authorization_required'
        async with db_pool.acquire() as conn:
            await conn.execute('UPDATE billing_changes SET state=$2 WHERE firm_id=$1', firm, state)
        return {'state': state, 'effective_at': current['current_period_end'], 'target_plan': target}
    except Exception:
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE billing_changes SET state='uncertain' WHERE firm_id=$1", firm)
        raise


async def reconcile_changes(db_pool):
    async with db_pool.acquire() as conn:
        candidates = await conn.fetch("SELECT firm_id FROM billing_changes WHERE state IN ('requesting','uncertain','scheduled','authorization_required') AND attempts<8 AND (checked_at IS NULL OR checked_at<NOW()-INTERVAL '5 minutes') LIMIT 25")
    for item in candidates:
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                await ent.lock(conn, item['firm_id'])
                change = await conn.fetchrow('SELECT * FROM billing_changes WHERE firm_id=$1 FOR UPDATE SKIP LOCKED', item['firm_id'])
                if not change:
                    continue
                try:
                    client = _razorpay_client()
                    remote = await call(client.subscription.fetch, change['subscription_id'])
                    state = change['state']
                    if remote.get('status') in ('cancelled', 'completed', 'expired'):
                        state = 'applied' if change['target_plan'] == 'free' else 'authorization_required'
                    elif remote.get('has_scheduled_changes') and change['target_plan'] != 'free':
                        scheduled = await call(client.subscription.pending_update, change['subscription_id'])
                        plan = await database.get_subscription_plan(change['target_plan'])
                        if scheduled.get('plan_id') == _plan_id(plan):
                            state = 'scheduled'
                    elif remote.get('cancel_at_cycle_end'):
                        state = 'scheduled' if change['target_plan'] == 'free' else 'authorization_required'
                    attempts = change['attempts']+1 if state in ('uncertain','requesting') else 0
                    await conn.execute('UPDATE billing_changes SET state=$2,checked_at=NOW(),attempts=$3 WHERE firm_id=$1', item['firm_id'], state, attempts)
                except Exception as exc:
                    logger.warning('billing_change_reconciliation_failed firm=%s error_type=%s', item['firm_id'], type(exc).__name__)
                    await conn.execute('UPDATE billing_changes SET checked_at=NOW(),attempts=attempts+1 WHERE firm_id=$1', item['firm_id'])


async def worker_once():
    db_pool=await pool()
    async with db_pool.acquire() as conn:
        if await conn.fetchval('SELECT mutations_paused FROM operation_control WHERE id=1'):
            return
    from accounting.operations import duty
    from accounting.mailer import drain
    from accounting.retention import cleanup
    await asyncio.gather(
        duty(db_pool,'source_maintenance',lambda: ent.maintenance(db_pool)),
        duty(db_pool,'draft_retention',lambda: cleanup(db_pool)),
        duty(db_pool,'subscription_changes',lambda: reconcile_changes(db_pool)),
        duty(db_pool,'mail_delivery',lambda: drain(db_pool)),
        duty(db_pool,'webhook_delivery',lambda: _process_webhooks(db_pool)),
        duty(db_pool,'checkout_reconciliation',lambda: _reconcile_checkouts(db_pool)),
        duty(db_pool,'seat_enforcement',lambda: _enforce_all_seats(db_pool)),
    )


async def _process_webhooks(db_pool):
    # Each delivery is claimed transactionally; duplicate workers cannot fulfill it twice.
    for _ in range(25):
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM billing_webhooks WHERE state='pending' AND next_attempt<=NOW() ORDER BY received_at FOR UPDATE SKIP LOCKED LIMIT 1")
                if not row:
                    break
                try:
                    async with conn.transaction():
                        await process_event(conn, ent.json_value(row['payload']))
                    await conn.execute("UPDATE billing_webhooks SET state='complete',error=NULL WHERE id=$1", row['id'])
                except Exception as exc:
                    logger.warning('billing_event_failed event=%s error_type=%s', row['id'], type(exc).__name__)
                    await conn.execute("UPDATE billing_webhooks SET attempts=attempts+1,state=CASE WHEN attempts>=7 THEN 'review' ELSE 'pending' END,next_attempt=NOW()+INTERVAL '5 minutes',error=$2 WHERE id=$1", row['id'], type(exc).__name__)


async def _reconcile_checkouts(db_pool):
    async with db_pool.acquire() as conn:
        ids = await conn.fetch("SELECT id,firm_id FROM billing_checkouts WHERE attempts<8 AND state IN ('creating','pending','uncertain','paid') AND (checked_at IS NULL OR checked_at < NOW()-CASE WHEN state='paid' THEN INTERVAL '1 day' ELSE INTERVAL '5 minutes' END) ORDER BY checked_at NULLS FIRST LIMIT 25")
    for item in ids:
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                await ent.lock(conn, item['firm_id'])
                intent = await conn.fetchrow('SELECT * FROM billing_checkouts WHERE id=$1 FOR UPDATE SKIP LOCKED', item['id'])
                if not intent:
                    continue
                try:
                    async with conn.transaction():
                        await reconcile_intent(conn, intent)
                    await conn.execute('UPDATE billing_checkouts SET attempts=0,checked_at=NOW() WHERE id=$1', item['id'])
                except Exception as exc:
                    logger.warning('billing_reconciliation_failed intent=%s error_type=%s', item['id'], type(exc).__name__)
                    await conn.execute('UPDATE billing_checkouts SET attempts=attempts+1,checked_at=NOW() WHERE id=$1', item['id'])


async def _enforce_all_seats(db_pool):
    async with db_pool.acquire() as conn:
        # Every plan allows at least one seat. Only teams can need suspension;
        # enforce_seats still verifies the authoritative entitlement under lock.
        firms = await conn.fetch('''SELECT firm_id AS id FROM users
            WHERE is_active=1 AND firm_id IS NOT NULL
            GROUP BY firm_id HAVING COUNT(*)>1 ORDER BY firm_id''')
        for firm in firms:
            async with conn.transaction():
                await ent.enforce_seats(conn, firm['id'])


async def worker():
    while True:
        try:
            await worker_once()
            from accounting.operations import record, monitor
            db_pool = await pool()
            await record(db_pool,'billing_worker')
            await monitor(db_pool)
        except Exception as exc:
            logger.error('billing_worker_failed error_type=%s', type(exc).__name__)
        await asyncio.sleep(30)
