# Accounting operations dashboard plan

Prepared 4 October 2026. **Superseded architecture:** the user subsequently requested a separate backend as well as a separate frontend. The implemented project is now in [Dashboard](../Dashboard/README.md), with updated [research](../Dashboard/RESEARCH.md) and [telemetry contract](../Dashboard/TELEMETRY.md). The shared-backend choices below describe the earlier proposal, not the final implementation.

Build a separate internal frontend, provisionally named **Accounting Ops**, using the existing accounting backend and PostgreSQL database. The user confirmed both internal admin/team access and a separate frontend with a shared backend. Its central workflow is: **customer → company → PDF → processing run → stage → provider attempt**. An operator should be able to explain what ran, why it ran, what it consumed, what was saved, and what needs attention.

## Product decisions

- Place the future app in `Dashboard/`, with its own package manifest, committed lockfile, build, deployment and URL. Keep `Frontend/` as the accounting workspace. A second repository can be introduced later if release ownership requires it.
- Reuse the installed React/Vite approach, current authentication, FastAPI, asyncpg, Decimal and existing extraction/review services. Do not duplicate business rules or introduce a second backend, analytics database, message broker or AI orchestration framework.
- Start with observation and investigation. Model changes, paid retries, recipe promotion and disabling are separate later features with explicit authorization and audit records.
- Treat **customer as the billing firm** and show **client company** beneath it, matching the existing schema. A bank counterparty is not a customer for AI cost attribution. No new customer entity is required in version one.
- Ship bank PDFs first, matching the current release scope. CSV/XLS imports appear as local processing with no model calls. Older invoice code or experiment scripts do not imply a currently supported product workflow.
- The interface prototype uses fictional customers, documents and usage. Its policy/model labels reflect the inspected local configuration, not verified production state.

## What exists today

These findings come from source inspection and an allowlisted, non-network read of local `get_settings()`. No production database or provider account was queried.

| Capability | Evidence and implication |
| --- | --- |
| Selected extraction strategy | Local effective setting and `config.toml`: `config_first`. The configured provider is `openrouter`; local `OPENROUTER_MODEL` is `google/gemma-4-31b-it`. Show configured model separately from the model and upstream provider returned by each request. |
| Alternative provider | Local `GEMINI_MODEL` is `gemma-4-31b-it`, but the selected bank provider is OpenRouter. A configured value is not evidence of use, availability or API compatibility. |
| Full AI and OCR policy | Checked-in and local effective `BANK_FULL_AI_ENABLED=false`, `BANK_LOCAL_OCR_ENABLED=false`. Full AI dispatch is guarded in `accounting/bank_extraction.py`. Do not represent scanned PDFs as automatically using all AI stages under this policy. |
| Guidance flag | Local effective `BANK_LAYOUT_GUIDANCE_ENABLED=true`, although its checked-in default is false. The selected `config_first` branch does not use the library-first guidance switch. Show relevance as well as flag value. |
| Statement usage | `statements` stores prompt/output/thinking totals and OCR page count; validation reports contain some recipe/stage usage. These are incomplete historical evidence, especially for failed work before statement persistence. |
| Format registry | `statement_recipes` stores immutable content-hash IDs, engines, candidate/verified/disabled status and reviews. `statement_recipe_events` records saves and status changes. Reuse these tables. |
| Durable learning calls | `statement_recipe_calls` reserves and caches company/source/stage work. Some attempts, tokens and costs are in usage JSON. Keep its idempotency responsibility; it is not a complete general-purpose usage ledger. |
| Jobs and quotas | `billing_jobs` contains firm, company, user, state, progress, stage, pages and lease information. `billing_usage` is customer entitlement consumption, not the provider token/cost ledger. |
| Diagnostics | `accounting/extraction_diagnostics.py` creates bounded, expiring source/attempt bundles. Local default retention is seven days. Diagnostics are supporting evidence, not the permanent cost source. |
| Authorization | Current admin checks are firm-scoped. An existing firm admin must never become a platform-wide operations admin implicitly. |

