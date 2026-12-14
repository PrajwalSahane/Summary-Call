"""Audited operator tools. Never initialize a database or automatically resend work.

Run with an explicitly configured ACCOUNTING_OPERATOR_DATABASE_URL.
"""
import argparse
import asyncio
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import asyncpg



async def preflight(conn,root):
    collisions=await conn.fetch('SELECT lower(btrim(email)) AS email,array_agg(id ORDER BY id) AS users FROM users GROUP BY lower(btrim(email)) HAVING COUNT(*)>1')
    sources=await conn.fetch('SELECT id,file_name,to_jsonb(s)->>\'original_source\' AS original_source FROM statements s')
    missing=[{'id':s['id'],'file_name':s['file_name']} for s in sources if not (root/s['file_name']).is_file() or s['original_source'] and not (root/s['original_source']).is_file()]
    pending=await conn.fetch("SELECT token,firm_id,statement_id,status FROM bank_posting_batches WHERE status IN ('posting','uncertain')")
    mappings=await conn.fetch("SELECT id,company_id,account_no FROM statements s WHERE to_jsonb(s)->>'bank_account_id' IS NULL")
    return dict(email_collisions=[dict(r) for r in collisions],missing_sources=missing,pending_batches=[dict(r) for r in pending],accounts_requiring_confirmation=[dict(r) for r in mappings])


def vouchers(xml):
    if '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
        raise ValueError('Document declarations are not allowed')
    return ET.fromstring(xml).findall('.//VOUCHER')


def signature(voucher):
    from decimal import Decimal
    return (voucher.findtext('DATE'),voucher.get('VCHTYPE') or voucher.findtext('VOUCHERTYPENAME'),
            voucher.findtext('PARTYLEDGERNAME'),tuple(sorted((e.findtext('LEDGERNAME'),Decimal(e.findtext('AMOUNT') or 'NaN'))
                for e in [*voucher.findall('ALLLEDGERENTRIES.LIST'),*voucher.findall('LEDGERENTRIES.LIST')])))


async def reconcile(conn,evidence,actor,reason):
    """Only individually matching vouchers or quiescent, proven-absent rows unlock."""
    async with conn.transaction():
        batch=await conn.fetchrow('SELECT * FROM bank_posting_batches WHERE token=$1',evidence['token'])
        if not batch:raise ValueError('Batch not found')
        await conn.fetchrow('SELECT id FROM statements WHERE id=$1 FOR UPDATE',batch['statement_id'])
        batch=await conn.fetchrow('SELECT * FROM bank_posting_batches WHERE token=$1 FOR UPDATE',evidence['token'])
        if not batch['quiesced_at'] or not batch['dispatch_invalidated_at'] or evidence.get('quiesced_at')!=batch['quiesced_at'].isoformat():
            raise ValueError('Obtain a fresh bridge quiescence receipt first')
        if hashlib.sha256(batch['xml'].encode()).hexdigest()!=evidence['frozen_sha256']:
            raise ValueError('Evidence is for a different frozen payload')
        if datetime.fromisoformat(evidence['observed_at'])<batch['quiesced_at']:
            raise ValueError('Tally evidence predates bridge quiescence')
        if evidence.get('company')!=batch['company'] or evidence.get('tally_url')!=batch['tally_url']:
            raise ValueError('Tally evidence target differs from the batch')
        actual={}
        for voucher in vouchers(evidence['tally_xml']):
            rid=voucher.get('REMOTEID') or voucher.findtext('REMOTEID') or voucher.findtext('GUID')
            actual.setdefault(rid,[]).append(voucher)
        outcomes={}
        for expected in vouchers(batch['xml']):
            rid=expected.get('REMOTEID')
            transaction=int(rid.rsplit('-tx',1)[1])
            matches=actual.get(rid,[])
            if len(matches)==1 and signature(matches[0])==signature(expected):
                await conn.execute("UPDATE transactions SET tally_synced=1,tally_pushed_at=NOW(),tally_remote_id=$3,posting_batch_id=NULL,revision=revision+1 WHERE id=$1 AND posting_batch_id=$2",transaction,batch['token'],rid)
                outcomes[rid]='posted'
            elif not matches and evidence.get('complete_export') is True and evidence.get('tally_idle_confirmed') is True:
                await conn.execute('UPDATE transactions SET posting_batch_id=NULL,revision=revision+1 WHERE id=$1 AND posting_batch_id=$2',transaction,batch['token'])
                outcomes[rid]='proven_unsent'
            else:
                outcomes[rid]='locked'
        remaining=await conn.fetchval('SELECT count(*) FROM transactions WHERE posting_batch_id=$1',batch['token'])
        status='uncertain' if remaining else 'posted' if all(v=='posted' for v in outcomes.values()) else 'not_sent'
        result={'operator_reconciliation':{'outcomes':outcomes,'evidence_sha256':hashlib.sha256(json.dumps(evidence,sort_keys=True).encode()).hexdigest(),'actor':actor,'reason':reason}}
        await conn.execute('UPDATE bank_posting_batches SET status=$2,result=$3::jsonb,updated_at=NOW() WHERE token=$1',batch['token'],status,json.dumps(result))
        await conn.execute('UPDATE statements SET synced=(SELECT count(*) FROM transactions WHERE statement_id=$1 AND (tally_synced=1 OR tally_pushed_at IS NOT NULL)) WHERE id=$1',batch['statement_id'])
        await conn.execute('INSERT INTO operation_audit(action,actor,details) VALUES($1,$2,$3::jsonb)','posting_reconciled',actor,json.dumps({'token':batch['token'],'reason':reason,'evidence':evidence,'outcomes':outcomes}))
        return result


