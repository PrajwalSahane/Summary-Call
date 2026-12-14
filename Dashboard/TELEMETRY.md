# Telemetry integration

In optional `DASHBOARD_DATA_SOURCE=telemetry` mode, the backend accepts **one cumulative run snapshot** per request at `POST /api/ingest`. Its authoritative validation schema is `src/dashboard/models.py` (`Run`, `Call`, `Recipe`). Unknown fields are rejected. The configured `DASHBOARD_DATA_SOURCE=accounting` mode reads saved statements directly from the same PostgreSQL database as the accounting app, so normal statement changes need no telemetry emitter or manual import. Ingestion is disabled in accounting mode to avoid invisible local records and duplicate totals. This contract is for additional measurements in standalone telemetry mode.

## Minimal producer request

Use the synthetic, validated [example](examples/run.json) against a locally configured **live-mode test backend**, with its write key available in the producer environment:

```bash
curl --fail-with-body http://127.0.0.1:8011/api/ingest \
  -H "Authorization: Bearer $DASHBOARD_INGEST_KEY" \
  -H 'Content-Type: application/json' \
  --data-binary @Dashboard/examples/run.json
```

Do not ingest examples into a real reporting database. Demo mode rejects ingestion. Maximum request size is 4 MiB; a run may contain up to 3,000 call records. Use internal HTTPS when crossing machines. Keys are never query-string parameters.

## Identity and delivery

- Carry trusted `firm_id` and `company_id` from the authorized accounting job, not arbitrary uploaded metadata. The service's configured firm scope gates reads, exports and ingestion.
- Set stable `source_id` to the source digest or persistent document ID. Scope is `(firm_id, company_id, source_id)`.
- Allocate a stable `id` for each processing execution. An actual retry execution gets another ID; retransmitting the same telemetry does not.
- Send revision 1, then a higher revision when the evidence changes. Include the entire current call list in each update. An unchanged payload is a no-op; a changed payload with an old revision returns 409. Firm/company ownership cannot change.
- Keep one `Call.id` per physical dispatch, including retries and failed/unknown outcomes. Use `evidence=stage_aggregate` only when recording an aggregate, with its real request count; historical totals use `legacy_aggregate` and an unknown request count.
- Treat timeout/network cancellation as unknown usage unless the provider supplies metering. Do not retry a model call merely because dashboard ingestion failed. Retain the snapshot in the producer's existing durable job/outbox mechanism and retry delivery with the same identity/revision.

## Fields to collect

| Group | Fields |
| --- | --- |
| Attribution | `id`, `revision`, `source_id`, `firm_id`, `customer`, `company_id`, `company`, `filename`, timezone-aware `started_at` |
| Source | `input_type`, `classification_basis`, `pages`, `scanned_pages`, `source_bytes` |
| Execution | `route`, `status`, `duration_seconds`, `rows_extracted`, `reasons`, `persistence` |
| Local resources | `cpu_seconds`, `peak_memory_mb`, `resource_scope=isolated_worker`, `ocr_pages` |
| Configuration | `strategy`, `model`, `full_ai_enabled`, optional `recipe` ID/engine/status/origin/reviewed-source count |
| Provider call | stable call ID, stage, provider, requested/returned model, status, request ID, error code, duration, attempt evidence and request count |
| Usage | input, visible output, thinking, cached-input tokens, decimal `cost_usd`, `cost_basis`, OCR pages |
| Coverage | `telemetry_complete=true` only when every provider dispatch in this run is represented; missing usage values can still be `null` |

Allowed run routes: `learned`, `new_format`, `full_ai`, `local`, `blocked`, `unknown`. Physical PDF type is an independent dimension. Do not classify every OCR-treated file as a scan; a digital PDF may be deliberately sent through OCR.

Allowed run outcomes: `processing`, `complete`, `review`, `failed`, `blocked`, `cancelled`. “Complete” is technical completion, never accounting approval. `persistence` is `saved`, `failed`, `pending`, or `unrecorded`; commit failure should retain its run and incurred provider usage.

## Provider normalization

All three visible token categories are mutually exclusive:

