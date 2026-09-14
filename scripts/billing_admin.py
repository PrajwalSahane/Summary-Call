"""Operator diagnostics and bounded retries; never creates payments or grants capacity.

Run: uv run python -m scripts.billing_admin report
     uv run python -m scripts.billing_admin retry-event EVENT_ID --reason '...'
"""
import argparse
import asyncio
import json

from accounting import entitlements as ent


async def run(args):
    from Database.supabasedb import _get_pool, close_pool
    pool = await _get_pool()
    try:
        async with pool.acquire() as conn:
            if args.command == 'report':
                result = {}
                for table in ('billing_webhooks', 'billing_checkouts', 'billing_changes', 'billing_jobs'):
                    rows = await conn.fetch(f'SELECT state,COUNT(*) AS count FROM {table} GROUP BY state ORDER BY state')
                    result[table] = [dict(row) for row in rows]
                result['oldest_pending_payment_seconds'] = await conn.fetchval("SELECT EXTRACT(EPOCH FROM NOW()-MIN(created_at)) FROM billing_checkouts WHERE state IN ('creating','pending','uncertain')")
                result['webhooks_requiring_review'] = await conn.fetchval("SELECT COUNT(*) FROM billing_webhooks WHERE state='review'")
                result['checkout_retry_exhausted'] = await conn.fetchval('SELECT COUNT(*) FROM billing_checkouts WHERE attempts>=8')
                result['change_retry_exhausted'] = await conn.fetchval('SELECT COUNT(*) FROM billing_changes WHERE attempts>=8')
                result['oldest_held_seconds'] = await conn.fetchval("SELECT EXTRACT(EPOCH FROM NOW()-MIN(created_at)) FROM billing_jobs WHERE state='held'")
                print(json.dumps(result, default=str, indent=2))
                return
            if not args.reference or not args.reason or len(args.reason.strip()) < 8:
                raise ValueError('A reference and meaningful --reason are required for a retry')
            async with conn.transaction():
                if args.command == 'retry-event':
                    result = await conn.execute("UPDATE billing_webhooks SET state='pending',attempts=0,next_attempt=NOW() WHERE id=$1 AND state IN ('review','pending')", args.reference)
                elif args.command == 'retry-checkout':
                    firm = await conn.fetchval('SELECT firm_id FROM billing_checkouts WHERE id=$1', args.reference)
                    if firm is None:
                        raise ValueError('Checkout not found')
                    await ent.lock(conn, firm)
                    result = await conn.execute('UPDATE billing_checkouts SET attempts=0,checked_at=NULL WHERE id=$1', args.reference)
                else:
                    firm = int(args.reference)
                    await ent.lock(conn, firm)
                    result = await conn.execute('UPDATE billing_changes SET attempts=0,checked_at=NULL WHERE firm_id=$1', firm)
                if result == 'UPDATE 0':
                    raise ValueError('No eligible record found')
                await conn.execute('INSERT INTO billing_audit(action,reference,details) VALUES($1,$2,$3::jsonb)', args.command, args.reference, json.dumps({'reason': args.reason}))
            print('Retry queued; provider evidence will be verified before any fulfillment.')
    finally:
        await close_pool()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['report', 'retry-event', 'retry-checkout', 'retry-change'])
    parser.add_argument('reference', nargs='?')
    parser.add_argument('--reason')
    asyncio.run(run(parser.parse_args()))
