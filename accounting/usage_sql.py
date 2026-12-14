"""Read-only telemetry views; provider attempts survive failed statement creation."""
SQL = """
CREATE FUNCTION accounting_report(raw text) RETURNS jsonb LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE report jsonb;
BEGIN
    report=COALESCE(NULLIF(raw,''),'{}')::jsonb;
    RETURN CASE WHEN jsonb_typeof(report)='object' THEN report ELSE '{}'::jsonb END;
EXCEPTION WHEN invalid_text_representation THEN RETURN '{}'::jsonb;
END $$;
CREATE FUNCTION accounting_input_type(report jsonb) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE pages jsonb; expected int; actual int; numbered int; scanned int; supported int;
BEGIN
    pages=report#>'{extraction,pages}';
    IF jsonb_typeof(pages) IS DISTINCT FROM 'array' OR COALESCE(report#>>'{extraction,page_count}','') !~ '^[1-9][0-9]{0,5}$' THEN RETURN 'unknown'; END IF;
    expected=(report#>>'{extraction,page_count}')::int;
    SELECT count(*),count(DISTINCT v->>'page') FILTER(WHERE v->>'page' IN (SELECT n::text FROM generate_series(1,expected) n)),
        count(*) FILTER(WHERE v->>'method'='ocr'),count(*) FILTER(WHERE v->>'method' IN ('text','ocr'))
        INTO actual,numbered,scanned,supported FROM jsonb_array_elements(pages) v;
    IF expected<>actual OR expected<>numbered OR expected<>supported THEN RETURN 'unknown'; END IF;
    RETURN CASE WHEN scanned=0 THEN 'digital' WHEN scanned=expected THEN 'scanned' ELSE 'mixed' END;
END $$;
REVOKE ALL ON FUNCTION accounting_report(text),accounting_input_type(jsonb) FROM PUBLIC;
CREATE VIEW accounting_usage_calls WITH (security_invoker=true) AS
WITH stage_calls AS (
    SELECT 'accounting-statement-'||s.id AS run_id,'stage-'||s.id||'-'||entry.n AS id,
        COALESCE(v->>'phase','unrecorded') AS stage,COALESCE(v->>'provider','unrecorded') AS provider,
        COALESCE(v->>'model','unrecorded') AS model,
        CASE WHEN v->>'cached'='true' THEN 'cached' WHEN v->>'status'='complete' THEN 'complete' ELSE 'unknown' END AS state,
        CASE WHEN v->>'cached'='true' THEN 0 ELSE (v->>'requests')::bigint END AS requests,
        CASE WHEN v->>'cached'='true' THEN 0 ELSE (v#>>'{tokens,prompt}')::bigint END AS input_tokens,
        CASE WHEN v->>'cached'='true' THEN 0 ELSE (v#>>'{tokens,output}')::bigint END AS output_tokens,
        CASE WHEN v->>'cached'='true' THEN 0 ELSE (v#>>'{tokens,thinking}')::bigint END AS thinking_tokens,
        CASE WHEN v->>'cached'='true' THEN 0 ELSE (v->>'cost_usd')::numeric END AS cost_usd
    FROM statements s CROSS JOIN LATERAL jsonb_array_elements(COALESCE(accounting_report(s.validation_report_json)#>'{extraction,recipe,stages}',
        accounting_report(s.validation_report_json)#>'{extraction,config_attempt,stages}','[]'::jsonb)) WITH ORDINALITY AS entry(v,n)
    WHERE s.processing_job_id IS NULL
), stage_totals AS (
    SELECT run_id,SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,SUM(thinking_tokens) AS thinking_tokens FROM stage_calls GROUP BY run_id
)
SELECT 'accounting-job-'||p.job_id AS run_id,p.id::text AS id,p.stage,p.provider,
    COALESCE(p.usage->>'model','unrecorded') AS model,p.state,
    CASE WHEN p.state='cached' THEN 0 ELSE COALESCE((p.usage#>>'{_summary,requests}')::bigint,1) END AS requests,
    CASE WHEN p.state='cached' THEN 0 ELSE (p.usage#>>'{_summary,tokens,prompt}')::bigint END AS input_tokens,
    CASE WHEN p.state='cached' THEN 0 ELSE (p.usage#>>'{_summary,tokens,output}')::bigint END AS output_tokens,
    CASE WHEN p.state='cached' THEN 0 ELSE (p.usage#>>'{_summary,tokens,thinking}')::bigint END AS thinking_tokens,
    CASE WHEN p.state='cached' THEN 0 ELSE (p.usage#>>'{_summary,cost_usd}')::numeric END AS cost_usd
FROM provider_attempts p
UNION ALL SELECT * FROM stage_calls
UNION ALL
SELECT 'accounting-statement-'||s.id, 'legacy-'||s.id,'unattributed_cumulative','unrecorded','unrecorded','unknown',NULL,
    GREATEST(0,COALESCE(s.genai_prompt_tokens,0)-COALESCE(t.input_tokens,0)),
    GREATEST(0,COALESCE(s.genai_output_tokens,0)-COALESCE(t.output_tokens,0)),
    GREATEST(0,COALESCE(s.genai_thinking_tokens,0)-COALESCE(t.thinking_tokens,0)),NULL::numeric
FROM statements s LEFT JOIN stage_totals t ON t.run_id='accounting-statement-'||s.id
WHERE s.processing_job_id IS NULL AND (t.run_id IS NULL OR s.genai_prompt_tokens>COALESCE(t.input_tokens,0)
    OR s.genai_output_tokens>COALESCE(t.output_tokens,0) OR s.genai_thinking_tokens>COALESCE(t.thinking_tokens,0));

CREATE VIEW accounting_usage_runs WITH (security_invoker=true) AS
WITH reports AS (SELECT processing_job_id,CASE WHEN count(*)=1 THEN min(accounting_input_type(accounting_report(validation_report_json))) ELSE 'unknown' END AS input_type FROM statements WHERE processing_job_id IS NOT NULL GROUP BY processing_job_id), base AS (
 SELECT 'accounting-job-'||j.id AS id,j.firm_id,j.company_id,j.created_at AS started_at,
    COALESCE(j.input_manifest#>>'{files,0,name}','Summary retry') AS filename,
    COALESCE(j.fingerprint,j.id) AS source_id,j.pages,
    CASE j.state WHEN 'complete' THEN 'complete' WHEN 'held' THEN 'review'
        WHEN 'queued' THEN 'processing' WHEN 'processing' THEN 'processing'
        WHEN 'cancelled' THEN 'cancelled' ELSE 'failed' END AS status,
    CASE WHEN j.state='complete' THEN 'saved' WHEN j.state IN ('queued','processing','held') THEN 'pending' ELSE 'failed' END AS persistence,
    COALESCE(reports.input_type,'unknown') AS input_type,'unknown'::text AS route
 FROM billing_jobs j LEFT JOIN reports ON reports.processing_job_id=j.id WHERE j.input_manifest IS NOT NULL
 UNION ALL
 SELECT 'accounting-statement-'||s.id,c.firm_id,s.company_id,s.created_at,s.file_name,
    COALESCE(accounting_report(s.validation_report_json)#>>'{review,source_sha256}','legacy-'||s.id),
    (accounting_report(s.validation_report_json)#>>'{extraction,page_count}')::int,
    CASE WHEN s.status IN ('failed','processing') THEN s.status
         WHEN s.validation_status='FAILED' OR accounting_report(s.validation_report_json)#>>'{review,permission_to_post}'='false' THEN 'review' ELSE 'complete' END,
    'saved',accounting_input_type(accounting_report(s.validation_report_json)),
    CASE WHEN COALESCE(accounting_report(s.validation_report_json)#>>'{extraction,recipe,cache_state}',accounting_report(s.validation_report_json)#>>'{extraction,config_attempt,cache_state}') IN ('hit','hit_after_wait') THEN 'learned'
         WHEN accounting_report(s.validation_report_json)#>>'{extraction,recipe,cache_state}'='saved' THEN 'new_format'
         WHEN accounting_report(s.validation_report_json)#>>'{extraction,method}'='local' THEN 'local' ELSE 'unknown' END
 FROM statements s JOIN companies c ON c.id=s.company_id WHERE s.processing_job_id IS NULL
), totals AS (
 SELECT run_id,SUM(requests) AS requests,SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,
    SUM(thinking_tokens) AS thinking_tokens,SUM(cost_usd) AS cost_usd,
    COUNT(*) FILTER(WHERE cost_usd IS NULL) AS unknown_cost_records,
    COUNT(*) FILTER(WHERE state='cached') AS cached_stages,
    bool_and(input_tokens IS NOT NULL AND output_tokens IS NOT NULL AND thinking_tokens IS NOT NULL) AS tokens_complete,
    bool_and(cost_usd IS NOT NULL) AS cost_complete,bool_and(requests IS NOT NULL) AS requests_complete
 FROM accounting_usage_calls GROUP BY run_id
)
SELECT b.*,f.name AS customer,c.name AS company,COALESCE(t.requests,0) AS requests,
    COALESCE(t.input_tokens,0) AS input_tokens,COALESCE(t.output_tokens,0) AS output_tokens,
    COALESCE(t.thinking_tokens,0) AS thinking_tokens,COALESCE(t.cost_usd,0) AS cost_usd,
    COALESCE(t.unknown_cost_records,0) AS unknown_cost_records,COALESCE(t.cached_stages,0) AS cached_stages,
    COALESCE(t.tokens_complete,FALSE) AS tokens_complete,COALESCE(t.cost_complete,FALSE) AS cost_complete,COALESCE(t.requests_complete,FALSE) AS requests_complete
FROM base b JOIN firms f ON f.id=b.firm_id JOIN companies c ON c.id=b.company_id LEFT JOIN totals t ON t.run_id=b.id;
REVOKE ALL ON accounting_usage_calls,accounting_usage_runs FROM PUBLIC;
"""


async def initialize(pool):
    async with pool.acquire() as conn,conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(734193022)')
        if await conn.fetchval("SELECT 1 FROM repair_migrations WHERE version='004'"):
            return
        await conn.execute(SQL)
        await conn.execute("INSERT INTO repair_migrations(version) VALUES('004')")
