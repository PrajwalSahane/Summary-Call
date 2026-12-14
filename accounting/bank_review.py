"""Bounded bank review reads and atomic, revision-checked transaction edits."""
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from pydantic_core import to_jsonable_python

from accounting.imports import iso_date
from AI.statement_math_validator import VALIDATOR_VERSION


class ReviewConflict(ValueError):
    pass


class ValidationConflict(ReviewConflict):
    def __init__(self, code='validation_required'):
        message = ('Resolve the statement discrepancies before verifying or posting entries.'
                   if code == 'validation_failed' else 'Recheck statement balances before verifying or posting entries.')
        super().__init__(message)
        self.detail = {'code': code, 'message': message, 'action': 'revalidate'}


def require_current_validation(statement):
    report = statement.get('validation_report_json') or {}
    if isinstance(report, str):
        try:
            report = json.loads(report)
        except ValueError:
            report = {}
    if (not isinstance(report, dict) or report.get('validator_version') != VALIDATOR_VERSION
            or statement.get('validation_status') not in ('PARTIAL', 'PASSED OK', 'RECONCILED', 'FAILED', 'BALANCES MATCH')):
        raise ValidationConflict()
    if report.get('status') != statement.get('validation_status'):
        raise ValidationConflict()
    from accounting.extraction_review import refresh
    if not refresh(report)['permission_to_post']:
        raise ValidationConflict('validation_failed')
    if not report.get('review') and report.get('extraction', {}).get('recipe', {}).get('blockers'):
        raise ValidationConflict('validation_failed')
    if report['status'] == 'FAILED' or any(isinstance(check, dict) and check.get('ok') is False and check.get('scope') != 'posting'
                                          for check in report.get('checks', {}).values()):
        raise ValidationConflict('validation_failed')


def statement_snapshot(statement):
    result = {key: statement.get(key) for key in
              ('bank_name', 'account_no', 'from_date', 'to_date', 'validation_status', 'validation_report_json', 'review_revision')}
    if isinstance(result['validation_report_json'], str):
        result['validation_report_json'] = json.loads(result['validation_report_json'])
    return result


async def invalidate_validation(conn, statements):
    await conn.execute("UPDATE statements SET validation_status='STALE' WHERE id=ANY($1::int[])", list(statements))


