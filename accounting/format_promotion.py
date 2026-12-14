"""Confirm or revoke a learned statement layout from the review screen.

One explicit confirmation is enough. The reviewer has already corrected or
approved the statement, and this action re-runs the exact balance validator
before it records who confirmed which statement. The promoted config is
company-scoped. Revoking it stops later statements from taking that fast path.
It does not post vouchers and it does not turn a failed balance check into a pass.
"""
from datetime import datetime, timezone
import json

from accounting.bank_review import apply_extraction_checks, printed_statement_summary, revalidate_transactions, transaction_direction
from accounting.extraction_review import object_value, refresh

PASSING = ('PASSED OK', 'RECONCILED')
_VOUCHERS = ('Payment', 'Receipt', 'Contra', 'Journal', 'Sales', 'Purchase')


def _rows_for_validator(rows):
    prepared = []
    for row in rows:
        direction = 'Deposit' if transaction_direction(row) == 'Deposit' else 'Withdrawal'
        kind = (str(row.get('tx_type') or '').strip() or 'Payment')
        suggested = kind if kind in _VOUCHERS else ('Receipt' if direction == 'Deposit' else 'Payment')
        prepared.append({
            'Date': row.get('tx_date'),
            'Description': row.get('narration'),
            'Amount': row.get('amount'),
            'Balance': row.get('balance'),
            'Type': direction,
            'Suggested_VoucherType': suggested,
            'pdf_page': row.get('pdf_page'),
        })
    return prepared


def _recipe(report):
    recipe = (report.get('extraction') or {}).get('recipe') or {}
    if not isinstance(recipe, dict) or not recipe.get('recipe_id'):
        raise ValueError('This statement has no learned format to confirm')
    return recipe


def _passing_report(statement, rows):
    report = object_value(statement.get('validation_report_json'))
    summary = printed_statement_summary(report)
    raw = object_value(statement.get('raw_json'))
    original = raw.get('statement') if isinstance(raw.get('statement'), list) else None
    result = revalidate_transactions(_rows_for_validator(rows), summary, original, report)
    fresh = result['report']
    if fresh.get('status') not in PASSING:
        raise ValueError('Confirm a format only after the statement balances exactly')
    if any(isinstance(check, dict) and check.get('ok') is False and check.get('scope') != 'posting'
           for check in fresh.get('checks', {}).values()):
        raise ValueError('Confirm a format only after the statement balances exactly')
    return fresh


def _clear_format_issue(report, user_id, note, source_hash):
    recipe = _recipe(report)
    blockers = [item for item in recipe.get('blockers') or [] if item != 'recipe_verification_required']
    if blockers:
        raise ValueError('Resolve the remaining format issues before confirming this layout')
    recipe['blockers'] = []
    recipe['recipe_status'] = 'promoted'
    apply_extraction_checks(report, report['extraction'])
    for issue in report.get('review', {}).get('issues', []):
        if issue.get('reason') == 'recipe_verification_required' and issue.get('state') not in ('resolved', 'superseded'):
            issue['state'] = 'resolved'
            issue['resolution'] = {
                'type': 'source_reviewed', 'reason': note, 'user_id': user_id,
                'source_sha256': source_hash, 'at': datetime.now(timezone.utc).isoformat(),
            }
    refresh(report)
    return recipe