Relevant sources: [saved configurations](SAVED_PDF_CONFIGURATIONS.md), [extraction routing](../accounting/bank_extraction.py), [configuration extraction](../accounting/config_extraction.py), [recipe registry](../accounting/statement_recipes.py), [jobs and entitlements](../accounting/entitlements.py), [OpenRouter adapter](../AI/openrouter.py), [Gemini usage](../AI/gemini_client.py), [OCR adapter](../AI/ChatModelMistral.py), [configuration](../config.toml), and [quality requirements](CODE_QUALITY_PLAN.md). Source and effective settings take precedence over older plans describing a broader release.

## Processing scenarios the dashboard must explain

Use two independent attributes: **input type** (`digital`, `scanned`, `mixed`, `spreadsheet`, `unknown`) and **format outcome** (`matched`, `new`, `repaired`, `unmatched`, `not_applicable`). A scan can resemble a known layout without being executable by a text-based configuration. Route is a third attribute recording what actually ran.

| Scenario | Expected processing | Usage and dashboard outcome |
| --- | --- | --- |
| New digital format, defaults work | Read evidence → no saved match → execute library defaults → summary/evidence validation → save candidate configuration | Normally one summary request, zero learning requests. Show “new format saved from defaults”; do not label it AI-trained. |
| New digital format needs learning | Read evidence → defaults fail → summary and bounded configuration learning → execute learned settings → validate → save candidate if eligible | Up to two configuration requests under the current implementation, plus the separate summary. Record each dispatched attempt and failure. Actual stage order follows code; summary currently precedes configuration learning. |
| Known verified format | Match immutable configuration → local extraction → separate summary → validate every new document | Normally zero configuration requests and one summary request. “Learned” does not mean zero AI usage. |
| Known candidate format | Reuse within its owning company → summary → validate | Show candidate status and verification blocker. Reuse is not proof of promotion or posting eligibility. |
| Known format no longer fits | Record mismatch/reason → bounded repair or new-format miss → validate | Existing selected configurations can receive one repair request. Unknown or conflicting profiles may be treated as a miss. Arithmetic contradictions are review evidence, not permission to invent corrected figures. |
| Scanned or mixed PDF under current policy | Local preflight/evidence → insufficient usable text → retain safe reviewable evidence if available, or block | Full-AI dispatch remains disabled. Show the exact blocked stage/reason; preserve any earlier costs. Do not promise zero calls for every rejected job. |
| Scanned/mixed PDF after an explicitly enabled future policy | Eligible OCR or local OCR → transaction extraction if required → summary → validation | Record OCR pages, vision/text tokens, per-batch overlap, retries and latency independently. OCR does not guarantee successful extraction. Local OCR uses compute but no cloud tokens. Enabling this is outside dashboard implementation. |
| Digital full-AI fallback after a future policy change | Failed local/config stages → full-document transaction batches and summary → validation | Include prior learning/summary costs and fallback costs. Full AI may make another summary call. Never hide failed local-stage expenditure. |
| Exact source replay or explicit retry | Separate run identity; reuse only stages eligible under the existing cache rules | Cached stage has zero new dispatches and links to the original billed attempt. An explicit paid retry creates a new attempt. A worker restart must not silently redispatch unresolved work. |
| Unsupported, encrypted, quota-held or cancelled upload | Show actual admission/preflight/lease/persistence state | Distinguish rejected-before-dispatch, provider outcome unknown, quota-held result, failed persistence and cancellation after dispatch. |

The UI must distinguish **recipe reuse**, **application response reuse**, and **provider prompt caching**. They save different work and have different costs. Never combine them into one “cache hit” percentage.

## Navigation and investigation workflows