async def initialize(pool):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193019)')
        await conn.execute('''
            ALTER TABLE transactions ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1;
            ALTER TABLE transactions ADD COLUMN IF NOT EXISTS source_evidence JSONB NOT NULL DEFAULT '{}';
            ALTER TABLE statements ADD COLUMN IF NOT EXISTS review_revision INTEGER NOT NULL DEFAULT 1;
            ALTER TABLE statements ADD COLUMN IF NOT EXISTS original_extraction_json JSONB;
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
        if not await conn.fetchval("SELECT 1 FROM bank_migrations WHERE version='003'"):
            await conn.execute('ALTER TABLE bank_review_events ALTER COLUMN transaction_id DROP NOT NULL')
            await conn.execute("INSERT INTO bank_migrations(version,details) VALUES('003','{\"audit\":\"Statement-level review events\"}')")
        await conn.execute("INSERT INTO bank_migrations(version,details) VALUES('004','{\"review\":\"Source evidence and optimistic review revisions\"}') ON CONFLICT DO NOTHING")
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
BLANK_DETAILS = "(COALESCE(t.narration,'') !~ '[^[:space:]]' OR t.balance IS NULL)"
DETAILS_REVIEW = f"{BLANK_DETAILS} AND COALESCE(t.is_saved,0)=0 AND NOT {POSTED} AND t.posting_batch_id IS NULL"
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


def printed_statement_summary(report):
    """Read printed values, including reports saved before reversal totals were separated."""
    if 'normalized_summary' in report or report.get('checks', {}).get('summary_basis') == 'printed_source':
        return report.get('extracted_summary', {})
    evidence = report.get('extraction', {}).get('summary_evidence', {})
    return evidence.get('printed_summary') or report.get('extracted_summary', {})


def apply_extraction_checks(report, extraction):
    """Financial status and permission to post are separate checks."""
    report['extraction'] = extraction
    recipe = extraction.get('recipe', {})
    blockers = recipe.get('blockers', [])
    config_route = recipe.get('engine') == 'pdfplumber-1'
    if recipe:
        report['checks']['recipe_evidence'] = {'ok': not blockers, 'reasons': blockers,
                                              'scope': 'posting' if config_route else 'extraction'}
    if blockers and not config_route:
        report['status'] = 'FAILED'
    if config_route:
        # Only figures the statement actually printed can demote an exact result.
        names = ('total_debits', 'total_credits', 'closing_balance')
        printed = [name for name in names if report['checks'].get(name, {}).get('ok') is not None]
        mismatched = any(report['checks'].get(name, {}).get('ok') is False for name in printed)
        reconciled = (report['checks'].get('closing_balance', {}).get('ok') is True
                      or all(report['checks'].get(name, {}).get('ok') is True for name in ('total_debits', 'total_credits')))
        report['checks']['summary_totals'] = {'ok': True if printed and reconciled and not mismatched else False if mismatched else None}
        if (report['status'] == 'PARTIAL' and not mismatched and reconciled
                and not report.get('unresolved_mismatch_count')):
            report['status'] = 'PASSED OK'
        elif report['status'] not in ('FAILED', 'BALANCES MATCH') and (mismatched or (printed and not reconciled)):
            report['status'] = 'PARTIAL'


def revalidate_transactions(rows, summary, original_rows, previous_report):
    """Only reuse signed-column evidence when the complete financial sequence is unchanged."""
    from AI.statement_math_validator import validate_and_autocorrect
    from accounting.local_statement import _canonical_summary

    extraction = previous_report.get('extraction', {})
    has_reversals = (
        extraction.get('summary_evidence', {}).get('normalization') == 'signed_column_reversals'
        or (isinstance(original_rows, list)
            and any(isinstance(row, dict) and row.get('source_reversal') for row in original_rows))
    )
    printed = None
    evidence_matches = False
    if has_reversals:
        def signature(row):
            amount = Decimal(str(row['Amount']))
            balance = None if row.get('Balance') is None else Decimal(str(row['Balance']))
            if not amount.is_finite() or (balance is not None and not balance.is_finite()):
                raise ValueError('Non-finite source value')
            return iso_date(row['Date']), amount, balance, row['Type'], row.get('pdf_page')

        try:
            evidence_matches = (
                extraction.get('method') == 'local'
                and isinstance(original_rows, list)
                and len(rows) == len(original_rows)
                and any(row.get('source_reversal') for row in original_rows)
                and all(signature(current) == signature(original)
                        for current, original in zip(rows, original_rows))
            )
            if evidence_matches:
                source_rows = [
                    {'amount': Decimal(str(row['Amount'])), 'balance': row.get('Balance'),
                     'direction': row['Type'], 'source_reversal': row.get('source_reversal')}
                    for row in original_rows
                ]
                printed = summary
                summary = _canonical_summary(source_rows, {
                    key: Decimal(str(value)) if value is not None and key != 'transaction_count' else value
                    for key, value in summary.items()
                })
        except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
            evidence_matches = False
            printed = None

    activities = extraction.get('source_activities', [])
    activity_evidence_matches = True
    if activities:
        def financial(row):
            return (row.get('Date'), Decimal(str(row.get('Amount'))), row.get('Type'),
                    None if row.get('Balance') is None else Decimal(str(row['Balance'])))
        try:
            activity_evidence_matches = (isinstance(original_rows, list) and len(rows) == len(original_rows)
                and all(financial(current) == financial(original) for current, original in zip(rows, original_rows)))
            if activity_evidence_matches:
                rows = [{**row, 'source_order': original['source_order']} for row, original in zip(rows, original_rows)]
        except (KeyError, TypeError, ValueError, InvalidOperation):
            activity_evidence_matches = False
    result = validate_and_autocorrect(rows, summary, enable_autocorrect=False, printed_summary=printed,
        source_activities=activities if activity_evidence_matches else ())
    report = result['report']
    if not activity_evidence_matches:
        report['status'] = 'FAILED'
        report['checks']['source_activities'] = {'ok': False, 'reason': 'source_activity_evidence_changed'}
    report['checks'].setdefault('summary_basis', 'printed_source')
    if extraction:
        apply_extraction_checks(report, extraction)
    from accounting.extraction_review import object_value, refresh
    if previous_report.get('review'):
        report['review'] = object_value(previous_report['review'])
    refresh(report)
    report['source_summary'] = previous_report.get('source_summary', printed_statement_summary(previous_report))
    if previous_report.get('corrections'):
        report['historical_corrections'] = previous_report['corrections']
    elif previous_report.get('historical_corrections'):
        report['historical_corrections'] = previous_report['historical_corrections']
    if has_reversals:
        report['checks']['source_reversals'] = {'ok': bool(evidence_matches)}
        if not evidence_matches:
            report['status'] = 'FAILED'
            report['checks']['source_reversals']['reason'] = 'source_reversal_evidence_changed'
    return result


async def listing(pool, firm, statement, *, page=1, page_size=50, search='', status='',
                  ledger='', voucher_type='', date_from=None, date_to=None,
                  amount_min=None, amount_max=None, data_revision=None):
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
    elif status == 'missing_details': filters.append(DETAILS_REVIEW)
    if date_from: condition(f'{DATE_KEY}>=?', str(date_from))
    if date_to: condition(f'{DATE_KEY}<=?', str(date_to))
    if amount_min is not None: condition('abs(t.amount)>=?', Decimal(str(amount_min)))
    if amount_max is not None: condition('abs(t.amount)<=?', Decimal(str(amount_max)))
    match = ' AND '.join(filters) or 'TRUE'
    scope = 't.statement_id=$1 AND c.firm_id=$2 AND c.deleted_at IS NULL'
    async with pool.acquire() as conn:
        async with conn.transaction(isolation='repeatable_read', readonly=True):
            revision = await conn.fetchval('SELECT s.data_revision FROM statements s JOIN companies c ON c.id=s.company_id WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL',statement,firm)
            if revision is None or data_revision is not None and revision != data_revision:
                raise ReviewConflict('Statement changed. Reload from page one.')
            counts = await conn.fetchrow(f'''SELECT COUNT(*) AS entries,
                COUNT(*) FILTER(WHERE {match}) AS matching,
                COUNT(*) FILTER(WHERE ({match}) AND t.is_saved=1 AND NOT {POSTED} AND t.posting_batch_id IS NULL) AS matching_verified,
                COUNT(*) FILTER(WHERE COALESCE(t.is_saved,0)=0 AND NOT {POSTED}) AS pending,
                COUNT(*) FILTER(WHERE t.is_saved=1 AND NOT {POSTED} AND t.posting_batch_id IS NULL) AS verified,
                COUNT(*) FILTER(WHERE t.posting_batch_id IS NOT NULL AND NOT {POSTED}) AS posting,
                COUNT(*) FILTER(WHERE {POSTED}) AS posted,
                COUNT(*) FILTER(WHERE t.math_mismatch_flag=1) AS attention,
                COUNT(*) FILTER(WHERE {DETAILS_REVIEW}) AS missing_details,
                COALESCE(SUM(abs(t.amount)::numeric) FILTER(WHERE t.direction='Withdrawal'
                    OR (COALESCE(t.direction,'') NOT IN ('Withdrawal','Deposit') AND t.tx_type IN ('Payment','Contra Withdrawal'))),0)::text AS debits,
                COALESCE(SUM(abs(t.amount)::numeric) FILTER(WHERE t.direction='Deposit'
                    OR (COALESCE(t.direction,'') NOT IN ('Withdrawal','Deposit') AND t.tx_type IN ('Receipt','Contra Deposit'))),0)::text AS credits
                FROM transactions t JOIN companies c ON c.id=t.company_id WHERE {scope}''', *args)
            total = counts['matching']
            page = max(1, min(page, max(1, (total + page_size - 1) // page_size)))
            rows = await conn.fetch(f'''WITH ordered AS (
                SELECT {COLUMNS}, row_number() OVER (ORDER BY t.line_sort NULLS LAST,t.id)-1 AS validation_index
                FROM transactions t JOIN companies c ON c.id=t.company_id WHERE {scope}
                ) SELECT t.* FROM ordered t WHERE {match}
                ORDER BY t.line_sort NULLS LAST,t.id LIMIT ${len(args)+1} OFFSET ${len(args)+2}''',
                *args, page_size, (page-1)*page_size)
    return {'items': [unpack(row) for row in rows], 'total': total, 'page': page,
            'page_size': page_size, 'counts': dict(counts), 'data_revision': revision}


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
            locked_statements = await conn.fetch('''SELECT id,validation_status,validation_report_json,bank_account_id,deleted_at FROM statements
                WHERE id=ANY($1::int[]) ORDER BY id FOR UPDATE''',
                [row['statement_id'] for row in statements])
            if any(s['deleted_at'] for s in locked_statements):
                raise ReviewConflict('Restore this draft before editing it')
            if patch.get('is_saved') == 1:
                for statement in locked_statements:
                    from accounting.bank_accounts import require_account
                    await require_account(conn,statement["id"])
                    require_current_validation(statement)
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
                    if any(key in patch and patch[key] != row[key] for key in ('amount', 'balance', 'direction', 'tx_date')):
                        raise ValueError('Save changes to amounts or direction and recheck balances before verification')
                    verified_row({**dict(row), **patch})
            math_changed = [row['id'] for row in existing
                if any(key in patch and patch[key] != row[key] for key in ('amount', 'balance', 'direction', 'tx_date'))]
            affected = {row['statement_id'] for row in existing if delete or row['id'] in math_changed}
            if affected:
                await invalidate_validation(conn, affected)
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
            if delete or any(k != 'is_saved' for k in patch):
                from accounting.extraction_review import object_value, invalidate, save_review, refresh
                for statement in locked_statements:
                    report = object_value(statement['validation_report_json'])
                    invalidate(report, [r['id'] for r in existing if r['statement_id'] == statement['id']], patch, deleted=delete)
                    if statement['id'] in affected:
                        report['status'] = 'STALE'
                    current_rows = [dict(r) for r in await conn.fetch('SELECT id,narration,balance,source_evidence FROM transactions WHERE statement_id=$1',statement['id'])]
                    refresh(report,current_rows)
                    await save_review(conn, statement['id'], report)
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


async def sync_math_flags(conn, statement_id, updates):
    """Validation can change flags and revisions, never financial values or posted rows."""
    if not updates:
        return []
    return await conn.fetch("""UPDATE transactions t SET math_mismatch_flag=v.flag,
        revision=revision+1, is_saved=CASE WHEN v.flag=1 THEN 0 ELSE t.is_saved END
        FROM unnest($1::int[],$2::int[]) AS v(id,flag)
        WHERE t.id=v.id AND t.statement_id=$3 AND COALESCE(t.math_mismatch_flag,0)<>v.flag
        AND COALESCE(t.tally_synced,0)=0 AND t.tally_pushed_at IS NULL AND t.posting_batch_id IS NULL
        RETURNING t.id,t.revision,t.math_mismatch_flag""",
        [u['id'] for u in updates],[u['math_mismatch_flag'] for u in updates],statement_id)
