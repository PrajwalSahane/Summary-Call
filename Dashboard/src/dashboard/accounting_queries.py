"""Database aggregates and bounded pages for the live accounting source."""
from datetime import datetime, timezone

from dashboard.accounting_source import _read_rows
from dashboard.analytics import summarize, resources


AGGREGATES = '''COUNT(*) AS runs,COUNT(DISTINCT (firm_id,company_id,source_id)) AS documents,
            COALESCE(SUM(pages),0) AS pages,COUNT(pages) AS pages_known_runs,
            COALESCE(SUM(input_tokens),0) AS input_tokens,COALESCE(SUM(output_tokens),0) AS output_tokens,
            COALESCE(SUM(thinking_tokens),0) AS thinking_tokens,COALESCE(SUM(cost_usd),0) AS cost_usd,
            COALESCE(SUM(unknown_cost_records),0) AS unknown_cost_records,COALESCE(SUM(requests),0) AS requests,
            COALESCE(SUM(cached_stages),0) AS cached_stages,
            COUNT(*) FILTER(WHERE status IN ('complete','review')) AS successful,COUNT(*) FILTER(WHERE status='failed') AS failed,
            COUNT(*) FILTER(WHERE status='processing') AS processing,COUNT(*) FILTER(WHERE status='cancelled') AS cancelled,
            COUNT(*) FILTER(WHERE tokens_complete) AS tokens_complete_runs,
            COUNT(*) FILTER(WHERE cost_complete) AS cost_complete_runs,MIN(started_at) AS first,MAX(started_at) AS last'''

