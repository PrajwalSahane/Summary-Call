# Bank review delivery and capacity plan — 8 September 2026

## Purpose and scope

The user needs a professional transaction review workspace with only useful controls,
clear Debit/Credit terminology, reliable editing and a path to 10,000 customers.
Financial direction, source evidence, firm authorization, verification and stable
Tally remote IDs are correctness requirements. Removing them would allow incorrect
postings, lost evidence, cross-firm access or duplicate vouchers.

The customer target has not yet been clarified as registered accounts versus
simultaneously active users. This pass measures both a 10,000-customer data set
and smaller concurrent request profiles. It does **not** certify 10,000 concurrent
production users or the entire product as production ready.

## Delivered

- Statement review now uses the full available workspace width. The shared 1,520px
  page cap incorrectly constrained this transaction workspace; other page layouts
  retain their existing sizing. Reduced header, totals and row padding without
  reducing the 15px entry text. At a 1,920 × 1,080 viewport with the menu collapsed,
  table width increased from 1,446px to 1,789px, its top moved up 83px, and two more
  complete rows fit on screen. Verified 390–2,560px viewports, both menu states,
  filters and the transaction editor. Ruff, all 70 Python tests, frontend lint,
  frontend tests and the production build passed after this layout change.
- Replaced the crowded transaction grid with Date, Narration, Ledger / Voucher type,
  Debit, Credit and Status. Removed the duplicate In/Out column, per-cell filters,
  always-visible dropdowns, row-number decorations, resize handles and hover insert
  controls. Search and optional filters sit above the table. Bulk actions appear
  only when entries are selected; selection is explicitly scoped to the page.
- Added a keyboard-accessible native transaction dialog with explicit Save changes
  and Save & verify actions, discard protection, source reference, running balance,
  voucher type, ledger suggestions, and deletion confirmation. Posted entries are
  read-only. Custom ledger names are supported without rendering an entire ledger
  dropdown for every table row.
- Retained statement header/total correction, source PDF access, balance validation,
  manual entries, analytics and the Tally connection panel under clear actions.
  Posting loads matching verified entries across pages; selection limits posting
  to selected verified entries. Pending or posted filters cannot post hidden entries.
- Replaced Money in/out with Total credits/debits and Bank charts with Statement
  analytics. Kept bank-statement debit/credit direction separate from the opposite
  debit/credit entries posted to the company's bank ledger in Tally.
- Added server pagination (25/50/100 rows), search, verification status, ledger,
  voucher type, date range and amount range filters. The original full-row endpoint
  remains for analytics and upload preview; normal review no longer uses it.
- Checked the linked Tally company and captured the selected company/ledger configuration
  for each posting batch.
- Added revision checks, atomic ownership checks for batches, posted-entry locks,
  verification requirements, and durable database audit events. Ledger/content
  edits return entries to pending verification. Amount/direction/balance edits
  invalidate the balance check and cannot be verified until revalidation succeeds.
- Revalidation now rejects stale snapshots, preserves user-entered amounts and
  custom voucher types, retains extraction correction evidence, and only updates
  validation flags. Changed flags receive a new revision and an audit event.
- Reused React, native dialogs/forms, Intl, existing asyncpg, Pydantic and PostgreSQL.
  No runtime dependency was added. Extracted the existing Tally XML/date helpers
  and removed 138 unused review CSS rules; shared statement-library filters remain.
  Removed full transaction XML/source dumps from browser logging.

The `pvs-stmt…-tx…` Tally identifiers intentionally remain unchanged: existing
vouchers rely on those stable IDs. They are not product branding.

## Measured results

Measurements use a disposable local PostgreSQL schema, a 10,000-firm/customer
fixture with 104,990 transactions, including one 5,000-entry statement. HTTP load
runs in-process through the bank API, with real JWT verification, session reads,
firm ownership reads and database queries. There is no production data, network,
TLS, OCR, upload or live Tally traffic in these figures.

| Measurement | Before | After |
| --- | --- | --- |
| Transaction-list response for 5,000 entries, uncompressed JSON | 2,466,716 bytes | 19,708 bytes for 50 entries plus counts |
| SQL statements for a 100-entry ledger assignment, including transaction control | 106 | 6, including audit and revision checks |
| Review JavaScript chunk | 83.82 KB / 23.16 KB gzip | 40.16 KB / 13.26 KB gzip |
| Concurrent request profile | 400 requests / 20 concurrent | 0 errors; p50 43.46 ms, p95 70.21 ms, p99 87.91 ms |
| Higher concurrent request profile | 1,000 requests / 100 concurrent | 0 errors; p50 197.16 ms, p95 365.04 ms, p99 459.41 ms |