| Screen | What the operator can answer | Core content and drill-down |
| --- | --- | --- |
| Overview | Is processing healthy and where is money going? | Admitted documents, complete/review/failed/blocked counts, known provider cost, unknown-cost attempts, token coverage, stage cost breakdown, route mix, p50/p95 end-to-end duration and attention queue. Every metric opens its exact filtered dataset. |
| Documents | What happened to this PDF? | Search filename/run ID; filters for customer/company/date/input/route/model/status. Columns for pages, model(s), input/output/reasoning tokens, cost status, elapsed time and review state. A document opens its runs, not an aggregate hiding retries. |
| Document detail | Why did this PDF cost this much or fail? | Ordered stage timeline; individual provider attempts; local vs paid work; exact requested/returned models; format version; source/page coverage; retries; token/cost evidence; DB save outcome; validation blockers; audit links. Authorized link to the existing accounting review screen. |
| Customers | Which firms and companies consume resources? | Firm → company breakdown, PDFs/pages, provider cost, tokens by category, learning/reuse mix, errors, review backlog, storage, quota use and plan. Show provider cost separately from subscription units/revenue. |
| AI usage | Which stage or model consumes most? | Group by provider/model/customer/stage/input/format/date. Dispatched attempts, known tokens, reasoning/cache detail, provider-reported vs estimated cost, unknown counts, failure and latency distribution. Drill into attempts and export the filtered result. |
| Format library | What has been learned and is it safe to reuse? | Engine/content hash, private/shared scope, lifecycle state, save origin, learning cost, matches, repair/fallback rate, review evidence count, last use, tested page variants and event history. No arbitrary confidence score. |
| Runtime and models | Which configuration is actually loaded? | Environment, API/worker instance, build revision, started/observed time, selected strategy, stage-to-provider/model mapping, relevant feature flags, request limits and last observed successful call. Mark stale or unobserved workers. Never expose secrets or environment dumps. |
| Quality and health | What needs investigation? | Validation reasons, metadata conflicts, source coverage gaps, review age, timeouts/429s, expired leases, persistence failures, unresolved provider outcomes, storage/diagnostic limits and instrumentation gaps. Infrastructure values appear only when measured. |
| Audit | Who changed or accessed sensitive operations? | Existing recipe/review/posting/billing evidence plus operations access/export events. Filter by actor/company/object/action/date; source-access events require their own permission. |

Overview, Documents, Customers, AI usage, Format library and Runtime form the first useful release. Initial quality/health items live in Overview and document detail; dedicated views follow when the data warrants them.

### Example operator journeys

1. **Unexpected spend:** select period → customer → expensive PDF → attempts → see that configuration learning failed, summary was charged, and a later retry incurred new usage. Unknown cost remains visible instead of appearing as a discount.
2. **Format savings:** open a verified format → compare new-format and reuse cohorts → inspect sample counts, page counts and quality outcomes → drill into contributing documents. A counterfactual full-AI cost is labeled an estimate, never recorded as realized savings.
3. **Scan cannot process:** open attention queue → PDF timeline → see full-AI policy blocked before dispatch → follow the existing review workflow. No “retry” button that silently changes policy.
4. **Database save failure:** identify a completed provider attempt without a committed statement → show retained usage and failed persistence → expose recovery state. A missing statement must not erase provider spend.
5. **Which model:** Runtime shows the loaded stage configuration; a PDF shows the snapshot at its run; an attempt shows provider-returned model/upstream identifiers when available. Missing historical model data displays “unrecorded”.

## Metric definitions and cost correctness

Create one backend metric contract and use it for cards, charts, lists and exports. Default date filtering for cost uses provider-attempt start time; document volume uses run admission time. Use UTC storage and an explicit reporting timezone (default Asia/Kolkata), with inclusive start and exclusive end. Show the chosen basis and data freshness.

| Metric | Definition |
| --- | --- |
| Documents and runs | A document identifies a scoped source; a run identifies one admitted processing attempt for it. Show both. A multi-file upload is one existing job with several document runs. |
| Model calls | Actual dispatched provider attempts, including failures and retried transport requests. Local stages and cached application responses are not new calls. Separate logical stages from attempts. |
| Tokens | Preserve provider-native usage; normalize prompt, visible output, reasoning, cache-read/cache-write and provider-total fields. Cached/reasoning fields can be subsets; never add all displayed fields blindly. |
| Known cost | Sum provider-reported charge where known, otherwise a clearly labeled estimate from an applicable price snapshot. Never add reported and estimated cost for the same attempt. Show breakdown and unknown attempt count. |
| Usage coverage | Attempts with known applicable usage / dispatched attempts expected to report it, with counts. A zero-call run is “not applicable”. Cost coverage is a separate measure. |
| Cost per successful document | All attributed costs in the selected run cohort, including failed attempts, divided by successful documents in that cohort; label this blended measure. Also offer successful-run-only cost for diagnosis. Unknown costs make the result partial. |
| Reuse rate | Eligible digital runs using a saved configuration / eligible digital runs evaluated for a configuration. Split candidate and verified; exclude scans/spreadsheets from the denominator. |
| Learning success | Learning episodes producing a saved candidate / dispatched learning episodes. “Saved candidate” is separate from verified promotion and correct acceptance. |
| Review and acceptance | Separate technical completion, validation pass, human verification and posting eligibility. A balanced statement is not proof of correct extraction. |
| Latency | Run completion minus admission, and stage durations separately. Display sample count and p50/p95; do not add parallel stage durations to infer wall time. |
| Storage | Source bytes, diagnostic bytes and database bytes are separate measured categories. Missing infrastructure measurements are unavailable, not zero. |

