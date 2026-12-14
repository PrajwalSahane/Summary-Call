"""Durable bank posting claims: a missing response never authorizes a second write."""
import json
import uuid
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from accounting.bank_review import transaction_direction
from accounting.imports import iso_date, money


class PostingConflict(ValueError):
    pass


async def initialize(pool):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193019)')
        await conn.execute('''
            ALTER TABLE transactions ADD COLUMN IF NOT EXISTS posting_batch_id TEXT;
            CREATE TABLE IF NOT EXISTS bank_posting_batches (
                token TEXT PRIMARY KEY,
                firm_id INTEGER NOT NULL REFERENCES firms(id),
                user_id INTEGER NOT NULL REFERENCES users(id),
                statement_id INTEGER NOT NULL,
                company_id INTEGER NOT NULL REFERENCES companies(id),
                company TEXT NOT NULL,
                tally_url TEXT NOT NULL,
                xml TEXT NOT NULL,
                snapshot JSONB NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('posting','uncertain','posted','not_sent')),
                result JSONB,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS bank_posting_pending
                ON bank_posting_batches(firm_id, statement_id, created_at)
                WHERE status IN ('posting','uncertain');
        ''')


def payload(row, *, include_xml=True):
    result = {key: row[key] for key in ('token', 'statement_id', 'company', 'tally_url', 'status')}
    snapshot = json.loads(row['snapshot']) if isinstance(row['snapshot'], str) else row['snapshot']
    result['transaction_ids'] = [entry['id'] for entry in snapshot]
    for key in ('created_at', 'updated_at'):
        result[key] = row[key].isoformat()
    if include_xml:
        result['xml'] = row['xml']
    return result