The payload comparison covers the transaction-list response; statement metadata,
master caches and source downloads are separate requests.

Both request profiles used a maximum of eight database connections. The higher
profile achieved 468.8 requests/second locally. Synthetic throughput is not a
production guarantee. The summary query still scans the selected statement, and
pagination uses ordered LIMIT/OFFSET; very large statements and deep pagination
need profiling and may warrant indexed normalized dates and cursor pagination.
Full analytics/upload previews and large validation-report metadata also require
payload limits before the full mixed-workload release gate.

Reproduce with an explicitly disposable database:

```bash
ACCOUNTING_TEST_DATABASE_URL=... uv run python scripts/benchmark_bank_review.py --customers 10000 --requests 1000 --concurrency 100
```

For browser QA, build the frontend and run `scripts/ui_demo.py` with the same
explicit disposable URL. `GODVALLEY_DEMO_LARGE_BANK=1` adds a 5,000-entry statement.
Every run creates and drops its own schema. Neither script loads `.env`.

## API migration

The UI uses GET `/api/bank-review/{statement_id}`, PATCH `/api/bank-review/entries`
and POST `/api/bank-review/delete`. Batch mutations require an ID-to-revision map,
accept at most 100 entries and reject the entire batch if any entry is missing,
foreign, posted or stale. Invalid input returns 422; conflicts return 409.

Legacy single-row PATCH now requires `revision`; DELETE requires the current
`revision` query parameter. Legacy bulk-update requires `revisions` matching its
`tx_ids`. These routes use the same mutation implementation. The unused save-all
route and frontend helper were removed because they bypassed explicit per-entry
verification. Consumers of those contracts must migrate before deployment. The
maintenance script's direct bulk function remains because it has an active caller.

Normal imports support DD/MM/YYYY and the editor stores ISO dates. Unknown legacy
formats remain visible in unfiltered results and should be corrected before using
date filters; a comprehensive persisted date migration remains separate work.

## Remaining release work for 10,000 active customers

1. **Define and run a staging workload.** Confirm concurrent users, requests per
   active user, uploads per minute, pages per document and expected database size.
   For example, 10,000 active users making one request every five seconds means
   roughly 2,000 requests/second before uploads and background activity. Test mixed
   reads, writes, uploads, reconciliation, login and failure recovery using a
   separate load generator. Proposed gates: zero cross-firm access or lost writes,
   read p95 under 500 ms, write p95 under 1 second, and under 0.1% server errors.
   These are acceptance targets, not achieved production results.
2. **Select hosting and capacity.** The committed Render blueprint still uses a
   free service and a single process. Choose a paid staging/production environment,
   region, budget and managed PostgreSQL capacity. Limit total database connections
   across replicas: replica count × workers × pool maximum, with headroom for jobs
   and administration. Configure the actual provider pooler mode correctly.
3. **Move extraction to durable jobs and private object storage.** The existing
   BackgroundTasks/local DOCS_DIR flow must survive restarts and multiple replicas.
   Implement durable enqueue/claim/retry, per-firm concurrency and provider quotas,
   private source storage, retention and a tested restore procedure. Keep OCR work
   out of request workers and back off status polling for inactive tabs.
4. **Accept bank posting against Tally.** Durable server-side claims, frozen XML
   and target evidence, uncertain-result locks and status-only recovery are now
   implemented; see [IMPLEMENTATION_AUDIT.md](IMPLEMENTATION_AUDIT.md). The local
   lost-acknowledgment UI test passed without resending vouchers. Actual Tally
   acceptance, authenticated bridge receipts, partial imports and crash recovery
   still require an explicitly disposable Tally company before live rollout.
5. **Run deployment security and resilience checks.** Verify actual database role
   permissions and exposed schemas, HTTPS/proxy configuration, secret storage,
   backup restoration, operational alerts, account recovery and MFA requirements.
   Configure Google OAuth authorized origins for the deployed domain; the local
   :5176 preview reports an unregistered Google origin (email sign-in works).
   Run a sustained mixed-workload soak and replica/database failure tests, then
   roll out gradually against the measured limits.

Needed from the owner: hosting provider and budget, target region, usage profile,
provider sandbox accounts/docs for GST/IMS and WhatsApp, representative anonymized
bank/invoice files, and an explicitly disposable Tally test company. No API keys
should be pasted into chat. No external account, paid infrastructure, domain/DNS
change or deployment was created in this pass.

Planning references: [FastAPI deployment processes and memory](https://fastapi.tiangolo.com/deployment/concepts/),
[PostgreSQL connection limits](https://www.postgresql.org/docs/current/runtime-config-connection.html),
[Supabase direct and pooled connections](https://supabase.com/docs/guides/database/connecting-to-postgres).
