"""Bounded bank review reads and atomic, revision-checked transaction edits."""
import json
from datetime import date
from decimal import Decimal
from pydantic_core import to_jsonable_python

from accounting.imports import iso_date


class ReviewConflict(ValueError):
    pass


async def initialize(pool):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193019)')
        await conn.execute('''
            ALTER TABLE transactions ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1;
            CREATE TABLE IF NOT EXISTS bank_review_events (
                id BIGSERIAL PRIMARY KEY,
                firm_id INTEGER NOT NULL REFERENCES firms(id),
                user_id INTEGER NOT NULL REFERENCES users(id),
                statement_id INTEGER NOT NULL,
                transaction_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                details JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS bank_review_events_statement
                ON bank_review_events(firm_id, statement_id, id);
        ''')
    from accounting.bank_posting import initialize as initialize_posting
    await initialize_posting(pool)


# Normal imports use DD/MM/YYYY; the manual editor writes ISO. Unknown legacy dates
# remain visible without a date filter and must be corrected before verification.
DATE_KEY = """CASE
    WHEN t.tx_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN t.tx_date
    WHEN t.tx_date ~ '^\\d{2}/\\d{2}/\\d{4}$'
        THEN substr(t.tx_date,7,4)||'-'||substr(t.tx_date,4,2)||'-'||substr(t.tx_date,1,2)
    END"""
POSTED = "(COALESCE(t.tally_synced,0)=1 OR t.tally_pushed_at IS NOT NULL)"
COLUMNS = '''t.id,t.statement_id,t.tx_date,t.narration,t.cheque_no,t.tx_type,t.direction,
    t.amount,t.balance,t.ledger,t.clean_entity,t.math_corrected,t.original_amount,
    t.math_mismatch_flag,t.is_saved,t.tally_synced,t.tally_pushed_at,t.pdf_page,t.line_sort,t.revision,t.posting_batch_id'''


def unpack(row):
    return to_jsonable_python(dict(row))


def transaction_direction(row):
    direction = (row.get('direction') or '').strip()
    if direction in ('Withdrawal', 'Deposit'):
        return direction
    return {'Payment': 'Withdrawal', 'Receipt': 'Deposit',
        'Contra Withdrawal': 'Withdrawal', 'Contra Deposit': 'Deposit'}.get(row.get('tx_type'))