| Provider response | Normalized fields |
| --- | --- |
| OpenRouter `usage.prompt_tokens` | `input_tokens`; provider-cached input remains included |
| OpenRouter `usage.completion_tokens_details.reasoning_tokens` | `thinking_tokens` |
| OpenRouter completion total when reasoning is known | `output_tokens = completion_tokens - reasoning_tokens` |
| OpenRouter `usage.prompt_tokens_details.cached_tokens` | `cached_input_tokens`, a subset of input |
| Gemini `usageMetadata.promptTokenCount` | `input_tokens` |
| Gemini `usageMetadata.candidatesTokenCount` | `output_tokens` |
| Gemini `usageMetadata.thoughtsTokenCount` | `thinking_tokens` |
| Gemini `usageMetadata.cachedContentTokenCount` | `cached_input_tokens`, a subset of input |
| Mistral OCR `usage_info.pages_processed` | `ocr_pages`; tokens are zero only when the endpoint is known to use no language-model token meter |

For OpenRouter completion 200 with reasoning 50, ingest output **150**, thinking **50**. Do not display 200+50 as generated tokens. If a provider omits reasoning detail and its absence is not a documented zero, leave thinking and the visible-output split unknown; retain the provider evidence in the producer's secured diagnostics for reconciliation. Never store reasoning text in this dashboard.

Use the actual account charge with `cost_basis=reported`; use an explicitly versioned producer-side rate calculation with `estimated` if necessary. Do not hardcode a current price in the frontend. Use `null`/`unknown` when unmetered. `not_applicable` cannot have a positive charge. Money crosses the API as decimal strings and is summed with Python `Decimal`.

Application cache reuse is different from provider-cached prompt tokens. Represent reuse as `status=cached`, `requests=0`, zero new usage/cost and, when known, `original_call_id`. The original call is charged on its original run. Cached input on a fresh provider call can still have a provider charge.

## Where to emit in this repository

1. **Job admission / source classification:** establish trusted owner/source/run IDs and byte/page counts; inspect all pages, retaining mixed/unknown classifications.
2. **Provider dispatch boundaries:** capture every attempt around `AI/openrouter.py`, Gemini extraction calls and Mistral OCR. Capture requested model before dispatch and returned model/request ID/usage after the response; retain unknown attempts in exception/cancellation paths.
3. **Format learning/reuse:** copy the factual decision and format ID from `accounting/config_extraction.py` / `recipe_extraction.py`. A registry hit is not proof that the run made no AI calls.
4. **Isolated extraction worker:** measure wall time with a monotonic clock and CPU inside that specific worker. On Linux, `resource.getrusage(resource.RUSAGE_SELF).ru_maxrss` is KiB; convert to MB consistently and include child-worker scope only when it belongs exclusively to the run. Do not subtract shared-parent RSS or cumulative child CPU under concurrent work.
5. **Persistence/failure exit:** send the cumulative snapshot after commit, or mark failed persistence/processing with all known incurred usage. Telemetry delivery failure must not alter accounting transactions, refund decisions, optimistic revisions or posting idempotency.

These hooks require explicit integration into the accounting producer; the separate dashboard has no ability to inspect unsent in-memory provider attempts. Saved statements already update through direct database reads. Instrumentation is still needed for exact attempts and resource measurements that were not persisted.

## Read endpoints

All except health require the internal read bearer key in live mode:

- `GET /api/health` — public local liveness and demo/live mode; no business data.
- `GET /api/analytics` — shared summary, daily, model, customer, stage and resource calculations.
- `GET /api/documents?offset=0&limit=30` — paginated run summaries.
- `GET /api/documents/{id}` — recorded call and resource evidence; out-of-scope IDs return 404.
- `GET /api/options` — scoped filter values.
- `GET /api/formats` — format references observed in selected runs.
- `GET /api/runtime` — last selected configuration snapshot and coverage.
- `GET /api/export` — scoped CSV, formula-escaped and audited.

Shared filters: `start`, `end` (inclusive UTC dates), `customer` (firm ID), `company`, `input_type`, `status`, `model` (requested model), `search`. A query above 10,000 matching runs fails explicitly; it never silently returns a partial aggregate.