async def confirm_format(pool, firm, user_id, statement_id, note):
    note = (note or '').strip()
    if len(note) < 8:
        raise ValueError('Describe what you checked on the source statement (at least 8 characters)')
    async with pool.acquire() as conn, conn.transaction():
        statement = await conn.fetchrow('''SELECT s.* FROM statements s
            JOIN companies c ON c.id=s.company_id
            WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL AND c.deleted_at IS NULL
            FOR UPDATE OF s''', statement_id, firm)
        if not statement:
            raise ValueError('Statement unavailable')
        rows = [dict(row) for row in await conn.fetch(
            'SELECT * FROM transactions WHERE statement_id=$1 ORDER BY line_sort,id', statement_id)]
        if not rows:
            raise ValueError('Confirm a format only after the statement balances exactly')
        if any(row['posting_batch_id'] or row['tally_synced'] or row['tally_pushed_at'] for row in rows):
            raise ValueError('Posted or pending entries cannot change the learned format')
        report = _passing_report(statement, rows)
        recipe = _recipe(report)
        identifier = recipe['recipe_id']
        stored = await conn.fetchrow('''SELECT id,status,company_id FROM statement_recipes
            WHERE company_id=$1 AND id=$2 FOR UPDATE''', statement['company_id'], identifier)
        if not stored:
            raise ValueError('This format is not awaiting confirmation in this company')
        if stored['status'] == 'promoted':
            raise ValueError('This format is already confirmed')
        if stored['status'] != 'candidate':
            raise ValueError('This format was revoked or is not awaiting confirmation')
        source_hash = (report.get('review') or {}).get('source_sha256') or ''
        recipe = _clear_format_issue(report, user_id, note, source_hash)
        confirmed_at = datetime.now(timezone.utc).isoformat()
        pages = report.get('extraction', {}).get('page_count')
        details = {
            'statement_id': statement_id, 'user_id': user_id, 'source_sha256': source_hash,
            'validation_status': report['status'], 'page_count': pages, 'at': confirmed_at,
        }
        review_record = {**details, 'source_checked': True, 'notes': note}
        await conn.execute('''UPDATE statement_recipes SET status='promoted', reviews=$3::jsonb
            WHERE company_id=$1 AND id=$2''', statement['company_id'], identifier, json.dumps([review_record]))
        await conn.execute('''INSERT INTO statement_recipe_events(company_id,recipe_id,action,reviewer,details)
            VALUES($1,$2,'promoted',$3,$4::jsonb)''', statement['company_id'], identifier, str(user_id), json.dumps(details))
        await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,action,details)
            VALUES($1,$2,$3,'format_confirmed',$4::jsonb)''', firm, user_id, statement_id, json.dumps(details))
        await conn.execute('''UPDATE statements SET validation_status=$2, validation_report_json=$3,
            review_revision=review_revision+1 WHERE id=$1''', statement_id, report['status'], json.dumps(report, default=str))
    return {'recipe_id': identifier, 'status': 'promoted', 'statement_id': statement_id,
            'confirmed_by': user_id, 'confirmed_at': confirmed_at}


async def revoke_format(pool, firm, user_id, statement_id, note):
    note = (note or '').strip()
    if len(note) < 8:
        raise ValueError('Describe why this format confirmation is being revoked (at least 8 characters)')
    async with pool.acquire() as conn, conn.transaction():
        statement = await conn.fetchrow('''SELECT s.* FROM statements s
            JOIN companies c ON c.id=s.company_id
            WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL AND c.deleted_at IS NULL
            FOR UPDATE OF s''', statement_id, firm)
        if not statement:
            raise ValueError('Statement unavailable')
        report = object_value(statement['validation_report_json'])
        recipe = _recipe(report)
        identifier = recipe['recipe_id']
        stored = await conn.fetchrow('''SELECT id,status FROM statement_recipes
            WHERE company_id=$1 AND id=$2 FOR UPDATE''', statement['company_id'], identifier)
        if not stored or stored['status'] != 'promoted':
            raise ValueError('Only a format confirmed for this company can be revoked here')
        revoked_at = datetime.now(timezone.utc).isoformat()
        details = {'statement_id': statement_id, 'user_id': user_id, 'at': revoked_at, 'notes': note}
        await conn.execute('''UPDATE statement_recipes SET status='disabled' WHERE company_id=$1 AND id=$2''',
                           statement['company_id'], identifier)
        await conn.execute('''INSERT INTO statement_recipe_events(company_id,recipe_id,action,reviewer,details)
            VALUES($1,$2,'revoked',$3,$4::jsonb)''', statement['company_id'], identifier, str(user_id), json.dumps(details))
        await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,action,details)
            VALUES($1,$2,$3,'format_revoked',$4::jsonb)''', firm, user_id, statement_id, json.dumps(details))
        recipe['recipe_status'] = 'disabled'
        await conn.execute('''UPDATE statements SET validation_report_json=$2, review_revision=review_revision+1
            WHERE id=$1''', statement_id, json.dumps(report, default=str))
    return {'recipe_id': identifier, 'status': 'disabled', 'statement_id': statement_id,
            'revoked_by': user_id, 'revoked_at': revoked_at}