def validate_xml(xml, company, statement, rows):
    """Check the frozen browser voucher against the revision-locked bank records."""
    if not xml or len(xml.encode('utf-8')) > 12 * 1024 * 1024:
        raise ValueError('Bank posting XML must be nonempty and at most 12 MB')
    if '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
        raise ValueError('XML document type declarations are not allowed')
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError('Invalid bank posting XML') from exc
    companies = root.findall('.//SVCURRENTCOMPANY')
    if root.tag != 'ENVELOPE' or len(companies) != 1 or companies[0].text != company:
        raise ValueError('Posting XML must name the linked Tally company')
    if any(element.tag in ('LEDGER', 'STOCKITEM', 'GROUP', 'COMPANY') for element in root.iter()):
        raise ValueError('Create ledger masters separately before reserving bank vouchers')
    vouchers = root.findall('.//VOUCHER')
    expected = {f'pvs-stmt{statement}-tx{row["id"]}': row for row in rows}
    if len(vouchers) != len(expected):
        raise ValueError('Posting XML must contain exactly the selected transactions')
    seen = set()
    for voucher in vouchers:
        allowed = {'DATE', 'EFFECTIVEDATE', 'NARRATION', 'VOUCHERTYPENAME', 'PARTYLEDGERNAME',
            'REMOTEID', 'GUID', 'ALLLEDGERENTRIES.LIST'}
        if any(child.tag not in allowed for child in voucher) or any(
            len(voucher.findall(tag)) > 1 for tag in allowed - {'ALLLEDGERENTRIES.LIST'}):
            raise ValueError('Bank voucher XML contains unsupported or repeated fields')
        remote_id = voucher.get('REMOTEID')
        row = expected.get(remote_id)
        if row is None or remote_id in seen:
            raise ValueError('Posting XML contains duplicate or unexpected transaction IDs')
        seen.add(remote_id)
        if voucher.get('ACTION') != 'Create' or any(voucher.findtext(key) != remote_id for key in ('GUID', 'REMOTEID')):
            raise ValueError('Bank vouchers must use their stable transaction IDs and Create action')
        kind = row['tx_type']
        if kind in ('Contra Withdrawal', 'Contra Deposit'):
            kind = 'Contra'
        if voucher.get('VCHTYPE') != kind or voucher.findtext('VOUCHERTYPENAME') != kind:
            raise ValueError('Posting voucher type differs from the verified transaction')
        expected_date = iso_date(row['tx_date']).replace('-', '')
        if voucher.findtext('DATE') != expected_date or voucher.findtext('EFFECTIVEDATE', expected_date) != expected_date:
            raise ValueError('Posting date differs from the verified transaction')
        if (voucher.findtext('NARRATION') or '') != (row['narration'] or ''):
            raise ValueError('Posting narration differs from the verified transaction')
        entries = voucher.findall('ALLLEDGERENTRIES.LIST')
        if len(entries) != 2 or voucher.findall('.//ALLINVENTORYENTRIES.LIST') or voucher.findall('.//LEDGERENTRIES.LIST'):
            raise ValueError('A bank voucher must contain exactly two ledger entries')
        party = voucher.findtext('PARTYLEDGERNAME') or ''
        stored_party = (row['ledger'] or '').strip()
        # The existing bank builder suffixes primary-group names when creating a ledger.
        if party not in (stored_party, stored_party + ' A/c') or entries[0].findtext('LEDGERNAME') != party:
            raise ValueError('Posting party ledger differs from the verified transaction')
        bank = (entries[1].findtext('LEDGERNAME') or '').strip()
        if not bank or bank.casefold() == party.casefold():
            raise ValueError('Choose a distinct bank ledger for the bank voucher')
        withdrawal = transaction_direction(row) == 'Withdrawal'
        party_amount = abs(money(row['amount'])) * (-1 if withdrawal else 1)
        for entry, amount in zip(entries, (party_amount, -party_amount), strict=True):
            if sorted(child.tag for child in entry) != ['AMOUNT', 'ISDEEMEDPOSITIVE', 'LEDGERNAME']:
                raise ValueError('Bank ledger entries contain unsupported or repeated fields')
            try:
                actual_amount = Decimal(entry.findtext('AMOUNT') or '')
            except InvalidOperation as exc:
                raise ValueError('Invalid bank posting amount') from exc
            if not actual_amount.is_finite() or actual_amount != amount or entry.findtext('ISDEEMEDPOSITIVE') != ('Yes' if amount < 0 else 'No'):
                raise ValueError('Posting amounts or debit/credit signs differ from the verified transaction')