class AccountingQuery:
    def __init__(self,scopes,**filters):
        self.params=[]
        clauses=[]
        def add(sql,value):
            self.params.append(value)
            clauses.append(sql.replace('?',f'${len(self.params)}'))
        if scopes is not None:
            add('r.firm_id::text=ANY(?::text[])',sorted(scopes))
        for key,column in [('customer','r.firm_id::text'),('company','r.company_id::text'),('input_type','r.input_type'),('status','r.status')]:
            if filters.get(key): add(column+'=?',filters[key])
        for key,op in [('start','>='),('end','<')]:
            if filters.get(key): add('r.started_at'+op+'?',datetime.fromisoformat(filters[key]).replace(tzinfo=timezone.utc))
        if filters.get('search'): add("strpos(lower(concat_ws(' ',r.id,r.filename,r.customer,r.company)),lower(?))>0",filters['search'])
        if filters.get('model'): add('EXISTS(SELECT 1 FROM accounting_usage_calls c WHERE c.run_id=r.id AND c.model=?)',filters['model'])
        self.where=' AND '.join(clauses) or 'TRUE'

    async def rows(self,sql,*extra):
        return await _read_rows(sql.replace('{where}',self.where),*self.params,*extra)

    async def counts(self,group=None,limit=366):
        columns={'day':"to_char(started_at AT TIME ZONE 'UTC','YYYY-MM-DD')",'firm':'firm_id::text','status':'status','route':'route','persistence':'persistence','input_type':'input_type'}
        expression=columns.get(group)
        prefix=f'{expression} AS key,MAX(customer) AS name,' if expression else ''
        ending=f' GROUP BY {expression} ORDER BY {expression} LIMIT {int(limit)}' if expression else ''
        return await self.rows('SELECT '+prefix+AGGREGATES+' FROM accounting_usage_runs r WHERE {where}'+ending)

    async def grouped_counts(self):
        day="to_char(started_at AT TIME ZONE 'UTC','YYYY-MM-DD')"
        dimensions=['status','route','persistence','input_type',day,'firm_id::text']
        names=['status','route','persistence','input_type','day','firm']
        group="CASE "+' '.join(f"WHEN GROUPING({column})=0 THEN '{name}'" for column,name in zip(dimensions,names))+" ELSE 'total' END"
        sql="WITH population AS MATERIALIZED (SELECT * FROM accounting_usage_runs r WHERE {where}), grouped AS (SELECT "+group+" AS category,COALESCE("+','.join(dimensions)+") AS key,MAX(customer) AS name,"+AGGREGATES+" FROM population GROUP BY GROUPING SETS ((),"+','.join('('+column+')' for column in dimensions)+")), ranked AS (SELECT *,row_number() OVER(PARTITION BY category ORDER BY key DESC) AS ordinal FROM grouped) SELECT * FROM ranked WHERE ordinal<=CASE WHEN category='day' THEN 366 ELSE 100 END ORDER BY key"
        return await self.rows(sql)

    @staticmethod
    def summary(row):
        result=summarize([])
        result.update({k:int(row[k]) for k in ('runs','documents','pages','pages_known_runs','unknown_cost_records','requests','cached_stages','cost_complete_runs')})
        result['tokens']={k:{'known':int(row[k]),'complete_runs':int(row['tokens_complete_runs'])} for k in ('input_tokens','output_tokens','thinking_tokens')}
        result['total_known_tokens']=sum(v['known'] for v in result['tokens'].values())
        result['known_cost_usd']=result['reported_cost_usd']=str(row['cost_usd'])
        result['status'].update(complete=int(row['successful']),failed=int(row['failed']),processing=int(row['processing']),cancelled=int(row['cancelled']))
        return result

    async def payload(self):
        groups=await self.grouped_counts()
        totals=next(row for row in groups if row['category']=='total')
        summary=self.summary(totals)
        for group in ('status','route','persistence','input_type'):
            for row in (row for row in groups if row['category']==group):
                target='routes' if group=='route' else 'input_types' if group=='input_type' else group
                summary[target][row['key']]={'runs':row['runs'],'documents':row['documents']} if group=='input_type' else row['runs']
        daily=[{'date':r['key'],**self.summary(r)} for r in groups if r['category']=='day']
        customers=[{'id':r['key'],'name':r['name'],**self.summary(r)} for r in groups if r['category']=='firm']
        stages=await self.rows('''SELECT c.stage,COALESCE(SUM(c.requests),0) AS requests,
            COALESCE(SUM(c.input_tokens+c.output_tokens+c.thinking_tokens),0) AS known_tokens,
            COALESCE(SUM(c.cost_usd),0)::text AS known_cost_usd
            FROM accounting_usage_runs r JOIN accounting_usage_calls c ON c.run_id=r.id WHERE {where}
            GROUP BY c.stage ORDER BY c.stage LIMIT 100''')
        models=await self.rows('''SELECT c.provider,c.model,COUNT(*) AS records,COALESCE(SUM(c.requests),0) AS requests,
            COALESCE(SUM(c.input_tokens),0) AS input_tokens,COALESCE(SUM(c.output_tokens),0) AS output_tokens,
            COALESCE(SUM(c.thinking_tokens),0) AS thinking_tokens,COALESCE(SUM(c.cost_usd),0)::text AS known_cost_usd,
            COUNT(*) FILTER(WHERE c.cost_usd IS NULL) AS unknown_cost_records,
            COUNT(*) FILTER(WHERE c.input_tokens IS NULL OR c.output_tokens IS NULL OR c.thinking_tokens IS NULL) AS unknown_token_records,
            COUNT(*) FILTER(WHERE c.state IN ('failed','unknown','dispatched')) AS failed_records,NULL::float AS p95_seconds
            FROM accounting_usage_runs r JOIN accounting_usage_calls c ON c.run_id=r.id WHERE {where}
            GROUP BY c.provider,c.model ORDER BY c.provider,c.model LIMIT 100''')
        return dict(summary=summary,daily=daily,customers=customers,stages=[dict(r) for r in stages],models=[dict(r) for r in models],
            resources=await self.resources(),range={'start':totals['first'],'end':totals['last']},
            limits={'daily_groups':366,'customer_groups':100,'model_groups':100,'stage_groups':100},
            limitations='Totals cover every matching run. Historical cost and classification may be unknown; charts and group lists are bounded.')

    async def resources(self):
        result=resources([])
        columns=[]
        fields={'input_tokens':'tokens_complete','output_tokens':'tokens_complete','thinking_tokens':'tokens_complete','cost_usd':'cost_complete','requests':'requests_complete'}
        for field,complete in fields.items():
            eligible=f"status IN ('complete','review') AND {complete}"
            columns.extend([f'AVG({field}) FILTER(WHERE {eligible}) AS {field}_average',
                f'COUNT(*) FILTER(WHERE {eligible}) AS {field}_samples',
                f'SUM({field}) FILTER(WHERE {eligible} AND pages>0)/NULLIF(SUM(pages) FILTER(WHERE {eligible} AND pages>0),0) AS {field}_per_page',
                f'COALESCE(SUM(pages) FILTER(WHERE {eligible} AND pages>0),0) AS {field}_measured_pages'])
        rows=await self.rows("SELECT input_type,COUNT(*) AS runs,COUNT(*) FILTER(WHERE status IN ('complete','review')) AS processed_runs,"+','.join(columns)+" FROM accounting_usage_runs r WHERE {where} GROUP BY input_type")
        for row in rows:
            target=next(item for item in result if item['input_type']==row['input_type'])
            target.update(runs=int(row['runs']),processed_runs=int(row['processed_runs']))
            for field,average in target['averages'].items():
                average['eligible']=int(row['processed_runs'])
                if field in fields:
                    for key in ('average','samples','per_page','measured_pages'):
                        value=row[f'{field}_{key}']
                        average[key]=None if value is None else str(value) if field=='cost_usd' and key in ('average','per_page') else int(value) if key in ('samples','measured_pages') else float(value)
        return result

    async def models(self):
        return [r['model'] for r in await self.rows('SELECT DISTINCT c.model FROM accounting_usage_runs r JOIN accounting_usage_calls c ON c.run_id=r.id WHERE {where} ORDER BY c.model LIMIT 100')]

    async def formats(self):
        rows=await self.rows("""SELECT r.firm_id,r.company_id,MAX(r.customer) AS customer,MAX(r.company) AS company,
            accounting_report(s.validation_report_json)#>>'{extraction,recipe,recipe_id}' AS id,
            MAX(accounting_report(s.validation_report_json)#>>'{extraction,recipe,recipe_status}') AS status,
            COUNT(*) AS runs,COUNT(*) FILTER(WHERE r.status='review') AS review_runs,MAX(r.started_at) AS last_seen
            FROM accounting_usage_runs r JOIN statements s ON r.id='accounting-statement-'||s.id OR r.id='accounting-job-'||s.processing_job_id
            WHERE {where} AND accounting_report(s.validation_report_json)#>>'{extraction,recipe,recipe_id}' IS NOT NULL
            GROUP BY r.firm_id,r.company_id,accounting_report(s.validation_report_json)#>>'{extraction,recipe,recipe_id}' ORDER BY last_seen DESC LIMIT 100""")
        return {'items':[dict(r,engine='pdfplumber-1') for r in rows], 'basis':'The latest 100 observed configurations; authoritative registry remains in accounting.'}

    async def page(self,offset=0,limit=30,identifier=None):
        n=len(self.params)
        suffix=f' AND id=${n+1}' if identifier else ''
        rows=await self.rows('SELECT * FROM accounting_usage_runs r WHERE {where}'+suffix+f' ORDER BY started_at DESC,id DESC LIMIT ${n+(2 if identifier else 1)} OFFSET ${n+(3 if identifier else 2)}',*([identifier] if identifier else []),limit,offset)
        items=[]
        for row in rows:
            r=dict(row)
            r['firm_id']=str(r['firm_id']);r['company_id']=str(r['company_id'])
            r['totals']={k:r[k] for k in ('requests','input_tokens','output_tokens','thinking_tokens','cached_stages')}
            r['totals'].update(cost_usd=str(r['cost_usd']),cost_usd_complete=r['cost_complete'])
            r['cost_usd']=str(r['cost_usd'])
            r['telemetry_complete']=False
            r['calls']=[]
            items.append(r)
        return {'total':int((await self.counts())[0]['runs']),'items':items}

    async def detail(self,identifier):
        page=await self.page(identifier=identifier,limit=1)
        if not page['items']:return None
        row=page['items'][0]
        calls=await _read_rows('SELECT * FROM accounting_usage_calls WHERE run_id=$1 ORDER BY id LIMIT 500',identifier)
        row['calls']=[dict(c,cost_usd=str(c['cost_usd']) if c['cost_usd'] is not None else None,
            requested_model=c['model'],status='unknown' if c['state']=='dispatched' else c['state'],evidence='legacy_aggregate' if c['id'].startswith('legacy-') else 'attempt') for c in calls]
        return row

    async def export_rows(self):
        offset=0
        while True:
            page=await self.page(offset=offset,limit=100)
            if not page['items']:break
            for row in page['items']:yield row
            offset+=len(page['items'])
