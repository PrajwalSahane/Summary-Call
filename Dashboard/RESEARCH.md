# Research and design decisions

Research completed 4 October 2026 against the current accounting code and primary provider documentation. The earlier [operations plan](../Docs/OPERATIONS_DASHBOARD_PLAN.md) described a shared backend; this implementation follows the later request for **separate frontend and backend**, both inside `Dashboard/`.

## Questions the dashboard must answer

1. Which configured and returned models handled this PDF, at which stages?
2. How much input, visible output and thinking did each PDF, firm, company, model and day consume?
3. How many unique sources and processing runs were digital, scanned, mixed or unclassified?
4. How do scanned runs compare with digital runs for cost, calls, tokens, elapsed time, local CPU, peak memory, file size and OCR pages?
5. Did the run reuse a learned format, create one, use full AI, stay local, or get blocked by policy?
6. Was the result saved? Does it need review? Is a displayed zero measured, or is evidence missing?

These questions map to seven navigation items. Each adds a distinct investigation workflow; there is no second accounting editor or Tally control panel.

## Provider research → measurement rules

| Source | Decision implemented in the contract/UI |
| --- | --- |
| [OpenRouter usage accounting](https://openrouter.ai/docs/cookbook/administration/usage-accounting) | Keep prompt/input, completion/output, reasoning and cache breakdowns distinct. Store provider-reported charge with a basis. Preserve request IDs for reconciliation. Do not add upstream provider cost to the account charge. |
| [Gemini UsageMetadata](https://ai.google.dev/api/generate-content#UsageMetadata) | Prompt, candidates and thoughts have separate fields. Normalize provider-specific fields before ingestion instead of applying the OpenRouter completion formula to every provider. |
| [Mistral OCR API](https://docs.mistral.ai/api/endpoint/ocr) | Record processed OCR pages independently from language-model tokens. OCR activity cannot be inferred from a nonzero token count. |
| [OpenTelemetry GenAI attribute reference](https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/) | Preserve requested versus response model identity. Cached input is a subset of input; reasoning can be a subset of provider output. Use those concepts without adding an observability SDK. |

In this dashboard **visible output excludes thinking**. For OpenRouter, subtract known reasoning from completion; for Gemini, use candidate tokens and thought tokens separately. Missing breakdowns are not fabricated as zero. Provider adapters belong at the measurement source; the dashboard accepts normalized records. See [TELEMETRY.md](TELEMETRY.md).

## Findings in this accounting project

- `accounting/config_extraction.py` tries defaults/reused settings, obtains summary evidence and performs bounded learning when needed. A new format does not imply an unrestricted full-document AI call.
- `accounting/recipe_extraction.py`, `statement_recipes.py` and `statement_config.py` keep candidate/verified configurations and their review gates. Reuse can still consume a fresh summary call. Format savings require a comparable measured baseline; they are not guessed.
- `accounting/bank_extraction.py` persists page-level extraction evidence and selected recipe stages in validation reports. Full-AI fallback totals can already include preceding configuration attempts. The importer selects one aggregate representation so those tokens are not counted twice.
- `accounting/local_statement.py` marks pages using its source classification. Complete, distinct page numbers support digital/scanned/mixed classification. OCR billing counters alone cannot establish source type.
- Legacy `ocr_page_count` can also be populated with all library-extracted pages. The importer uses the local extraction report's OCR count when available and otherwise leaves OCR consumption unknown.
- `accounting/extraction_review.py` separates reconciliation from source-review and permission-to-post gates. Dashboard “complete” means processing completed; it never authorizes posting.
- Saved statements expose some token totals and stage aggregates. They cannot reconstruct failed pre-persistence jobs, exact historical retries, returned models or unsaved resource measurements.
- Shared-process CPU/RSS cannot be assigned honestly to one concurrent job. Ingested CPU and memory values require an isolated-worker measurement scope. Provider-side GPU/CPU use is not available from token metadata.

## Metric definitions

- **Source/PDF:** unique `(firm, company, source_id)`. **Run:** a stable execution ID. A retry with new processing gets a new run ID but retains its source ID. Import uses a recorded source digest when present; otherwise it uses the statement identity. Historical updates to one saved statement remain one snapshot, not reconstructed executions.
- **Type:** digital, scanned, mixed or unknown. Mixed is not folded into scanned. Run counts use classification at that execution; unique-source type uses the latest selected run, so the distinct-document categories sum correctly.
- **Known totals:** sum available non-cached values, with coverage shown. Unknown costs remain unknown; measured zeros stay zero. Estimated and reported costs remain distinguishable in the API and call evidence.
- **Successful-processing averages:** `complete` and `review` runs only. Each resource uses its own measured denominator. Unknown or incomplete totals are excluded, with measured/eligible counts shown. Failed and blocked usage still belongs in overall spend.
- **Weighted per-page consumption:** resource total from measured runs divided by pages from those same runs. Peak memory is not divided by pages. Never average ratios from differently sized PDFs without weighting.
- **Timing:** wall-clock duration, local CPU seconds and peak memory are different quantities. p95 uses linear interpolation over observed samples. Per-model stage aggregates may contain retry/backoff time; they are not claimed to be exact individual-call latency.
- **Coverage:** complete attempt inventory is separate from complete token/cost metering. A timeout can have a known request count but unknown charge. Historical imports retain `telemetry_complete=false` because lost events cannot be excluded.
- **Dates:** UTC run admission date, not provider billing-settlement date. Chart day-clicks apply the same filters as the tables and export.
- **Formats/runtime:** latest selected observations, not live registry health or live worker configuration. The UI states that boundary.

## Shared database connection — 4 October 2026

The dashboard now reads saved statements directly from the accounting app's PostgreSQL database. `DASHBOARD_DATA_SOURCE=accounting` reuses existing connection settings; an explicit source URL can override them. Connections and transactions are read-only, use bounded timeouts, and disable the prepared-statement cache for pooler compatibility. Requests enforce firm/company scope and propagate connection failures safely. New, updated and deleted statement rows are visible on the next page refresh, without importing or duplicating them in SQLite. The frontend refreshes both metrics and filter options. The [asyncpg connection reference](https://magicstack.github.io/asyncpg/current/api/index.html) and [pooler guidance](https://magicstack.github.io/asyncpg/current/faq.html) informed these settings.

## Built now, and boundaries

Implemented: independent backend with direct shared-database reads and optional local telemetry storage; scoped read access and separate write key; validated revisioned ingestion; read-only snapshot import; audited ingest/export; the seven working views; responsive light/dark UI; CSV; deterministic isolated demo; calculation/security tests.

The optional telemetry-mode ingestion endpoint is ready, but accounting workers do not automatically emit to it yet. Shared database mode already reads saved statement updates directly. Wire the actual provider dispatch and isolated-worker boundaries using the contract in `TELEMETRY.md` to obtain complete future telemetry. Historical missing data cannot be recovered by adding a chart.

Deliberately omitted: editing formats, posting vouchers, storing PDF text/prompts/responses, hardcoded live model pricing, invented savings/profit, a data warehouse, queue infrastructure, custom chart dependencies and a second user-management system. Add registry editing only when it can reuse the accounting authorization/review rules; add precomputed rollups when the explicit 10,000-run query ceiling is reached routinely.