async def prepare(pool, firm, user, statement, revisions, company, tally_url, *, bridge_id=None, account_revision=None, duplicate_approval=None, include_sv_range=True):
    from accounting.bank_review import verified_row, require_current_validation

    if not revisions or len(revisions) > 5000 or any(key < 1 or value < 1 for key, value in revisions.items()):
        raise ValueError('Select between 1 and 5,000 transactions with valid revisions')
    company, tally_url = company.strip(), tally_url.strip()
    try:
        target = urlsplit(tally_url)
        valid_target = target.scheme in ('http', 'https') and target.hostname and target.port != 0
    except ValueError:
        valid_target = False
    if not company or not valid_target:
        raise ValueError('An explicit Tally company and HTTP server URL are required')
    ids = sorted(revisions)
    async with pool.acquire() as conn:
        async with conn.transaction():
            linked = await conn.fetchrow('''SELECT s.company_id,s.file_name,s.from_date,s.to_date,s.validation_status,s.validation_report_json,c.tally_company_name FROM statements s
                JOIN companies c ON c.id=s.company_id WHERE s.id=$1 AND c.firm_id=$2 FOR UPDATE OF s FOR SHARE OF c''', statement, firm)
            if not linked or (linked['tally_company_name'] or '').strip() != company:
                raise PostingConflict('Select the Tally company linked to this statement')
            from uuid import UUID
            bridges = await conn.fetch('SELECT id FROM firm_bridges WHERE firm_id=$1 AND revoked_at IS NULL ORDER BY created_at',firm)
            if bridge_id is None and len(bridges)==1:
                bridge_id=bridges[0]['id']
            elif bridge_id is not None:
                bridge_id=UUID(str(bridge_id))
            if bridge_id not in {r['id'] for r in bridges}:
                raise PostingConflict('Enroll and select an upgraded bridge before posting')
            from accounting.bank_accounts import require_account, check_duplicates
            account = await require_account(conn,statement,account_revision)
            await conn.execute('SELECT pg_advisory_xact_lock($1)',734200000+account['id'])
            if await conn.fetchval("SELECT 1 FROM billing_jobs WHERE statement_id=$1 AND kind='summary' AND state IN ('queued','processing')",statement):
                raise PostingConflict('Wait for the summary retry to finish before posting')
            require_current_validation(linked)
            from accounting.extraction_review import verify_source
            await verify_source(linked)
            rows = await conn.fetch('''SELECT * FROM transactions WHERE id=ANY($1::int[])
                AND statement_id=$2 AND company_id=$3 ORDER BY id FOR UPDATE''', ids, statement, linked['company_id'])
            if len(rows) != len(ids):
                raise PostingConflict('One or more selected transactions are unavailable')
            for row in rows:
                if row['revision'] != revisions[row['id']] or row['is_saved'] != 1:
                    raise PostingConflict('Reload and verify every selected transaction before posting')
                if row['posting_batch_id'] or row['tally_synced'] == 1 or row['tally_pushed_at']:
                    raise PostingConflict('A selected transaction is already posted or has a pending posting')
                verified_row(dict(row))
            from accounting.tally_xml import build_tally_xml, posting_options_from_account
            built = build_tally_xml([dict(row) for row in rows], **posting_options_from_account(
                account, company, linked, include_sv_range=include_sv_range))
            if built['bad_date_rows']:
                raise ValueError('One or more rows have no valid date')
            xml = built['xml']
            validate_xml(xml, company, statement, rows)
            for voucher in ET.fromstring(xml).findall('.//VOUCHER'):
                entries=voucher.findall('ALLLEDGERENTRIES.LIST')
                if entries[1].findtext('LEDGERNAME') != account['tally_ledger']:
                    raise PostingConflict('Posting bank ledger differs from the confirmed account mapping')
            await check_duplicates(conn,firm,user,statement,account,rows,duplicate_approval)
            token = str(uuid.uuid4())
            batch = await conn.fetchrow('''INSERT INTO bank_posting_batches
                (token,firm_id,user_id,statement_id,company_id,company,tally_url,xml,snapshot,status,bridge_id)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,'posting',$10) RETURNING *''',
                token, firm, user, statement, linked['company_id'], company, tally_url, xml,
                json.dumps([dict(row) for row in rows], default=str),bridge_id)
            await conn.execute('UPDATE bank_posting_batches SET account_snapshot=$2::jsonb WHERE token=$1',token,json.dumps(account))
            await conn.execute('''UPDATE transactions SET posting_batch_id=$1,revision=revision+1
                WHERE id=ANY($2::int[])''', token, ids)
            await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,transaction_id,action,details)
                SELECT $1,$2,$3,tx_id,'posting_started',$4::jsonb FROM unnest($5::int[]) AS tx_id''',
                firm, user, statement, json.dumps({'token': token, 'company': company, 'tally_url': tally_url}), ids)
            return payload(batch)


async def pending(pool, firm, statement):
    async with pool.acquire() as conn:
        rows = await conn.fetch('''SELECT * FROM bank_posting_batches WHERE firm_id=$1 AND statement_id=$2
            AND status IN ('posting','uncertain') ORDER BY created_at,token''', firm, statement)
    return [payload(row) for row in rows]


async def finish(pool, firm, user, statement, token, result, *, bridge_id=None):
    if bridge_id is None:
        raise PostingConflict("Only an enrolled bridge can report posting outcomes")
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.fetchrow('SELECT id FROM statements WHERE id=$1 FOR UPDATE', statement)
            batch = await conn.fetchrow('''SELECT * FROM bank_posting_batches WHERE token=$1
                AND firm_id=$2 AND statement_id=$3 FOR UPDATE''', token, firm, statement)
            if not batch or str(batch['bridge_id']) != str(bridge_id):
                raise PostingConflict('Posting batch not found')
            if not await conn.fetchval('SELECT 1 FROM firm_bridges WHERE id=$1 AND firm_id=$2 AND revoked_at IS NULL FOR SHARE',batch['bridge_id'],firm):
                raise PostingConflict('Bridge enrollment was revoked')
            if batch['dispatch_invalidated_at']:
                raise PostingConflict('Dispatch invalidated for operator reconciliation')
            if batch['status'] not in ('posting', 'uncertain'):
                return payload(batch, include_xml=False)
            frozen = payload(batch, include_xml=False)
            ids = frozen['transaction_ids']
            rows = await conn.fetch('''SELECT id FROM transactions WHERE posting_batch_id=$1
                ORDER BY id FOR UPDATE''', token)
            if [row['id'] for row in rows] != sorted(ids):
                raise PostingConflict('Posting records changed; inspect the frozen batch before recovery')
            data = result.get('data') if isinstance(result.get('data'), dict) else {}
            diagnostics = data.get('diagnostics') if isinstance(data.get('diagnostics'), dict) else {}
            created = diagnostics.get('created')
            clean_counts = all(type(diagnostics.get(key, 0)) is int and diagnostics.get(key, 0) == 0
                for key in ('errors', 'altered', 'deleted', 'cancelled'))
            confirmed = result.get('ok') is True and data.get('ok') is not False and not data.get('not_sent') \
                and not data.get('error') and not diagnostics.get('error_tag') \
                and type(created) is int and created == len(ids) and clean_counts
            not_sent = batch['status'] == 'posting' and result.get('ok') is False and data.get('ok') is not True \
                and data.get('not_sent') is True and type(created) is int and created == 0 and clean_counts
            status = 'posted' if confirmed else 'not_sent' if not_sent else 'uncertain'
            if status == 'posted':
                await conn.execute('''UPDATE transactions SET tally_synced=1,tally_pushed_at=NOW(),
                    tally_remote_id='pvs-stmt'||statement_id||'-tx'||id,posting_batch_id=NULL,revision=revision+1
                    WHERE posting_batch_id=$1''', token)
                await conn.execute('''UPDATE statements SET synced=(SELECT COUNT(*) FROM transactions
                    WHERE statement_id=$1 AND (tally_synced=1 OR tally_pushed_at IS NOT NULL)) WHERE id=$1''', statement)
                target = urlsplit(batch['tally_url'])
                await conn.execute('''INSERT INTO firm_tally_config(firm_id,host,port,last_sync)
                    VALUES($1,$2,$3,NOW()) ON CONFLICT(firm_id) DO UPDATE SET last_sync=EXCLUDED.last_sync''',
                    firm, target.hostname, target.port or (443 if target.scheme == 'https' else 80))
            elif status == 'not_sent':
                await conn.execute('''UPDATE transactions SET posting_batch_id=NULL,revision=revision+1
                    WHERE posting_batch_id=$1''', token)
            batch = await conn.fetchrow('''UPDATE bank_posting_batches SET status=$1,result=$2::jsonb,
                updated_at=NOW() WHERE token=$3 RETURNING *''', status, json.dumps(result), token)
            await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,transaction_id,action,details)
                SELECT $1,$2,$3,tx_id,$4,$5::jsonb FROM unnest($6::int[]) AS tx_id''',
                firm, user, statement, 'posting_' + status, json.dumps({'token': token, 'result': result}), ids)
            return payload(batch, include_xml=False)