async def run(args):
    dsn=os.environ.get('ACCOUNTING_OPERATOR_DATABASE_URL')
    if not dsn:raise ValueError('Set ACCOUNTING_OPERATOR_DATABASE_URL explicitly')
    conn=await asyncpg.connect(dsn,command_timeout=60)
    try:
        if args.command=='preflight':
            async with conn.transaction(readonly=True):return await preflight(conn,Path(args.sources).resolve())
        if args.command=='status':
            async with conn.transaction(readonly=True):
                return {'operations':[dict(r) for r in await conn.fetch('SELECT * FROM operation_status ORDER BY name')],
                    'job_counts':[dict(r) for r in await conn.fetch('SELECT state,count(*) AS jobs FROM billing_jobs GROUP BY state ORDER BY state')],
                    'cleanup_backlog':await conn.fetchval("SELECT count(*) FROM statements WHERE deleted_at<NOW()-INTERVAL '30 days' AND source_purged_at IS NULL"),
                    'webhooks':[dict(r) for r in await conn.fetch("SELECT id,attempts FROM billing_webhooks WHERE state='review' ORDER BY id LIMIT 100")],
                    'checkouts':[dict(r) for r in await conn.fetch('SELECT id,attempts,state FROM billing_checkouts WHERE attempts>=8 ORDER BY id LIMIT 100')],
                    'changes':[dict(r) for r in await conn.fetch('SELECT firm_id,attempts,state FROM billing_changes WHERE attempts>=8 ORDER BY firm_id LIMIT 100')],
                    'mail':[dict(r) for r in await conn.fetch("SELECT id,attempts FROM mail_outbox WHERE state='review' ORDER BY id LIMIT 100")]}

        if not args.actor or not args.reason or len(args.reason.strip())<8:
            raise ValueError('Mutations require an operator identity and an audit reason of at least eight characters')
        if args.command=='reconcile':return await reconcile(conn,json.loads(Path(args.evidence).read_text()),args.actor,args.reason)
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(734193030)')
            if args.command in ('pause','resume'):
                await conn.execute('UPDATE operation_control SET mutations_paused=$1 WHERE id=1',args.command=='pause')
            elif args.command=='retry-billing':
                tables={'webhook':'billing_webhooks','checkout':'billing_checkouts','change':'billing_changes','mail':'mail_outbox'}
                table=tables[args.kind]
                column='id' if args.kind!='change' else 'firm_id'
                if args.kind=='webhook':query="UPDATE billing_webhooks SET state='pending',attempts=0,next_attempt=NOW() WHERE id::text=$1 AND state='review' RETURNING id"
                elif args.kind=='mail':query="UPDATE mail_outbox SET state='pending',attempts=0,next_attempt=NOW() WHERE id::text=$1 AND state='review' RETURNING id"
                else:query=f'UPDATE {table} SET attempts=0,checked_at=NULL WHERE {column}::text=$1 AND attempts>=8 RETURNING {column}'
                if not await conn.fetchval(query,args.reference):raise ValueError('No exhausted work matched')
            elif args.command=='assign-legacy-bridge':
                row=await conn.fetchrow('''UPDATE bank_posting_batches b SET bridge_id=f.id FROM firm_bridges f WHERE b.token=$1 AND b.bridge_id IS NULL
                    AND b.status IN ('posting','uncertain') AND f.id=$2::uuid AND f.firm_id=b.firm_id AND f.revoked_at IS NULL RETURNING b.token''',args.reference,args.bridge)
                if not row:raise ValueError('No legacy pending batch matched this firm bridge')
            await conn.execute('INSERT INTO operation_audit(action,actor,details) VALUES($1,$2,$3::jsonb)',args.command,args.actor,json.dumps({'reason':args.reason,'reference':args.reference}))
        return {'ok':True,'action':args.command}
    finally:await conn.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['preflight','status','pause','resume','retry-billing','assign-legacy-bridge','reconcile'])
    parser.add_argument('--sources',default='documents');parser.add_argument('--actor');parser.add_argument('--reason')
    parser.add_argument('--kind',choices=['webhook','checkout','change','mail']);parser.add_argument('--reference');parser.add_argument('--bridge');parser.add_argument('--evidence')
    print(json.dumps(asyncio.run(run(parser.parse_args())),indent=2,default=str))


if __name__=='__main__':main()
