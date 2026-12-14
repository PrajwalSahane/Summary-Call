"""Operator-only snapshot and journal reconciliation; this command never imports vouchers.

Stop new Tally activity and wait for Tally's current import to finish before using
--tally-idle-confirmed. An empty export alone is never proof of non-dispatch.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import httpx

from cloud_posting import credentials,cloud_schema
from posting_guard import exclusive
from posting_journal import journal_path


async def snapshot(token,output,idle):
    config=credentials()
    headers={'Authorization':'Bearer '+config['credential']}
    endpoint=config['origin']+'/api/tally/bridge/batches/'+token
    with exclusive():
        with sqlite3.connect(journal_path()) as conn:
            cloud_schema(conn)
            conn.execute('INSERT INTO cloud_batches(token,quiesced) VALUES(?,1) ON CONFLICT(token) DO UPDATE SET quiesced=1',(token,))
        async with httpx.AsyncClient(timeout=120) as client:
            batch_response=await client.get(endpoint+'/inspect',headers=headers);batch_response.raise_for_status();batch=batch_response.json()
            receipt=await client.post(endpoint+'/quiesce',headers=headers);receipt.raise_for_status()
            xml=f'''<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>OperatorVouchers</ID></HEADER><BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{escape(batch['company'])}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME="OperatorVouchers"><TYPE>Voucher</TYPE><FETCH>REMOTEID,GUID,DATE,VOUCHERTYPENAME,PARTYLEDGERNAME,ALLLEDGERENTRIES.LIST,LEDGERENTRIES.LIST</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'''
            content=bytearray()
            async with client.stream('POST',batch['tally_url'],content=xml.encode(),headers={'Content-Type':'text/xml'}) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content)>50*1024*1024:raise ValueError('Tally export exceeds 50 MiB; narrow the Tally period and obtain operator review')
            text=content.decode('utf-8-sig')
            if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():raise ValueError('Unsafe Tally export')
            root=ET.fromstring(text)
            if root.find('.//LINEERROR') is not None or root.find('.//ERROR') is not None or root.find('.//COLLECTION') is None:
                raise ValueError('Tally did not return a complete voucher collection')
            # Preserve every voucher in the configured company/period; caller must verify period coverage.
            evidence={**receipt.json(),'company':batch['company'],'tally_url':batch['tally_url'],
                'frozen_sha256':hashlib.sha256(batch['xml'].encode()).hexdigest(),
                'observed_at':datetime.now(timezone.utc).isoformat(),'complete_export':False,
                'tally_idle_confirmed':bool(idle),'tally_xml':text,
                'operator_instruction':'Verify that this export covers every frozen voucher date before setting complete_export=true. Unmatched rows otherwise stay locked.'}
            Path(output).write_text(json.dumps(evidence,indent=2),encoding='utf-8')


async def apply_receipt(token):
    config=credentials()
    with exclusive():
        async with httpx.AsyncClient(timeout=30) as client:
            response=await client.get(config['origin']+'/api/tally/bridge/batches/'+token+'/reconciliation',headers={'Authorization':'Bearer '+config['credential']})
            response.raise_for_status();result=response.json()
        outcomes=result['operator_reconciliation']['outcomes']
        with sqlite3.connect(journal_path()) as conn:
            cloud_schema(conn)
            for remote,state in outcomes.items():
                if state=='proven_unsent':
                    conn.execute("DELETE FROM postings WHERE scope=? AND remote_id=? AND state IN ('pending','uncertain')",(result['scope'],remote))
            conn.execute('UPDATE cloud_batches SET quiesced=1,cloud_status=? WHERE token=?',('reconciled' if all(state!='locked' for state in outcomes.values()) else 'uncertain',token))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('token');parser.add_argument('--output');parser.add_argument('--tally-idle-confirmed',action='store_true');parser.add_argument('--apply-server-receipt',action='store_true')
    args=parser.parse_args()
    if args.apply_server_receipt:asyncio.run(apply_receipt(args.token))
    elif args.output:asyncio.run(snapshot(args.token,args.output,args.tally_idle_confirmed))
    else:parser.error('--output or --apply-server-receipt is required')


if __name__=='__main__':main()
