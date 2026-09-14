"""Local durable reservation journal: ambiguous writes cannot be automatically retried."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import xml.etree.ElementTree as ET


class PostingConflict(ValueError):
    pass


def journal_path():
    root = os.environ.get('LOCALAPPDATA') or str(Path.home() / '.local' / 'share')
    return Path(os.environ.get('TALLY_POSTING_JOURNAL') or Path(root) / 'PVS-Tally-Bridge' / 'posting.sqlite3')


def reserve(xml, url, path=None):
    if '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
        raise PostingConflict('XML document type declarations are not allowed')
    root = ET.fromstring(xml)
    vouchers = root.findall('.//VOUCHER')
    if not vouchers: return None, None
    company = (root.findtext('.//SVCURRENTCOMPANY') or '').strip()
    if not company: raise PostingConflict('Select an explicit Tally company before posting vouchers')
    ids = [v.get('REMOTEID') or v.findtext('REMOTEID') or v.findtext('GUID') for v in vouchers]
    if any(not value for value in ids) or len(ids) != len(set(ids)):
        raise PostingConflict('Every voucher must have a distinct stable REMOTEID')
    request_key = hashlib.sha256((url + '\n' + company + '\n' + xml).encode()).hexdigest()
    path = Path(path or journal_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=10) as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS postings (scope TEXT, remote_id TEXT, request_key TEXT, state TEXT, result TEXT, PRIMARY KEY(scope,remote_id))')
        conn.execute('BEGIN IMMEDIATE')
        scope = url + '\n' + company
        records = [conn.execute('SELECT request_key,state,result FROM postings WHERE scope=? AND remote_id=?', (scope, rid)).fetchone() for rid in ids]
        if any(records):
            if all(r and r[0] == request_key and r[1] == 'accepted' for r in records):
                return None, json.loads(records[0][2])
            raise PostingConflict('One or more vouchers were already sent or have an uncertain outcome. Check Tally; automatic repeat posting is blocked.')
        conn.executemany('INSERT INTO postings VALUES(?,?,?,\'pending\',NULL)', [(scope, rid, request_key) for rid in ids])
    return (str(path), scope, request_key), None


def finish(ticket, result):
    if not ticket: return
    path, scope, request_key = ticket
    with sqlite3.connect(path, timeout=10) as conn:
        conn.execute('UPDATE postings SET state=?,result=? WHERE scope=? AND request_key=?', ('accepted' if result.get('ok') else 'uncertain', json.dumps(result), scope, request_key))


def lookup(xml, url, path=None):
    """Read cached evidence only. This function never sends a voucher."""
    root = ET.fromstring(xml)
    company = (root.findtext('.//SVCURRENTCOMPANY') or '').strip()
    request_key = hashlib.sha256((url + '\n' + company + '\n' + xml).encode()).hexdigest()
    path = Path(path or journal_path())
    if not path.exists(): return None
    with sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=10) as conn:
        records = conn.execute('SELECT state,result FROM postings WHERE scope=? AND request_key=?', (url + '\n' + company, request_key)).fetchall()
    if records and all(r[0] == 'accepted' and r[1] for r in records):
        return json.loads(records[0][1])
    return None


def release_unsent(ticket):
    """Only for a connection failure before sending any request bytes."""
    if not ticket: return
    path, scope, request_key = ticket
    with sqlite3.connect(path, timeout=10) as conn:
        conn.execute("DELETE FROM postings WHERE scope=? AND request_key=? AND state='pending'", (scope, request_key))
