"""Evidence issues and posting eligibility, independent of financial reconciliation."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from decimal import Decimal
import json

VERSION = 1
TOTALS = ('opening_balance', 'closing_balance', 'total_debits', 'total_credits')
FINANCIAL_REASONS = {'running_balance_mismatch', 'printed_summary_mismatch',
                     'missing_independent_monetary_check', 'unverified_balance_span'}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(',', ':')).encode()).hexdigest()


def object_value(value):
    try:
        parsed = json.loads(value) if isinstance(value, str) and value else deepcopy(value or {})
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed,dict) else {}


def issue(source, reason, *, fields=(), rects=(), source_ids=(), actions=(), category='extraction'):
    from accounting.local_contract import _local_decimal, _valid_local_coordinate
    checked = []
    for rect in rects:
        if not isinstance(rect,dict) or type(rect.get('page')) is not int or not 1 <= rect['page'] <= 500:
            continue
        values = {k:_local_decimal(rect.get(k)) for k in ('x','y','w','h')}
        if all(_valid_local_coordinate(v,positive=k in ('w','h')) for k,v in values.items()) and values['x']+values['w'] <= Decimal('1.000001') and values['y']+values['h'] <= Decimal('1.000001'):
            checked.append(rect)
    rects = checked
    identity = [source, reason, sorted(fields), list(rects), sorted(source_ids)]
    return {'id': digest(identity)[:32], 'reason': reason, 'fields': list(fields),
            'source_rects': list(rects), 'source_ids': list(source_ids), 'transaction_ids': [],
            'severity': 'blocking', 'category': category, 'permitted_resolutions': list(actions),
            'state': 'open', 'resolution': None}


def build(candidate, source_hash):
    issues = []
    for row in candidate['transactions']:
        row['source_id'] = digest([source_hash, row['source_rects'], row.get('source_order')])[:32]
        for field in ('description', 'balance'):
            if row.get(field) is None or (field == 'description' and not row.get(field, '').strip()):
                issues.append(issue(source_hash, 'source_blank_optional_field', fields=[field],
                    rects=row['source_rects'], source_ids=[row['source_id']], actions=['confirm_blank', 'corrected']))
    unresolved = candidate.get('unresolved_regions', [])
    covered = set()
    covered_pages = set()
    for region in unresolved:
        reason = region['reason']
        covered.add(reason)
        covered_pages.update((r['page'], reason) for r in region.get('source_rects', []) if isinstance(r, dict) and 'page' in r)
        issues.append(issue(source_hash, reason, fields=region.get('fields', []),
            rects=region.get('source_rects', []), actions=['entries_supplied', 'not_transaction']))
    for page in candidate.get('pages', []):
        for reason in page.get('issues', []):
            if (page['page'], reason) not in covered_pages and reason not in FINANCIAL_REASONS:
                issues.append(issue(source_hash, reason, rects=[{'page':page['page'], 'x':0, 'y':0, 'w':1, 'h':1}],
                    actions=['entries_supplied', 'not_transaction']))
                covered.add(reason)
                covered_pages.add((page['page'], reason))
    for reason in candidate.get('reasons', []):
        if reason not in covered and reason not in FINANCIAL_REASONS:
            issues.append(issue(source_hash, reason, actions=['source_reviewed']))
    recipe = candidate.get('recipe_extraction', {})
    for reason in recipe.get('blockers', []):
        # Summary uncertainty is tracked per field below, never silently called absent.
        if reason in ('model_uncertain', 'summary_request_failed'):
            continue
        issues.append(issue(source_hash, reason, category='format', actions=['source_reviewed']))
    fields = deepcopy(recipe.get('summary_fields', {}))
    printed = candidate.get('summary_evidence', {}).get('printed_summary') or candidate.get('summary', {})
    for field in TOTALS:
        outcome = fields.setdefault(field, {'status':'not_found', 'evidence':[]})
        if printed.get(field) is not None:
            outcome.update(status='found', value=str(printed[field]), origin='printed')
        if outcome['status'] != 'found':
            issues.append(issue(source_hash, 'summary_' + outcome['status'], fields=[field],
                actions=['totals_unavailable', 'corrected'], category='summary'))
    return {'version':VERSION, 'revision':1, 'source_sha256':source_hash,
            'completeness':'incomplete' if any(i['category'] == 'extraction' for i in issues) else 'complete',
            'issues':list({i['id']:i for i in issues}.values()), 'summary_fields':fields}


def legacy(source_hash=None):
    return {'version':VERSION, 'revision':1, 'source_sha256':source_hash, 'completeness':'unknown',
            'issues':[issue(source_hash, 'legacy_evidence_unknown', actions=['source_reviewed'])], 'summary_fields':{}}


def tabular_review(summary, source_hash=None, *, balances_verified=None):
    """Review state for deterministic CSV/XLSX imports.

    Totals are only marked found when they are anchored by a running-balance
    column on every row (independently checked by the math validator);
    otherwise the usual summary_not_found issues remain open.
    """
    anchored = balances_verified if balances_verified is not None else (
        summary.get('opening_balance') is not None and summary.get('closing_balance') is not None)
    issues, fields = [], {}
    for field in TOTALS:
        value = summary.get(field)
        if anchored and value is not None:
            fields[field] = {'status': 'found', 'value': str(value), 'origin': 'tabular_rows', 'evidence': []}
        else:
            fields[field] = {'status': 'not_found', 'evidence': []}
            issues.append(issue(source_hash, 'summary_not_found', fields=[field], category='summary',
                                actions=['totals_unavailable', 'corrected']))
    return {'version': VERSION, 'revision': 1, 'source_sha256': source_hash, 'completeness': 'complete',
            'issues': issues, 'summary_fields': fields}


def refresh(report, rows=(), *, source_hash=None):
    """Compute live gates; no financial result can resolve a source coverage issue."""
    if not isinstance(report.get('review'),dict) or report['review'].get('version') != VERSION or not isinstance(report['review'].get('issues'),list):
        report['review'] = legacy(source_hash)
        for field in TOTALS:
            if report.get('extracted_summary', {}).get(field) is None:
                report['review']['issues'].append(issue(source_hash,'summary_not_found',fields=[field],category='summary',actions=['totals_unavailable','corrected']))
    review = report['review']
    existing_reasons={i['reason'] for i in review['issues']}
    for sheet in report.get('sheet_coverage',[]):
        reason='unparsed_sheet:'+sheet['sheet']
        if sheet.get('nonempty') and not sheet['parsed'] and reason not in existing_reasons:
            review['issues'].append(issue(review.get('source_sha256'),reason,actions=['not_transaction']))
    if source_hash and review.get('source_sha256') != source_hash:
        review['source_sha256'] = source_hash
        for item in review['issues']:
            item.update(state='open', resolution=None)
    if rows:
        known = {(tuple(i.get('transaction_ids',[])),tuple(i['fields'])) for i in review['issues']}
        for row in rows:
            for field,column in (('description','narration'),('balance','balance')):
                if column in row and (row[column] is None or (column == 'narration' and not str(row[column]).strip())) and ((row['id'],),(field,)) not in known:
                    evidence = object_value(row.get('source_evidence'))
                    new = issue(review.get('source_sha256'),'blank_optional_field',fields=[field],rects=evidence.get('source_rects',[]),source_ids=[evidence['source_id']] if evidence.get('source_id') else [],actions=['confirm_blank','corrected'])
                    new['id'] = digest([new['id'],row['id']])[:32]
                    new['transaction_ids'] = [row['id']]
                    # The extraction issue is bound to IDs at initial persistence below.
                    if not any(i.get('source_ids') == new['source_ids'] and new['source_ids'] and i['fields'] == new['fields'] for i in review['issues']):
                        review['issues'].append(new)
    values_by_id = {r['id']:{k:str(r[k]) if r.get(k) is not None and k in ('amount','balance') else r.get(k) for k in ('id','revision','tx_date','narration','amount','balance','direction','tx_type','ledger','cheque_no','pdf_page','tally_synced','tally_pushed_at','posting_batch_id')} for r in rows}
    by_source = {object_value(r.get('source_evidence')).get('source_id'):r['id'] for r in rows}
    for item in review['issues']:
        if rows and item.get('source_ids'):
            item['transaction_ids'] = [by_source[s] for s in item['source_ids'] if s in by_source]
        if rows:
            item['extracted_values'] = {str(i):values_by_id[i] for i in item['transaction_ids'] if i in values_by_id}
    by_id = {i['id']:i for i in review['issues']}
    for item in review['issues']:
        if item.get('superseded_by') and all(by_id.get(i,{}).get('state')=='resolved' for i in item['superseded_by']):
            item['state']='superseded'
        elif item.get('superseded_by'):
            item['state']='open'
        elif item.get('source_ids') and not item.get('transaction_ids') and item['permitted_resolutions']==['confirm_blank','corrected']:
            deletions=[i['id'] for i in review['issues'] if i['reason'].startswith('deleted_source_entry_')]
            if deletions:
                item['superseded_by']=deletions
                if all(by_id[i]['state']=='resolved' for i in deletions):
                    item['state']='superseded'
    if report.get('status') == 'BALANCES MATCH' and not any(item.get('reason') == 'confirm_balance_span' for item in review['issues']):
        review['issues'].append(issue(review.get('source_sha256'), 'confirm_balance_span', category='summary', actions=['source_reviewed']))
    opened = [i for i in review['issues'] if i['state'] not in ('resolved','superseded')]
    review['completeness'] = ('unknown' if any(i['reason'] == 'legacy_evidence_unknown' for i in opened)
                              else 'incomplete' if any(i['category'] == 'extraction' for i in opened) else 'complete')
    contradictions = [name for name, c in report.get('checks', {}).items()
                      if isinstance(c, dict) and c.get('ok') is False and c.get('scope') != 'posting']
    if report.get('status') == 'FAILED' and not contradictions:
        contradictions = ['financial_validation_failed']
    stale = report.get('status') == 'STALE'
    review['financial_reconciliation'] = 'stale' if stale else 'contradictory' if contradictions else report.get('status', 'unknown')
    review['posting_blockers'] = [i['id'] for i in opened] + contradictions + (['revalidation_required'] if stale else [])
    review['permission_to_post'] = not review['posting_blockers']
    unavailable = any(i.get('resolution', {}).get('type') == 'totals_unavailable' for i in review['issues'] if i.get('resolution'))
    review['label'] = ('Blocked review draft' if review['posting_blockers'] else
                       'Reviewed — totals unavailable' if unavailable else 'Reviewed' if any(i.get('resolution') for i in review['issues']) else 'Passed')
    review['open_count'] = len(opened)
    return review


def invalidate(report, ids, fields, *, deleted=False):
    review = report.get('review')
    if not review:
        return
    mapped = {'narration':'description', 'tx_date':'date'}
    changed = {mapped.get(f,f) for f in fields}
    financial = bool(changed & {'amount', 'balance', 'direction', 'date'}) or deleted
    for item in review['issues']:
        linked = bool(set(item.get('transaction_ids', [])) & set(ids))
        if (linked and (deleted or not item['fields'] or changed.intersection(item['fields']))) or (financial and not item.get('source_ids')):
            item.update(state='open', resolution=None)
    if deleted:
        for transaction_id in ids:
            deletion = issue(review.get('source_sha256'), f'deleted_source_entry_{transaction_id}', actions=['entries_supplied', 'not_transaction'])
            for previous in review['issues']:
                if transaction_id in previous.get('transaction_ids',[]) and set(previous['permitted_resolutions']) <= {'confirm_blank','corrected'}:
                    previous.setdefault('superseded_by',[]).append(deletion['id'])
            review['issues'].append(deletion)
    review['revision'] += 1
    refresh(report)


def resolution(item, kind, reason, user, revision, source_hash, transaction_ids):
    if kind not in item['permitted_resolutions']:
        raise ValueError('This action cannot resolve this issue')
    if not source_hash or len(reason.strip()) < 8:
        raise ValueError('Check the source document and explain your decision (at least 8 characters)')
    return {'type':kind, 'reason':reason.strip(), 'user_id':user, 'revision':revision,
            'source_sha256':source_hash, 'fields':item['fields'], 'transaction_ids':transaction_ids,
            'at':datetime.now(timezone.utc).isoformat()}


async def read(pool, firm, statement, *, page=None, page_size=50, state="all", data_revision=None):
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        row = await conn.fetchrow('''SELECT s.* FROM statements s JOIN companies c ON c.id=s.company_id
            WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL AND c.deleted_at IS NULL''', statement, firm)
        if not row:
            raise ValueError('Statement unavailable')
        report = object_value(row['validation_report_json'])
        report['status'] = row['validation_status']
        rows = [dict(r) for r in await conn.fetch('SELECT * FROM transactions WHERE statement_id=$1', statement)]
        result = refresh(report, rows)
        result['revision'] = row['review_revision']
        result['data_revision'] = row['data_revision']
        if data_revision is not None and data_revision != row['data_revision']:
            from accounting.bank_review import ReviewConflict
            raise ReviewConflict('Statement changed. Reload issues from page one.')
        if page is not None:
            items = [i for i in result['issues'] if state == 'all' or i['state'] not in ('resolved','superseded')]
            result.update(total=len(items),page=page,page_size=page_size,issues=items[(page-1)*page_size:page*page_size])
            result.pop('posting_blockers',None)
        return result


async def save_review(conn, statement, report):
    await conn.execute('''UPDATE statements SET validation_report_json=$2,review_revision=review_revision+1
        WHERE id=$1''', statement, json.dumps(report, default=str))


async def resolve(pool, firm, user, statement, expected_revision, issue_id, kind, reason, transaction_ids, source_checked):
    import asyncio
    from pathlib import Path
    from settings import get_settings
    from accounting.bank_review import ReviewConflict
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow('''SELECT s.* FROM statements s JOIN companies c ON c.id=s.company_id
            WHERE s.id=$1 AND c.firm_id=$2 FOR UPDATE OF s''', statement, firm)
        if not current or current['review_revision'] != expected_revision:
            raise ReviewConflict('Review changed or is unavailable. Reload before confirming.')
        rows = [dict(r) for r in await conn.fetch('SELECT * FROM transactions WHERE statement_id=$1 ORDER BY id FOR UPDATE', statement)]
        if any(r['posting_batch_id'] for r in rows):
            raise ReviewConflict('Pending entries are locked')
        if not source_checked:
            raise ValueError('Confirm that you checked the source document')
        root = Path(get_settings().DOCS_DIR).resolve()
        path = (root / current['file_name']).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Source document is unavailable')
        source_hash = await asyncio.to_thread(lambda: hashlib.sha256(path.read_bytes()).hexdigest())
        report = object_value(current['validation_report_json'])
        review = refresh(report, rows)
        if review.get('source_sha256') and review['source_sha256'] != source_hash:
            raise ReviewConflict('Source changed. Re-extract the statement before reviewing.')
        review['source_sha256'] = source_hash
        item = next((i for i in review['issues'] if i['id'] == issue_id), None)
        if not item or item['state'] == 'resolved':
            raise ReviewConflict('Issue changed. Reload before confirming.')
        if any((r['tally_synced'] or r['tally_pushed_at']) and r['id'] in item['transaction_ids'] for r in rows):
            raise ReviewConflict('Posted entries are locked')
        selected = [r for r in rows if r['id'] in transaction_ids]
        if any(r['tally_synced'] or r['tally_pushed_at'] for r in selected):
            raise ReviewConflict('Posted entries are locked')
        if len(selected) != len(set(transaction_ids)):
            raise ValueError('Use transaction IDs from this statement')
        if kind == 'entries_supplied':
            if not selected:
                raise ValueError('Add or correct the missing entries and link them to this source region')
            from accounting.imports import iso_date
            from datetime import date
            from decimal import Decimal
            for r in selected:
                date.fromisoformat(iso_date(r['tx_date']))
                if Decimal(str(r['amount'])) <= 0 or r['direction'] not in ('Withdrawal','Deposit'):
                    raise ValueError('Linked entries require valid financial fields')
            item['transaction_ids'] = list(transaction_ids)
        elif kind == 'confirm_blank':
            if not item.get('transaction_ids'):
                raise ValueError('The affected transaction is no longer available')
            for r in rows:
                if r['id'] in item['transaction_ids']:
                    if ('description' in item['fields'] and r['narration'] and r['narration'].strip()) or ('balance' in item['fields'] and r['balance'] is not None):
                        raise ValueError('This field is populated; use the correction action')
        elif kind == 'corrected':
            linked = [r for r in rows if r['id'] in item['transaction_ids']]
            if item['category'] == 'summary':
                printed = report.get('extracted_summary', {})
                if any(printed.get(f) is None for f in item['fields']):
                    raise ValueError('Enter the printed summary value and revalidate first')
            elif not linked or any(r['narration'] is None or not r['narration'].strip() for r in linked if 'description' in item['fields']) or any(r['balance'] is None for r in linked if 'balance' in item['fields']):
                raise ValueError('Correct the affected fields before resolving the issue')
        elif kind == 'totals_unavailable':
            if any(report.get('extracted_summary', {}).get(f) is not None for f in item['fields']):
                raise ValueError('A printed value is present; resolve the disagreement instead')
            if report.get('status') in ('STALE','FAILED'):
                raise ValueError('Revalidate and resolve financial contradictions first')
        item['resolution'] = resolution(item, kind, reason, user, expected_revision + 1, source_hash, item['transaction_ids'])
        item['state'] = 'resolved'
        review['revision'] = expected_revision + 1
        refresh(report, rows)
        await save_review(conn, statement, report)
        await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,transaction_id,action,details)
            VALUES($1,$2,$3,NULL,'source_issue_resolved',$4::jsonb)''', firm,user,statement,
            json.dumps({'issue_id':issue_id, **item['resolution']}))
        return review


async def retry_summary(pool, firm, user, statement, expected_revision, *, job_id=None):
    if job_id is None:
        return await queue_summary(pool,firm,user,statement,expected_revision)
    from pathlib import Path
    from settings import get_settings
    from accounting.bank_review import ReviewConflict, revalidate_transactions, printed_statement_summary
    from accounting.config_extraction import summary_only
    from accounting.recipe_extraction import summary_fields
    from accounting.statement_hints import merge_summaries
    from decimal import Decimal
    # The durable job owns provider admission; revisions fence the returned result.
    async with pool.acquire() as conn, conn.transaction():
        from accounting.durable_jobs import ensure_current
        await ensure_current(conn,job_id)
        current = await conn.fetchrow('''SELECT s.* FROM statements s JOIN companies c ON c.id=s.company_id
            WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL AND c.deleted_at IS NULL FOR UPDATE OF s''',statement,firm)
        if not current or current['review_revision'] != expected_revision:
            raise ReviewConflict('Review changed. Reload before retrying.')
        if await conn.fetchval('SELECT EXISTS(SELECT 1 FROM transactions WHERE statement_id=$1 AND (posting_batch_id IS NOT NULL OR tally_synced=1 OR tally_pushed_at IS NOT NULL))',statement):
            raise ReviewConflict('Posted or pending entries are locked')
        root = Path(get_settings().DOCS_DIR).resolve()
        path = (root/current['file_name']).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Source document is unavailable')
        if object_value(current['validation_report_json']).get('review', {}).get('source_sha256'):
            await verify_source(current)
        await conn.execute('UPDATE statements SET review_revision=review_revision+1 WHERE id=$1',statement)
        await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,transaction_id,action,details)
            VALUES($1,$2,$3,NULL,'summary_retry_requested',$4::jsonb)''',firm,user,statement,json.dumps({'revision':expected_revision+1}))
    hints, records = None, []
    try:
        hints, records = await summary_only(path,current['company_id'],pool,cache_tag=f'review:{statement}:{expected_revision}',records=records)
    except Exception:
        pass
    async with pool.acquire() as conn, conn.transaction():
        from accounting.durable_jobs import ensure_current
        await ensure_current(conn,job_id)
        latest = await conn.fetchrow('SELECT * FROM statements WHERE id=$1 FOR UPDATE',statement)
        if await conn.fetchval('SELECT 1 FROM transactions WHERE statement_id=$1 AND (posting_batch_id IS NOT NULL OR tally_synced=1 OR tally_pushed_at IS NOT NULL) LIMIT 1',statement):
            raise ReviewConflict('Posting state changed during summary retry')
        if latest['deleted_at'] or latest['review_revision'] != expected_revision + 1:
            raise ReviewConflict('Statement changed during summary retry. Transactions and summary were not overwritten.')
        previous = object_value(latest['validation_report_json'])
        raw = object_value(latest['raw_json'])
        rows = [dict(r) for r in await conn.fetch('SELECT * FROM transactions WHERE statement_id=$1 ORDER BY line_sort,id FOR UPDATE',statement)]
        summary = {k:Decimal(str(v)) if v is not None and k in TOTALS else v for k,v in printed_statement_summary(previous).items()}
        conflict = None
        if hints:
            try:
                target = {'summary':summary.copy()}
                merge_summaries(target, [], hints)
                summary = target['summary']
            except ValueError:
                conflict = 'native_model_summary_disagreement'
        validator_rows = [{'Date':r['tx_date'], 'Description':r['narration'], 'Amount':r['amount'], 'Balance':r['balance'],
                           'Type':r['direction'], 'pdf_page':r['pdf_page']} for r in rows]
        validation = revalidate_transactions(validator_rows,summary,raw.get('statement'),previous)
        report = validation['report']
        from accounting.bank_review import sync_math_flags
        changed = await sync_math_flags(conn,statement,[{'id':r['id'],'math_mismatch_flag':int(v.get('Math_Mismatch_Flag') or 0)} for r,v in zip(rows,validation['transactions'])])
        review = refresh(report,rows)
        for item in review['issues']:
            if item['category'] == 'summary':
                item.update(state='open',resolution=None)
        outcomes = summary_fields(hints or {},failed=hints is None)
        for field in TOTALS:
            if summary.get(field) is not None:
                outcomes[field].update(status='found',value=str(summary[field]),origin=previous.get('review',{}).get('summary_fields',{}).get(field,{}).get('origin','printed'))
        review['summary_fields'] = outcomes
        report.setdefault('extraction',{}).setdefault('recipe',{})['summary_fields'] = outcomes
        review['issues'] = [i for i in review['issues'] if i['category'] != 'summary']
        for field in TOTALS:
            if summary.get(field) is None:
                review['issues'].append(issue(review['source_sha256'],'summary_'+outcomes[field]['status'],fields=[field],
                    category='summary',actions=['totals_unavailable','corrected']))
        if conflict:
            review['issues'].append(issue(review['source_sha256'],conflict,fields=TOTALS,category='summary',actions=['corrected']))
        review['summary_retry'] = {'status':'request_failed' if hints is None else 'complete','records':records}
        review['revision'] = expected_revision + 2
        refresh(report,rows)
        await save_review(conn,statement,report)
        from accounting.layout_guidance import public_record
        stages = [public_record(r) for r in records]
        tokens = {key:sum(s['tokens'].get(key) or 0 for s in stages) for key in ('prompt','output','thinking')}
        await conn.execute('''UPDATE statements SET validation_status=$2,
            extracted_total_debits=$3,extracted_total_credits=$4,extracted_closing_balance=$5,
            genai_prompt_tokens=COALESCE(genai_prompt_tokens,0)+$6,genai_output_tokens=COALESCE(genai_output_tokens,0)+$7,
            genai_thinking_tokens=COALESCE(genai_thinking_tokens,0)+$8,
            saved=(SELECT COUNT(*) FROM transactions WHERE statement_id=$1 AND is_saved=1),
            pending=(SELECT COUNT(*) FROM transactions WHERE statement_id=$1 AND COALESCE(is_saved,0)=0) WHERE id=$1''',
            statement,report['status'],summary.get('total_debits'),summary.get('total_credits'),summary.get('closing_balance'),
            tokens['prompt'],tokens['output'],tokens['thinking'])
        await conn.execute('''INSERT INTO bank_review_events(firm_id,user_id,statement_id,transaction_id,action,details)
            VALUES($1,$2,$3,NULL,'summary_retry_finished',$4::jsonb)''',firm,user,statement,json.dumps({'status':review['summary_retry']['status'],'revision':review['revision'],'changed_flags':[dict(r) for r in changed]}))
        return review


async def verify_source(statement):
    """An approval belongs to the exact stored source, including at posting time."""
    import asyncio
    from pathlib import Path
    from settings import get_settings
    from accounting.bank_review import ReviewConflict
    report = object_value(statement.get('validation_report_json'))
    expected = report.get('review',{}).get('source_sha256')
    if not expected:
        raise ReviewConflict('Check the source statement before posting')
    root = Path(get_settings().DOCS_DIR).resolve()
    path = (root/(statement.get('file_name') or '')).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ReviewConflict('Source statement is unavailable; posting is blocked')
    actual = await asyncio.to_thread(lambda:hashlib.sha256(path.read_bytes()).hexdigest())
    if actual != expected:
        raise ReviewConflict('Source statement changed; previous approvals no longer apply')


async def queue_summary(pool,firm,user,statement,expected_revision):
    from accounting import entitlements as ent
    from accounting.bank_review import ReviewConflict
    from pathlib import Path
    from settings import get_settings
    from accounting.processing import source_pages
    import asyncio
    async with pool.acquire() as conn,conn.transaction(),ent.bound(conn):
        await ent.lock(conn,firm)
        current=await conn.fetchrow('SELECT s.* FROM statements s JOIN companies c ON c.id=s.company_id WHERE s.id=$1 AND c.firm_id=$2 AND s.deleted_at IS NULL FOR UPDATE OF s',statement,firm)
        if not current or current['review_revision']!=expected_revision:
            raise ReviewConflict('Review changed; reload before retrying')
        if await conn.fetchval("SELECT 1 FROM billing_jobs WHERE statement_id=$1 AND kind='summary' AND state IN ('queued','processing')",statement):
            raise ReviewConflict('A summary retry is already active')
        if await conn.fetchval('SELECT 1 FROM transactions WHERE statement_id=$1 AND (posting_batch_id IS NOT NULL OR tally_synced=1 OR tally_pushed_at IS NOT NULL) LIMIT 1',statement):
            raise ReviewConflict('Posted or pending entries are locked')
        path=(Path(get_settings().DOCS_DIR)/current['file_name']).resolve()
        if not path.is_relative_to(Path(get_settings().DOCS_DIR).resolve()) or path.suffix.lower()!='.pdf':
            raise ValueError('Summary retry requires an available PDF source')
        raw=await asyncio.to_thread(path.read_bytes)
        pages=await asyncio.to_thread(source_pages,raw,path.name)
        job,fresh=await ent.admit(pool,firm,user,current['company_id'],f'summary:{statement}:{expected_revision}',digest([statement,expected_revision]),'summary',pages,0)
        if not fresh:
            return ent.public_job(job)
        result=await conn.fetchrow("UPDATE billing_jobs SET state='queued',statement_id=$2,input_manifest=$3::jsonb WHERE id=$1 RETURNING *",job['id'],statement,json.dumps({'expected_revision':expected_revision}))
        return ent.public_job(result)