Use Python Decimal and PostgreSQL NUMERIC for prices and costs; serialize decimals as strings. Keep native currency/unit and pricing provenance. If an INR view is added, record the FX rate, source and effective date and label the conversion. Do not use floating-point arithmetic for billable totals. OCR pages may incur charges without language-model tokens.

OpenRouter returns token/cost/cache information and can expose usage by generation ID. Preserve the account charge and upstream cost separately rather than summing both. See [OpenRouter usage accounting](https://openrouter.ai/docs/cookbook/administration/usage-accounting). Gemini exposes distinct token categories through [UsageMetadata](https://ai.google.dev/api/generate-content#UsageMetadata). OCR has a separate usage response; see [Mistral OCR API](https://docs.mistral.ai/api/endpoint/ocr). These support provider-specific normalization, not a universal pricing formula. No current model-price claim or paid benchmark is part of this plan.

### Rules for incomplete and historical data

- `null` means unknown; zero means measured zero or a proven no-dispatch stage. Never coalesce missing cost/tokens into zero for analytics.
- If a timeout happens after dispatch, retain an unresolved attempt even if the job fails. Provider reconciliation may later add an audited correction; it must not trigger another extraction call.
- Each application cache hit links to the original attempt without recharging its `original_usage` to the new run. An optional allocation view is separate from actual incurred cost.
- Historical statement totals can populate a labeled legacy document-level aggregate. Do not invent per-call rows, model IDs, cache counts or historical prices. Do not sum legacy totals and recovered attempt totals for the same usage.
- Imports from recipe-call JSON need deterministic source keys and repeatable, idempotent migration. Preserve provenance and reconciliation status.
- Deleting a statement or expiring diagnostics must not delete its authorized retained cost evidence. Retention/tombstone rules must preserve aggregate correctness without retaining unnecessary source content.
- Show telemetry start date and coverage gaps. Runtime configuration observed now cannot reconstruct what a past request used.

## Backend and storage design

Add a small `/api/ops` router to the existing application. Extraction remains the owner of processing decisions; the dashboard queries their recorded outcomes. The future `Dashboard/` build talks only to authenticated API endpoints, never directly to PostgreSQL or provider APIs.

### Minimal additive records

| Record | Purpose and essential fields |
| --- | --- |
| `processing_document_runs` | One row per file/run within `billing_jobs`. UUID; job ID; company/firm/user scope; document identity and company-scoped source hash; nullable statement ID; retry-of run ID; source type/pages/bytes; selected route; configuration snapshot/build revision; recipe reference; lifecycle timestamps; separate processing/validation/persistence states and safe reason codes. Created before paid work so failed uploads remain visible. |
| `processing_steps` | One row per local stage or provider attempt. Run ID; parent/logical-stage ID; stable attempt ID/number; stage and page ranges; execution kind (`local`, `provider`, `cache`, `policy`); timestamps/outcome; requested and returned provider/model; upstream/request ID; prompt/schema version; allowlisted raw usage; normalized nullable tokens/pages/cost; currency/unit; usage and price provenance; cache-origin attempt. Finalized rows are not rewritten casually; reconciliation is recorded with revision/audit evidence. |
| `ops_access` | Explicit staff user grant, role, allowed firm scope (or explicit platform scope), grant/revoke actor and timestamps. Existing firm-admin role does not confer this access. Reuse users/sessions instead of another identity system. |
| `model_price_rates` | Add when cost estimates are required for providers lacking reported charge. Effective dates, provider/model/rate dimensions, currency/unit, rates, source URL and reviewer. Each estimate stores the applied snapshot. Provider-reported-only MVP can defer this table. |

Reuse `statement_recipes`, `statement_recipe_calls`, `statement_recipe_events`, existing audit records and billing tables. Do not copy full responses, prompts, PDF text, account numbers or source bytes into analytics rows. Store authorized references to evidence. For company deletion use deliberate anonymization/tombstones and retention handling rather than accidental cascading loss of cost history.

Suggested indexes: run `(firm_id, admitted_at, id)`, `(company_id, admitted_at, id)`, `(job_id, id)`; step `(run_id, started_at, id)` and `(provider, requested_model, started_at, id)`. Enforce unique application attempt identity; nullable provider request identity must not be the sole deduplication key. Tenant/run foreign keys must prevent mismatched attribution. Add stage indexes only after inspecting real query plans.

### Instrumentation boundaries

1. Allocate run context at each file in `accounting/processing.py`. Preserve it across worker threads and asynchronous batches, including OCR thread pools. Scope IDs must come from admitted job context, never model output.
2. Record local classification/matching/extraction, summary, learning/repair, validation and persistence outcomes around existing responsibilities in `bank_extraction.py`, `config_extraction.py` and `recipe_extraction.py`.
3. Instrument actual provider dispatch in `AI/openrouter.py`, Gemini call sites and `AI/ChatModelMistral.py`. Capture every internal retry, not just the final logical response. OCR upload/delete operations should be distinguishable from billed OCR inference.
4. Preserve `RecipeStore.call` reservations and locks. Reuse the same attempt identities/context for observability; do not create a competing retry or caching system. Record application cache reuse as a zero-new-dispatch step linked to prior evidence.
5. Reserve durable provider-attempt identity before dispatch. If the reservation cannot persist, do not initiate untracked paid work. Record result/usage promptly before result parsing can fail. A crash leaves a reconcilable unresolved record; exactly-once provider execution cannot be promised after an ambiguous network outcome.
6. If post-response telemetry persistence fails, retain the durable unresolved reservation and surface the gap; recovery must reconcile evidence, not automatically repeat the provider call. Keep statement commit/billing and provider spending as independent outcomes.
7. Add a safe runtime snapshot from each API/worker process: allowlisted loaded values, instance/build/start time and last observed time. Begin with snapshots on calls plus current API snapshot; show workers without recent observations as unknown. A periodic heartbeat is only needed when idle-worker inventory becomes a real operational requirement.

The required workflow is tracing a PDF even when it fails before statement insertion. Removing these records would lose paid attempts, hide retries and make customer costs unverifiable. That is why new telemetry is justified; rewriting extraction or replacing its architecture is not.

### Read API contract

| Endpoint family | Responsibility |
| --- | --- |
| `GET /api/ops/overview` | Bounded totals, attention counts, freshness and coverage for one selected scope/range. |
| `GET /api/ops/usage` | Allowlisted dimensions and time buckets; separate cost sources and unknown counts. |
| `GET /api/ops/documents` | Cursor-paginated run/document list with server filtering and sorting. |
| `GET /api/ops/documents/{run_id}` | Safe metadata, state, stage timeline, attempts and evidence availability. Large evidence fetched separately. |
| `GET /api/ops/customers` and `/{firm_id}` | Firm/company consumption, plan/quota indicators and drill-down. |
| `GET /api/ops/formats` and `/{company_id}/{recipe_id}` | Scoped registry, reviews, events and usage cohorts. Shared rules do not expose another firm's examples. |
| `GET /api/ops/runtime` | Safe current/observed configuration, build and worker freshness. |
| `GET /api/ops/audit` | Permission-filtered existing and new operations events. |
| `GET /api/ops/export` | Bounded filtered CSV with the same authorization and metric definitions; audited and protected against spreadsheet formula injection. |

Responses include `generated_at`, `data_as_of`, `timezone`, `filters`, `coverage` and decimal strings. Use stable cursor ordering by timestamp and ID. Reject unsupported grouping/sorting, cap ranges and page size, cancel superseded requests, and return explicit unauthorized/not-found/stale/partial states. Poll active lists at a modest interval, pause hidden tabs, and reuse existing HTTP facilities. WebSockets and daily materialized aggregates are deferred until measurements justify them.

## Access and data protection

An internal URL alone is not an authorization boundary. Require an active existing session plus a current `ops_access` grant on every endpoint, export and source request. Revocation must take effect without trusting stale UI state.

Suggested roles are **ops viewer** (aggregated metrics and sanitized details), **ops analyst** (scoped investigations and permitted exports) and **ops admin** (grant management and later operational changes). Sensitive source access is a separate capability; platform totals do not automatically authorize reading every customer's PDF. Record cross-firm investigations, source access, exports and eventual mutations.

Keep explicit CORS origins for the separate app and reuse the existing token/session contract after verifying the new origin. Do not pass access tokens in URLs or copy a token through an insecure cross-origin handoff. A normal separate login using the same identity is sufficient initially. Private database access, firm/company checks, source evidence, revisions, Decimal rules and posting idempotency remain unchanged.

## Interface specification

Use a calm operations workspace: narrow navigation rail, compact global scope bar, clear page title, four useful headline metrics, a small number of directly labeled charts, and a dense document table. Retain the accounting application's indigo/teal family with light and dark themes, restrained borders and tabular numbers. Prioritize readable data over decorative gauges.

Global filters are environment, reporting dates/timezone, customer and company. Page-specific filters include input type, route, format status, stage/model and processing outcome. Filter state belongs in the URL so investigations can be shared without credentials. Customer/company labels must remain visible while drilling down.

Document detail has a summary strip followed by **Timeline**, **AI calls**, **Validation** and **Saved format** sections. Timeline distinguishes local work, paid attempts, cache reuse, database persistence and policy blocks. Each AI call presents requested/returned model, pages, token categories, usage completeness, charge/estimate, duration and safe failure code. Evidence opens only on demand with permission.

Use one chart for stage cost and one for route mix on Overview. Customers and models are ranked tables with bars where useful. Avoid a giant dashboard full of unrelated cards. Separate a “loaded configuration” badge from a “last observed use” badge. Display real “unknown”, “partial”, “stale”, “no activity” and “not permitted” states.

Accessibility requirements: native controls, visible keyboard focus, readable table headers, labels beyond color, reduced motion, screen-reader names, wrapping toolbars and usable 320px layouts. Desktop is the primary investigation surface; mobile stacks summary panels and allows contained table scrolling. Never shrink essential text to fit more metrics.

Prototype scope: interactive Overview, Documents with per-run detail, Customers, AI usage, Format library and Runtime. Use a small coherent fictional dataset; navigation, route/customer filtering, drill-down and status presentation must work. It is a design review tool with no writes, real credentials or provider calls. Figma is optional for a later editable design handoff; an interactive concept better exercises this first data-heavy workflow.

## Delivery sequence and acceptance gates

These are planning estimates for one engineer familiar with the repository, not delivery promises. Database access, historical reconciliation and review availability can change them. Implement in small reviewable changes.

| Phase | Work | Acceptance evidence | Estimate |
| --- | --- | --- | --- |
| 0 | Agree metric contract, input/route taxonomy and UI concept | Three primary scenarios plus blocked scan, cache replay, failed attempt and unknown usage are understandable in the prototype | 1–2 days |
| 1 | Add per-file runs/steps and instrument provider boundaries | Mocked new/known/scan/retry cases reconcile every dispatched attempt; crash-before/after-dispatch behavior is explicit; failed persistence retains spend | 4–6 days |
| 2 | Add staff grants and read APIs | Role/scope isolation tests pass for list, detail, aggregates, export and evidence; legacy coverage is honest; query/payload baseline captured | 3–4 days |
| 3 | Build independent Dashboard frontend | Overview → customer/company → PDF → call works; shared filters reconcile totals; separate build/deploy configuration; empty/error/partial/mobile states pass | 4–6 days |
| 4 | Add registry/runtime views and operational quality indicators | Candidate/verified/disabled and save evidence are accurate; requested vs observed model is clear; frozen full-AI path stays frozen | 2–3 days |
| 5 | Reconcile, pilot and harden | Safe backfill repeatability; representative load measurements; access revocation; anonymized pilot comparisons; deployment rollback rehearsed | 3–5 days |

Expected planning envelope: roughly **17–26 engineering days** for a reliable read-only first release. A thin early milestone after phases 1–3 can show per-PDF/customer usage before broader operational features.

### Required behavior tests

- New format uses local defaults without learning; new format learning and one retry/repair produce separate measured attempts; known format summary-only behavior is retained.
- Candidate reuse stays company-scoped; verified generic rules can be shared without exposing private source reviews; disabled versions cannot be silently reactivated.
- Current frozen full-AI route makes no full-AI calls. Scanned/mixed classification and policy state are independently visible. Future-enabled branches use mocks in tests.
- Duplicate uploads, worker restarts, learning locks and explicit retries preserve existing idempotency. Cache replays do not double-count original usage.
- Concurrent batches and multi-file jobs attribute every attempt to the correct firm/company/file; overlapping page windows do not inflate distinct processed-page counts.
- Timeout after dispatch, provider 429/503 retries, invalid JSON after billable response, cancellation, quota hold, failed statement save and uncertain completion all retain the correct ledger state.
- Unknown tokens, known zero, OCR-only charges, reasoning/cache subsets, rate-version changes, late reconciliation and timezone boundaries produce correct aggregates/exports.
- Firm admin without operations grant is rejected; cross-scope detail/export/source IDs cannot bypass authorization; revoked grants stop access.
- Database tests run only with an explicit disposable `ACCOUNTING_TEST_DATABASE_URL`; provider calls are mocked and no live Tally company is used.

Run `uv run ruff check .`, `uv run pytest`, and `npm run lint`, `npm test`, `npm run build` in the existing `Frontend/`. Add equivalent Dashboard gates once that app exists. Keep committed lockfiles. Any proposed dependency addition requires compatibility, license and measured build/runtime cost review.

Provisional performance targets: common 30-day summaries under 500ms p95 in a documented representative test environment, first document page under 200KB, and Dashboard initial JavaScript at or below the existing 150KB gzip budget unless a measured exception is justified. Measure before tuning; these are targets, not established results. Protect the shared connection pool from dashboard queries and exports with bounded queries/timeouts. Start with indexed SQL; introduce aggregates/replicas only for a demonstrated bottleneck.

### Rollout and rollback

Stage additive schema changes in a disposable environment, deploy telemetry behind a feature flag, then compare recorded usage against mocked and authorized pilot evidence. Enable operations access for named staff, deploy the separate frontend, and keep mutation actions absent from the first release. Roll back dashboard routes/frontend without dropping telemetry or altering extraction, billing, posting or the full-AI freeze. A telemetry rollback must explicitly define paid-dispatch behavior if durable reservations become unavailable.

## Deferred work and reasons

- Model switching and paid retries: add only after permission, budget, revision and audit flows are designed. Configuration viewing must not become accidental configuration editing.
- Recipe promotion/disable buttons: reuse existing review requirements (three source-reviewed distinct statements including single and multiple pages), shared business validation and audit before adding UI controls.
- Notifications and automatic budget enforcement: begin with in-app attention indicators. Persistent thresholds, deduplication and delivery channels need a concrete operational requirement. Estimated spend alone should not silently stop accounting work.
- Profitability: provider cost and subscription entitlement units are different measures. Add gross-margin claims only after revenue allocation, refunds, infrastructure and staff costs are defined.
- Universal telemetry platform, vector DB, model fine-tuning, autonomous agents, Kafka, Redis, separate warehouse and microservices: none is required for this dashboard's first release.
- Broad invoice/GST/Tally analytics: add when those product workflows and reliable sources are actually active. Initial posting visibility is read-only and based on existing evidence.

## Recommended first implementation

Start with **one reliable PDF trace**: admit a document run, record its configured strategy/model, persist every summary/learning attempt including failures, link the saved configuration, record validation and database commit outcome, and expose an authorized read endpoint. Prove known/new/blocked-scan behavior with mocked calls. Then build customer totals and the UI from the same records. This prevents a polished dashboard from reporting incomplete or misleading costs.


## Verification of this planning deliverable

The existing working tree passed `uv run ruff check .`; `uv run pytest` reported **950 passed and 117 skipped**. No disposable database URL was supplied; database-dependent integration tests were skipped, alongside other explicit environment-dependent skips. `Frontend` lint, **48 tests**, production build and bundle gate passed. Startup JavaScript was **140.29KB gzip**. These are existing-project checks, not evidence that the proposed dashboard backend exists.

The interactive concept was checked in the browser for new-format stages, scanned-policy blocking, format filtering, PDF search, customer totals, partial usage and runtime settings. Desktop and 375px/320px responsive layouts were inspected, with no outer horizontal overflow at 320px and no browser console errors observed. Its data is fictional. Local source links and prototype JavaScript syntax were checked. No application source, provider setting, production data or deployment was changed for this plan.