async def listing(pool, firm, statement, *, page=1, page_size=50, search='', status='',
                  ledger='', voucher_type='', date_from=None, date_to=None,
                  amount_min=None, amount_max=None):
    args = [statement, firm]
    filters = []

    def condition(sql, value):
        args.append(value)
        filters.append(sql.replace('?', f'${len(args)}'))

    if search.strip():
        condition("strpos(lower(concat_ws(' ',t.narration,t.ledger,t.cheque_no,t.tx_date)),lower(?))>0", search.strip())
    if ledger.strip():
        condition("strpos(lower(COALESCE(t.ledger,'')),lower(?))>0", ledger.strip())
    if voucher_type:
        condition('t.tx_type=?', voucher_type)
    if status == 'posted': filters.append(POSTED)
    elif status == 'verified': filters.append(f't.is_saved=1 AND NOT {POSTED} AND t.posting_batch_id IS NULL')
    elif status == 'pending': filters.append(f'COALESCE(t.is_saved,0)=0 AND NOT {POSTED}')
    elif status == 'attention': filters.append('t.math_mismatch_flag=1')
    if date_from: condition(f'{DATE_KEY}>=?', str(date_from))
    if date_to: condition(f'{DATE_KEY}<=?', str(date_to))
    if amount_min is not None: condition('abs(t.amount)>=?', Decimal(str(amount_min)))
    if amount_max is not None: condition('abs(t.amount)<=?', Decimal(str(amount_max)))
    match = ' AND '.join(filters) or 'TRUE'
    scope = 't.statement_id=$1 AND c.firm_id=$2'
    async with pool.acquire() as conn:
        async with conn.transaction(isolation='repeatable_read', readonly=True):
            counts = await conn.fetchrow(f'''SELECT COUNT(*) AS entries,
                COUNT(*) FILTER(WHERE {match}) AS matching,
                COUNT(*) FILTER(WHERE ({match}) AND t.is_saved=1 AND NOT {POSTED} AND t.posting_batch_id IS NULL) AS matching_verified,
                COUNT(*) FILTER(WHERE COALESCE(t.is_saved,0)=0 AND NOT {POSTED}) AS pending,
                COUNT(*) FILTER(WHERE t.is_saved=1 AND NOT {POSTED} AND t.posting_batch_id IS NULL) AS verified,
                COUNT(*) FILTER(WHERE t.posting_batch_id IS NOT NULL AND NOT {POSTED}) AS posting,
                COUNT(*) FILTER(WHERE {POSTED}) AS posted,
                COUNT(*) FILTER(WHERE t.math_mismatch_flag=1) AS attention,
                COALESCE(SUM(abs(t.amount)::numeric) FILTER(WHERE t.direction='Withdrawal'
                    OR (COALESCE(t.direction,'') NOT IN ('Withdrawal','Deposit') AND t.tx_type IN ('Payment','Contra Withdrawal'))),0)::text AS debits,
                COALESCE(SUM(abs(t.amount)::numeric) FILTER(WHERE t.direction='Deposit'
                    OR (COALESCE(t.direction,'') NOT IN ('Withdrawal','Deposit') AND t.tx_type IN ('Receipt','Contra Deposit'))),0)::text AS credits
                FROM transactions t JOIN companies c ON c.id=t.company_id WHERE {scope}''', *args)
            total = counts['matching']
            page = max(1, min(page, max(1, (total + page_size - 1) // page_size)))
            rows = await conn.fetch(f'''SELECT {COLUMNS} FROM transactions t
                JOIN companies c ON c.id=t.company_id WHERE {scope} AND ({match})
                ORDER BY t.line_sort NULLS LAST,t.id LIMIT ${len(args)+1} OFFSET ${len(args)+2}''',
                *args, page_size, (page-1)*page_size)
    return {'items': [unpack(row) for row in rows], 'total': total, 'page': page,
            'page_size': page_size, 'counts': dict(counts)}


def verified_row(row):
    try:
        parsed = iso_date(row.get('tx_date'))
        date.fromisoformat(parsed)
    except (ValueError, TypeError):
        raise ValueError('A valid transaction date is required before verification') from None
    if not (row.get('ledger') or '').strip():
        raise ValueError('Assign a ledger before verifying an entry')
    if not (row.get('tx_type') or '').strip():
        raise ValueError('Select a voucher type before verifying an entry')
    if not transaction_direction(row):
        raise ValueError('Select Debit or Credit before verifying an entry')
    amount = Decimal(str(row.get('amount') or 0))
    if not amount.is_finite() or abs(amount) < Decimal('0.005'):
        raise ValueError('A positive transaction amount is required before verification')
    if amount != amount.quantize(Decimal('0.01')):
        raise ValueError('Transaction amounts must have at most two decimal places before verification')
    if row.get('math_mismatch_flag') == 1:
        raise ValueError('Resolve the balance discrepancy before verifying this entry')


def normalize_changes(patch):
    """Shared field normalization for edits and newly submitted manual entries."""
    patch = dict(patch or {})
    allowed = {'tx_type','direction','ledger','is_saved','tx_date','narration','amount','balance','cheque_no'}
    if set(patch) - allowed:
        raise ValueError('Use supported transaction fields')
    if any(value is None and key != 'balance' for key, value in patch.items()):
        raise ValueError('Only the running balance can be cleared')
    if patch.get('tx_type') in ('Payment', 'Receipt'):
        patch['direction'] = 'Withdrawal' if patch['tx_type'] == 'Payment' else 'Deposit'
    if patch.get('tx_date'):
        patch['tx_date'] = iso_date(patch['tx_date'])
    if any(key != 'is_saved' for key in patch):
        patch.setdefault('is_saved', 0)
    for key in ('amount', 'balance'):
        if key in patch and patch[key] is not None:
            patch[key] = Decimal(str(patch[key]))
            if not patch[key].is_finite() or patch[key] != patch[key].quantize(Decimal('0.01')):
                raise ValueError('Use a finite amount with at most two decimal places')
    return patch


async def mutate(pool, firm, user, revisions, patch=None, *, delete=False):
    """Lock statements before their rows; reject partial/stale edits and posting claims."""
    ids = sorted(revisions)
    if not ids or len(ids) > 100:
        raise ValueError('Select between 1 and 100 entries and use supported fields')
    patch = normalize_changes(patch)
    if any(key < 1 or value < 1 for key, value in revisions.items()):
        raise ValueError('Valid entry IDs and revisions are required')
    if not patch and not delete:
        raise ValueError('No changes were supplied')
    async with pool.acquire() as conn:
        async with conn.transaction():
            statements = await conn.fetch('''SELECT DISTINCT t.statement_id FROM transactions t
                JOIN companies c ON c.id=t.company_id WHERE t.id=ANY($1::int[]) AND c.firm_id=$2''', ids, firm)
            await conn.fetch('''SELECT id FROM statements WHERE id=ANY($1::int[]) ORDER BY id FOR UPDATE''',
                [row['statement_id'] for row in statements])
            existing = await conn.fetch('''SELECT t.* FROM transactions t JOIN companies c ON c.id=t.company_id
                WHERE t.id=ANY($1::int[]) AND c.firm_id=$2 ORDER BY t.id FOR UPDATE OF t''', ids, firm)
            if len(existing) != len(ids):
                raise ReviewConflict('One or more entries are unavailable. Reload the statement.')
            for row in existing:
                if row['revision'] != revisions[row['id']]:
                    raise ReviewConflict('An entry was changed by another user. Reload before saving.')
                if row['tally_synced'] == 1 or row['tally_pushed_at']:
                    raise ReviewConflict('Posted entries are locked. Record a correction in Tally.')
                if row['posting_batch_id']:
                    raise ReviewConflict('This entry has a pending posting. Recover its result before editing.')
                if patch.get('is_saved') == 1:
                    if any(key in patch and patch[key] != row[key] for key in ('amount', 'balance', 'direction')):
                        raise ValueError('Save changes to amounts or direction and recheck balances before verification')
                    verified_row({**dict(row), **patch})
            math_changed = [row['id'] for row in existing
                if any(key in patch and patch[key] != row[key] for key in ('amount', 'balance', 'direction'))]
            if delete:
                updated = []
                await conn.execute('DELETE FROM transactions WHERE id=ANY($1::int[])', ids)
            else:
                params = list(patch.values())
                assignments = [f'{column}=${index}' for index, column in enumerate(patch, 1)]
                if math_changed:
                    params.append(math_changed)
                    assignments.append(f'math_mismatch_flag=CASE WHEN id=ANY(${len(params)}::int[]) THEN 1 ELSE math_mismatch_flag END')
                updated = await conn.fetch(f'''UPDATE transactions SET {','.join(assignments)},revision=revision+1
                    WHERE id=ANY(${len(params)+1}::int[]) RETURNING *''', *params, ids)
            details = [json.dumps({'before': unpack(row), 'changes': patch}, default=str) for row in existing]
            await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,transaction_id,action,details)
                SELECT $1,$2,u.statement_id,u.tx_id,$3,u.details::jsonb
                FROM unnest($4::int[],$5::int[],$6::text[]) AS u(statement_id,tx_id,details)''',
                firm, user, 'deleted' if delete else 'updated', [r['statement_id'] for r in existing], ids, details)
            await conn.execute('''UPDATE statements s SET total=a.total,saved=a.saved,pending=a.pending
                FROM (SELECT s2.id,COUNT(t.id) AS total,COUNT(t.id) FILTER(WHERE t.is_saved=1) AS saved,
                    COUNT(t.id) FILTER(WHERE COALESCE(t.is_saved,0)=0) AS pending
                    FROM statements s2 LEFT JOIN transactions t ON t.statement_id=s2.id
                    WHERE s2.id=ANY($1::int[]) GROUP BY s2.id) a WHERE s.id=a.id''',
                list({row['statement_id'] for row in existing}))
    return {'items': [unpack(row) for row in updated], 'updated': len(ids)}
